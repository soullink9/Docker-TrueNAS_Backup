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
from datetime import datetime
from pathlib import Path

import backup
import cronspec
import settings as settings_module
from healthcheck import HEALTH_FILE


log = logging.getLogger("scheduler")

APP_DIR = Path(__file__).resolve().parent
VERSION_FILE = APP_DIR / "VERSION"

# How often the status file is rewritten (and the clock checked).
TICK_SECONDS = 15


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

    def start_cycle(self, jobs: set[str], reason: str, resume: dict | None = None) -> None:

        replicate, scrub = "backup" in jobs, "scrub" in jobs
        what = " and ".join(j for j in ("backup", "scrub") if j in jobs)

        def work() -> None:
            started = datetime.now()
            try:
                outcome = backup.run_locked(self.s, replicate=replicate, scrub=scrub, resume=resume)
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

        if self.s.run_on_start:
            self.pending.add("backup")

        now = datetime.now()
        for job, schedule in self.schedules.items():
            self.next[job] = schedule.next_after(now)
            log.info("%s schedule '%s': next %s.", job.capitalize(), schedule.text,
                     self.next[job].strftime("%a %Y-%m-%d %H:%M"))

        while not self.stop.is_set():

            self.write_status()
            now = datetime.now()

            self.queue_due(now)

            # Run it all in one cycle as soon as no other cycle is running.
            if self.pending and not self.running:
                self.start_cycle(self.pending, "scheduled")
                self.pending = set()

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
