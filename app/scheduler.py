#!/usr/bin/env python3
"""
TrueNAS backup: the container's entry point.

Waits for the next time in BACKUP_SCHEDULE or SCRUB_SCHEDULE (cron syntax,
container TZ) and runs one cycle (backup.py) for what is due, forever.

  * Backup and scrub have their own schedules (e.g. weekly and monthly).
    What is due is queued; when both are due together they share one cycle
    (backup first, then scrub), so the box is only powered on once. One that
    comes due while a cycle runs waits for it to end, then runs.

  * Checks the settings at start. If any are missing or wrong, the log lists
    them all and the container stays up but unhealthy, instead of
    restarting in a loop. Fix the settings and recreate the container.
  * RUN_ON_START=true also runs a backup right after the container starts.
  * A run that was cut off (the journal in backup.py is still there) is
    resumed first, at start-up.
  * A cycle runs in its own thread, so the status file the healthcheck reads
    stays fresh during a replication that takes hours.
  * A manual run (docker exec ... backup) holds the backup.py lock; a
    scheduled run that starts meanwhile is skipped, never run twice.
  * A run postponed because the primary's UPS is on battery (backup.py) is
    tried again every UPS_RETRY_MINUTES, quietly, for up to
    UPS_GIVE_UP_HOURS; then it is given up with an alert.
  * With MATRIX_COMMAND_USERS set, commands from the Matrix room
    (commands.py) queue a backup or scrub, report the status, or power the
    box on for a while (!wake) and off (!shutdown). The time a !wake ends is
    kept in DATA_DIR, so a restart doesn't leave the box on for good.
  * Stops cleanly on Docker's stop signal. A cycle in progress is cut off;
    the replication itself keeps going on TrueNAS.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import backup
import commands
import cronspec
import settings as settings_module
from healthcheck import HEALTH_FILE
from power import Power


log = logging.getLogger("scheduler")

APP_DIR = Path(__file__).resolve().parent
VERSION_FILE = APP_DIR / "VERSION"

# How often the status file is rewritten (and the clock checked).
TICK_SECONDS = 15

# When a !wake ends, kept in DATA_DIR so it outlives a restart.
WAKE_NAME = "wake.json"
WAKE_DEFAULT_HOURS = 2
WAKE_MAX_HOURS = 72

TIME_FORMAT = "%a %b %d, %H:%M"


def version() -> str:
    try:
        return VERSION_FILE.read_text().strip()
    except OSError:
        return "dev"


class Scheduler:

    def __init__(self, s: settings_module.Settings, problems: list[str]):
        self.s = s
        self.problems = problems
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None
        self.last: dict | None = None
        # What is due and waiting for a free moment: "backup" and/or "scrub".
        self.pending: set[str] = set()
        # job -> its schedule and the next time it is due
        self.schedules: dict[str, cronspec.Schedule] = {}
        self.next: dict[str, datetime] = {}
        # A postponed run (UPS on battery): {"jobs", "at" (next try), "until" (give up)}.
        self.retry: dict | None = None
        # !wake / !shutdown waiting for a free moment, and when a !wake ends.
        self.power_job: str | None = None
        self.wake_until: datetime | None = None
        self.wake_file = Path(s.data_dir) / WAKE_NAME
        # The Matrix listener's thread changes pending and the power job too.
        self.lock = threading.Lock()

        if not problems:
            self.schedules["backup"] = cronspec.parse(s.schedule)
            if s.scrub_schedule:
                self.schedules["scrub"] = cronspec.parse(s.scrub_schedule)

    # ---- status for healthcheck.py -------------------------------------------

    def write_status(self) -> None:

        status = {
            "updated": time.time(),
            "version": version(),
            "problems": self.problems,
            "schedule": self.s.schedule,
            "scrub_schedule": self.s.scrub_schedule or None,
            "next_run": self.when("backup"),
            "next_scrub": self.when("scrub"),
            "pending": sorted(self.pending),
            "running": self.running,
            "last": self.last,
            "postponed_until": self.retry["at"].isoformat(timespec="minutes") if self.retry else None,
            "wake_until": self.wake_until.isoformat(timespec="minutes") if self.wake_until else None,
        }

        try:
            HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = HEALTH_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(status, indent=2))
            tmp.replace(HEALTH_FILE)
        except OSError as exc:
            log.warning("Could not write %s: %s", HEALTH_FILE, exc)

    def when(self, job: str) -> str | None:
        return self.next[job].isoformat(timespec="minutes") if job in self.next else None

    @property
    def running(self) -> bool:
        return bool(self.worker and self.worker.is_alive())

    # ---- running a cycle -----------------------------------------------------

    def start_cycle(self, jobs: set[str], reason: str, resume: dict | None = None,
                    retry: bool = False) -> None:
        """Runs a cycle in the worker thread. retry: it is another try of a
        postponed run, so a new postponement stays quiet."""

        replicate, scrub = "backup" in jobs, "scrub" in jobs
        what = " and ".join(j for j in ("backup", "scrub") if j in jobs)

        def work() -> None:
            started = datetime.now()
            try:
                outcome = backup.run_locked(self.s, replicate=replicate, scrub=scrub, resume=resume,
                                            quiet_postpone=retry)
                if outcome is not None:
                    self.postponed(set(jobs), outcome.postponed, started)
            except Exception as exc:  # noqa: BLE001  (never let a bug kill the scheduler)
                log.exception("The %s run crashed.", what)
                backup.Notifier(self.s).send(
                    "failure", f"TrueNAS {what} failed",
                    f"The {what} run crashed: {exc}. See the container log.",
                )
                outcome = backup.Outcome("failure", "crashed", str(exc))
            if outcome is not None:
                self.last = {
                    "jobs": what,
                    "started": started.isoformat(timespec="seconds"),
                    "finished": datetime.now().isoformat(timespec="seconds"),
                    "status": outcome.status,
                    "message": outcome.message,
                }

        log.info("Starting the %s %s run.", reason, what)
        self.worker = threading.Thread(target=work, name="backup", daemon=True)
        self.worker.start()

    def postponed(self, jobs: set[str], postponed: bool, now: datetime) -> None:
        """After a cycle: plans the next try of a postponed run, gives up on
        it after UPS_GIVE_UP_HOURS, or forgets it once a run went ahead."""

        with self.lock:
            if not postponed:
                self.retry = None
                return

            if self.retry is None:
                self.retry = {"jobs": jobs, "until": now + timedelta(hours=backup.UPS_GIVE_UP_HOURS)}
            else:
                self.retry["jobs"] |= jobs

            if now >= self.retry["until"]:
                what = " and ".join(j for j in ("backup", "scrub") if j in self.retry["jobs"])
                self.retry = None
                log.error("The %s was postponed for %d hours (UPS on battery); giving up.", what,
                          backup.UPS_GIVE_UP_HOURS)
                backup.Notifier(self.s).send(
                    "failure", f"TrueNAS {what} skipped",
                    f"The {what} was postponed for {backup.UPS_GIVE_UP_HOURS} hours because the primary "
                    "TrueNAS stayed on its UPS battery, so it was skipped. The next scheduled run will try again.",
                )
                return

            self.retry["at"] = now + timedelta(minutes=backup.UPS_RETRY_MINUTES)
            log.info("Trying the postponed run again at %s.", self.retry["at"].strftime("%H:%M"))

    def start_power_job(self, job: str) -> None:
        """Runs a !wake or !shutdown in the worker thread and answers in Matrix."""

        def work() -> None:
            if job == "wake":
                until = self.wake_until.strftime(TIME_FORMAT) if self.wake_until else "the end of the wake"
                result = backup.wake_box(self.s, until)
            else:
                result = backup.shut_down_box(self.s)
            backup.Notifier(self.s).say(result or "A run started by hand is in progress; try again after it.")

        log.info("Starting the %s.", "power-on (!wake)" if job == "wake" else "shutdown (!shutdown)")
        self.worker = threading.Thread(target=work, name="power", daemon=True)
        self.worker.start()

    # ---- !wake's timer ----------------------------------------------------------

    def set_wake(self, until: datetime | None) -> None:
        """Sets (or with None clears) when the !wake ends, and keeps it on disk."""

        self.wake_until = until
        try:
            if until is None:
                self.wake_file.unlink(missing_ok=True)
            else:
                self.wake_file.parent.mkdir(parents=True, exist_ok=True)
                self.wake_file.write_text(json.dumps({"until": until.timestamp()}))
        except OSError as exc:
            log.warning("Could not update %s: %s", self.wake_file, exc)

    def load_wake(self) -> None:
        try:
            until = json.loads(self.wake_file.read_text()).get("until")
            self.wake_until = datetime.fromtimestamp(float(until))
            log.info("A !wake is on until %s.", self.wake_until.strftime(TIME_FORMAT))
        except (OSError, ValueError, TypeError, AttributeError):
            self.wake_until = None

    # ---- commands from the Matrix room ------------------------------------------

    def command(self, name: str, argument: str) -> str:
        """Carries out one command (commands.py) and returns the answer."""

        if name == "help":
            return commands.HELP

        if name == "status":
            return self.status_text()

        with self.lock:

            if name in ("backup", "scrub"):
                if name == "scrub" and not self.s.has_backup_api:
                    return "Scrubbing needs the backup box's API (BACKUP_TRUENAS_URL and BACKUP_TRUENAS_API_KEY)."
                self.pending.add(name)
                return (f"{name.capitalize()} queued; it starts after the current run."
                        if self.running else f"{name.capitalize()} starting.")

            if name == "wake":
                try:
                    hours = float(argument.lower().rstrip("h") or WAKE_DEFAULT_HOURS)
                except ValueError:
                    return "Usage: !wake [hours], for example !wake 3"
                if not 0 < hours <= WAKE_MAX_HOURS:
                    return f"!wake takes 1 to {WAKE_MAX_HOURS} hours."
                self.set_wake(datetime.now() + timedelta(hours=hours))
                self.power_job = "wake"
                return (f"Powering {self.s.display_name} on until {self.wake_until.strftime(TIME_FORMAT)}"
                        f"{' after the current run' if self.running else ''}.")

            if name == "shutdown":
                self.set_wake(None)
                self.power_job = "shutdown"
                return (f"Shutting {self.s.display_name} down"
                        f"{' after the current run' if self.running else ''}.")

        return commands.HELP

    def status_text(self) -> str:
        """The answer to !status, one fact per line."""

        def when(job: str) -> str:
            return self.next[job].strftime(TIME_FORMAT) if job in self.next else "not scheduled"

        # Read under the lock (the main loop changes these), then ask the
        # box, which can take a while, without holding it.
        with self.lock:
            lines = [f"Next backup: {when('backup')}. Next scrub: {when('scrub')}."]

            if self.running:
                lines.append("A run is in progress.")
            if self.pending:
                lines.append(f"Queued: {', '.join(sorted(self.pending))}.")
            if self.retry and "at" in self.retry:
                lines.append(f"Postponed (UPS on battery); next try {self.retry['at'].strftime('%H:%M')}.")

            if self.last:
                finished = datetime.fromisoformat(self.last["finished"]).strftime(TIME_FORMAT)
                lines.append(f"Last run: {self.last['jobs']}, {self.last['status']}, finished {finished}.")
            else:
                lines.append("No run since the container started.")

        on = Power(self.s).is_on()
        state = "on" if on else "off"
        if self.wake_until:
            state += f", awake until {self.wake_until.strftime(TIME_FORMAT)}"
        lines.append(f"{self.s.display_name} is {state}.")

        return "\n".join(lines)

    def resume_interrupted(self, journal: "backup.Journal") -> None:
        """Resumes the run that was in progress when the container stopped."""

        cut_off = journal.read()

        if not cut_off:
            return

        jobs = {j for j in cut_off.get("jobs") or [] if j in ("backup", "scrub")}

        if not jobs:
            journal.clear()
            return

        if int(cut_off.get("resumes", 0)) >= backup.MAX_RESUMES:
            journal.clear()
            log.error("The interrupted run was already resumed %d times; giving up on it.", backup.MAX_RESUMES)
            backup.Notifier(self.s).send(
                "failure", "TrueNAS backup interrupted",
                f"A run was cut off and resumed {backup.MAX_RESUMES} times without finishing, so it was "
                "dropped. The backup box may still be on. See the container log.",
            )
            return

        log.warning("The last run was cut off (restart of the primary or the container); resuming it.")
        self.start_cycle(jobs, "interrupted", resume=cut_off)

    def queue_due(self, now: datetime) -> None:
        """Adds every job whose time has come to pending, and moves its next time on."""

        for job, schedule in self.schedules.items():
            if now >= self.next[job]:
                self.pending.add(job)
                self.next[job] = schedule.next_after(now)
                log.info("%s due; next %s.", job.capitalize(), self.next[job].strftime("%a %Y-%m-%d %H:%M"))

    def start_next(self, now: datetime) -> None:
        """Starts whatever is waiting once nothing runs: an ended !wake's
        shutdown, a !wake or !shutdown, then the queued backup and scrub,
        all in one cycle. Called with the lock held."""

        if self.running:
            return

        if self.wake_until and now >= self.wake_until:
            log.info("The !wake ended.")
            self.set_wake(None)
            self.power_job = "shutdown"

        if self.power_job:
            self.start_power_job(self.power_job)
            self.power_job = None
            return

        # A postponed run goes again when its time comes, or with any run
        # that is starting anyway. Only a run that is nothing but a retry
        # stays quiet if it is postponed again.
        retry = False
        if self.retry and "at" in self.retry and (now >= self.retry["at"] or self.pending):
            retry = not self.pending
            del self.retry["at"]
            self.pending |= self.retry["jobs"]

        if self.pending:
            self.start_cycle(self.pending, "postponed" if retry else "scheduled", retry=retry)
            self.pending = set()

    # ---- main loop -----------------------------------------------------------

    def loop(self) -> None:

        log.info("TrueNAS backup %s starting.", version())

        if self.problems:
            for problem in self.problems:
                log.error("Setting problem: %s", problem)
            log.error("Not scheduling any backups until the settings are fixed (then recreate the container).")
            while not self.stop.is_set():
                self.write_status()
                self.stop.wait(TICK_SECONDS)
            return

        log.info(
            "Backing up %s with task(s): %s.",
            self.s.display_name, ", ".join(self.s.replication_tasks),
        )

        self.resume_interrupted(backup.Journal.for_settings(self.s))
        self.load_wake()

        if self.s.run_on_start:
            self.pending.add("backup")

        if self.s.has_commands:
            commands.Listener(self.s, self.command, self.stop).start()

        now = datetime.now()
        for job, schedule in self.schedules.items():
            self.next[job] = schedule.next_after(now)
            log.info("%s schedule '%s': next %s.", job.capitalize(), schedule.text,
                     self.next[job].strftime("%a %Y-%m-%d %H:%M"))

        while not self.stop.is_set():

            self.write_status()
            now = datetime.now()

            with self.lock:
                self.queue_due(now)
                self.start_next(now)

            self.stop.wait(TICK_SECONDS)

        log.info("Stopping.")


def main() -> int:

    s, problems = settings_module.load()
    backup.setup_logging(s.log_level)
    scheduler = Scheduler(s, problems)

    def on_signal(signum, _frame):
        log.info("Got %s.", signal.Signals(signum).name)
        scheduler.stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    scheduler.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
