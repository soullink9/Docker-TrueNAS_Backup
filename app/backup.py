#!/usr/bin/env python3
"""
One cycle: power the backup box on, replicate and/or scrub, check its
health, power it off, report.

The scheduler (scheduler.py) runs a backup on BACKUP_SCHEDULE and a scrub on
SCRUB_SCHEDULE; when both are due at once they share one cycle. By hand,
inside the container:

    docker exec truenas-backup backup                 backup now
    docker exec truenas-backup backup --scrub         backup, then scrub
    docker exec truenas-backup backup --scrub-only    scrub only
    docker exec truenas-backup backup --no-shutdown   leave the backup box on
    docker exec truenas-backup backup --test-notify   only send a test alert

Steps:
  0. If the primary's UPS is on battery (UPS_CHECK), don't start: the run
     is postponed and the scheduler tries again (scheduler.py).
  1. If the backup box is off, power it on with the methods in
     POWER_ON_ORDER that are configured (IPMI, Wake-on-LAN). If it is
     already on, it is left on at the end, unless SHUTDOWN_IF_ALREADY_ON is
     true.
  2. Wait for it to answer on CHECK_PORT (SSH), then SETTLE_SECONDS more.
  3. Backup: run each replication task in REPLICATION_TASKS through the
     primary's TrueNAS API, wait for its job, and check the task's state is
     FINISHED. Then (VERIFY_REPLICATION) check that the newest snapshot each
     source dataset had before the run is on the target (verify.py); one
     that isn't fails the task. A failed task is retried REPLICATION_RETRIES
     times.
  4. Scrub: scrub every pool on the backup box (BACKUP_POOLS, default all)
     through its own API, all at the same time, and check what each found.
  5. Health: the backup box's pool states, used space and disk errors, the
     SMART problems TrueNAS reports and each pool's growth and fill forecast
     from the run history (health.py, history.py; needs its API), and the
     BMC's sensors and new event-log entries (bmc.py; needs IPMI).
  6. Shut it down with the methods in POWER_OFF_ORDER that are configured
     (its own TrueNAS API, IPMI soft-off) and wait until it is off: IPMI's
     power status when available, else until it stops answering.
  7. Add the run to the history in DATA_DIR and send the result to Home
     Assistant and/or Matrix (notify.py).

Interruptions: a run in progress is written down in a journal on a volume.
If the primary or the container restarts mid-run, the scheduler finds the
journal at start and resumes the run: replication is run again (it only
sends what is missing), a scrub still going on the backup box is followed
rather than restarted, one that finished meanwhile is reported, and the box
is powered off as the original run would have. If the backup box itself
reboots mid-scrub, ZFS carries on with the scrub at boot, and the run waits
up to BOOT_TIMEOUT for its API to come back.

A failed replication or a scrub that found errors is a failure; health
problems and a box that won't shut down are warnings. Only one cycle runs at
a time; a second one started meanwhile exits at once.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import bmc
import health as health_module
import history as history_module
import settings as settings_module
import verify
from notify import Notifier
from power import Power
from truenas_api import ApiError, TrueNAS


log = logging.getLogger("backup")

LOCK_FILE = Path("/tmp/truenas-backup/run.lock")

# The run in progress, kept in DATA_DIR (a volume) so it outlives a restart
# of the container or of the primary (see Journal).
JOURNAL_NAME = "run.json"

# An interrupted run is resumed at most this many times, so a run that
# always crashes the container doesn't loop forever.
MAX_RESUMES = 3

# How often a running replication or scrub is checked.
POLL_SECONDS = 30

# How often the backup box is checked while booting or shutting down.
BOOT_POLL_SECONDS = 10
SHUTDOWN_POLL_SECONDS = 15

# How long the API may stay unreachable while a job runs (it may be
# rebooting) before the job counts as lost. BOOT_TIMEOUT, if longer.
MIN_OUTAGE_SECONDS = 300

# TrueNAS's alerts while the primary's UPS is on battery. TrueNAS clears
# every UPS alert on each UPS event, so one of these being there means the
# power is still out.
UPS_ON_BATTERY = {"UPSOnBattery", "UPSBatteryLow"}

# A postponed scheduled run is tried again this often, for this long
# (scheduler.py), and then given up with an alert.
UPS_RETRY_MINUTES = 30
UPS_GIVE_UP_HOURS = 12

# Job states that end a middleware job.
FINISHED_JOB_STATES = {"SUCCESS"}
FAILED_JOB_STATES = {"FAILED", "ABORTED"}


@dataclass
class Outcome:
    """The result of one cycle; it is what the notifications carry."""

    status: str              # success | failure | warning
    title: str
    message: str
    backed_up: bool = False  # every replication finished (feeds the missed-run check)
    postponed: bool = False  # not started: the primary is on battery
    details: dict = field(default_factory=dict)   # figures for Home Assistant's sensors

    @property
    def ok(self) -> bool:
        return self.status == "success"


class JobFailed(Exception):
    """A replication task or a scrub failed.

    retry=False marks failures a retry cannot fix (unknown task name, or a
    job that is still running). still_running=True means TrueNAS may still
    be replicating or scrubbing, so the backup box must not be powered off.
    """

    def __init__(self, reason: str, retry: bool = True, still_running: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.retry = retry
        self.still_running = still_running


class Aborted(Exception):
    """Stops the cycle early; carries the reason."""


class Journal:
    """The run in progress, as a small JSON file: what it does, when it
    started, whether the box was already on, how often it was resumed.

    Written when a run starts and removed when it ends. If the file is there
    when the scheduler starts, the last run was cut off (the primary or the
    container restarted) and is resumed: see BackupCycle.run(resume=...).
    """

    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def for_settings(cls, s: settings_module.Settings) -> "Journal":
        return cls(Path(s.data_dir) / JOURNAL_NAME)

    def read(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def write(self, **fields) -> None:
        data = dict(self.read() or {}, **fields)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not write %s: %s", self.path, exc)

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Could not remove %s: %s", self.path, exc)


# Marks a scrub that was already running (or done) when this run looked.
RESUMED = object()


def epoch(value) -> float:
    """A TrueNAS time ({"$date": ms}, epoch seconds or ISO text) in epoch
    seconds; 0 when missing or unreadable."""

    if isinstance(value, dict):
        value = (value.get("$date") or 0) / 1000
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def job_done(job: dict, what: str) -> bool:
    """True once a middleware job succeeded; raises JobFailed if it failed."""

    state = job.get("state", "UNKNOWN")

    if state in FAILED_JOB_STATES:
        error = (job.get("error") or "").strip().splitlines()
        raise JobFailed(f"{what} failed ({state}{': ' + error[-1] if error else ''})")

    return state in FINISHED_JOB_STATES


class BackupCycle:
    """Runs the steps of one cycle (see the module docstring).

    power, api, notifier and box are a power.Power, a truenas_api.TrueNAS
    (the primary), a notify.Notifier and a truenas_api.TrueNAS for the
    backup box (None when its API isn't configured: no scrub, no health).
    journal (a Journal, or None) lets an interrupted run be resumed; history
    (a history.History, or None) keeps the finished runs for the trends.
    sleep and clock are injectable so the tests can run a 12-hour
    replication in milliseconds; now is the wall clock the history uses.
    """

    def __init__(self, s: settings_module.Settings, power, api, notifier, box=None,
                 journal: Journal | None = None,
                 history: history_module.History | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], float] = time.time):
        self.s = s
        self.power = power
        self.api = api
        self.notifier = notifier
        self.box = box
        self.journal = journal
        self.history = history
        self.sleep = sleep
        self.clock = clock
        self.now = now
        self.started = 0.0
        self.was_on = False
        self.still_running = False
        self.verified = 0                  # datasets whose newest snapshot was found
        self.notes: list[str] = []         # report lines that aren't warnings
        self.warnings: list[str] = []      # warnings found along the way

    # ---- helpers ------------------------------------------------------------

    def elapsed(self) -> str:
        seconds = int(self.clock() - self.started)
        return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"

    def wait_until(self, check: Callable[[], bool], timeout: float, poll: float) -> bool:

        deadline = self.clock() + timeout

        while True:
            if check():
                return True
            if self.clock() >= deadline:
                return False
            self.sleep(poll)

    def follow(self, what: str, done: Callable[[], bool], timeout: int) -> None:
        """Polls done() every POLL_SECONDS until it is True.

        done() raises JobFailed when the job failed, or ApiError when the API
        can't be reached. An outage shorter than BOOT_TIMEOUT (at least 5
        minutes) is waited out, so a TrueNAS that reboots mid-scrub is fine.
        Raises JobFailed(still_running=True) on timeout or a lasting outage.
        """

        deadline = self.clock() + timeout
        max_outage = max(self.s.boot_timeout, MIN_OUTAGE_SECONDS)
        last_ok = self.clock()

        while True:

            self.sleep(POLL_SECONDS)

            try:
                if done():
                    return
                last_ok = self.clock()
            except ApiError as exc:
                down = int(self.clock() - last_ok)
                log.warning("Checking %s failed (no answer for %ds): %s", what, down, exc)
                if down >= max_outage:
                    raise JobFailed(f"{what}: lost contact with the TrueNAS API ({exc})",
                                    retry=False, still_running=True) from None

            if self.clock() >= deadline:
                raise JobFailed(f"{what} still running after {timeout // 3600}h",
                                retry=False, still_running=True)

    # ---- power on -----------------------------------------------------------

    def start_backup_box(self) -> None:

        if self.power.is_on():
            self.was_on = True
            log.info(
                "%s is already on, so it will be %s at the end.",
                self.s.display_name,
                "powered off" if self.s.shutdown_if_already_on else "left on",
            )
        elif not self.power.power_on():
            raise Aborted(
                f"Could not power on {self.s.display_name} "
                f"({', '.join(self.s.power_on_methods) or 'no method configured'} failed)"
            )

        log.info("Waiting up to %ds for %s:%d.", self.s.boot_timeout, self.s.backup_host, self.s.check_port)

        if not self.wait_until(self.power.host_up, self.s.boot_timeout, BOOT_POLL_SECONDS):
            raise Aborted(
                f"{self.s.display_name} did not come up on port {self.s.check_port} "
                f"within {self.s.boot_timeout // 60} minutes"
            )

        log.info("%s is reachable.", self.s.backup_host)

        if not self.was_on and self.s.settle_seconds:
            log.info("Letting TrueNAS finish starting for %ds.", self.s.settle_seconds)
            self.sleep(self.s.settle_seconds)

    # ---- replication --------------------------------------------------------

    def run_task(self, name: str) -> None:
        """Run one replication task to the end. Raises JobFailed."""

        try:
            task = self.api.find_replication(name)
        except ApiError as exc:
            raise JobFailed(f"'{name}': {exc}") from None

        if not task:
            raise JobFailed(f"no replication task named '{name}' exists on the primary", retry=False)

        task_id = task["id"]
        check = self.plan_check(task)

        log.info("Starting replication task '%s' (id %s).", name, task_id)

        try:
            job_id = self.api.run_replication(task_id)
        except ApiError as exc:
            raise JobFailed(f"'{name}' could not be started: {exc}") from None

        self.follow(f"'{name}'", lambda: job_done(self.api.job(job_id) or {}, f"'{name}'"),
                    self.s.replication_timeout)

        # The job says it worked; the task's own state should agree.
        try:
            task_state = self.api.replication_state(task_id)
        except ApiError as exc:
            log.warning("Could not read the state of '%s' after its job: %s", name, exc)
            task_state = {}

        state = task_state.get("state")

        if state and state != "FINISHED":
            raise JobFailed(f"'{name}' ended in state {state}: {task_state.get('error') or 'no error text'}")

        log.info("Replication '%s' finished.", name)

        if check:
            self.check_landed(check)

    # ---- did it land? (verify.py) -------------------------------------------

    def plan_check(self, task: dict) -> verify.Plan | None:
        """Before a task runs: what its run must deliver, or None when it
        isn't checked (VERIFY_REPLICATION off, no API for the target side,
        or a kind of task verify.py doesn't cover; the report says which)."""

        if not self.s.verify_replication or not task.get("source_datasets"):
            return None

        try:
            check = verify.plan(task, self.api.snapshot_names(task["source_datasets"]))
        except verify.Unverifiable as exc:
            self.notes.append(f"Not verified: {exc}")
            return None
        except ApiError as exc:
            self.warnings.append(f"Could not list the snapshots of '{task.get('name')}' to verify it: {exc}")
            return None

        if check.target_side == "backup" and not self.box:
            return None           # nothing to read the target with

        return check

    def check_landed(self, check: verify.Plan) -> None:
        """After a task: raises JobFailed (retried) when a snapshot is missing."""

        side = self.box if check.target_side == "backup" else self.api
        targets = sorted({target for target, _ in check.expected.values()})

        try:
            names = side.snapshot_names(targets)
        except ApiError as exc:
            self.warnings.append(f"Could not verify '{check.task}' on the target: {exc}")
            return

        problems = verify.missing(check, names)
        if problems:
            raise JobFailed(f"'{check.task}' finished but " + "; ".join(problems))

        self.verified += verify.checked(check)
        log.info("Verified '%s': the newest snapshots are on the target.", check.task)

    def replicate(self) -> list[str]:
        """Runs every task; returns the failures (empty = all good)."""

        failures: list[str] = []

        for name in self.s.replication_tasks:

            attempt = 0

            while True:
                try:
                    self.run_task(name)
                    break
                except JobFailed as exc:
                    if exc.still_running:
                        self.still_running = True
                    if not exc.retry or attempt >= self.s.replication_retries:
                        failures.append(exc.reason)
                        break
                    attempt += 1
                    log.warning(
                        "%s. Retrying in %ds (retry %d of %d).",
                        exc.reason, self.s.retry_wait, attempt, self.s.replication_retries,
                    )
                    self.sleep(self.s.retry_wait)

        return failures

    # ---- scrub --------------------------------------------------------------

    def scrub(self, since: float | None = None) -> tuple[list[str], list[str]]:
        """Scrubs every pool at the same time; returns (results, failures).

        Each pool is followed through its own scan state (pool.query), not
        the middleware job, so a scrub survives the backup box rebooting: ZFS
        carries on with it at boot. A scrub already running (resumed at boot)
        is followed, never restarted. since (epoch seconds, set when an
        interrupted run is resumed): a scrub that finished after it is taken
        as this run's result instead of starting a 20 TB scrub over again.
        """

        results: list[str] = []
        failures: list[str] = []

        try:
            pools = {p["name"]: p for p in self.box.pools()}
        except ApiError as exc:
            return results, [f"Scrub: cannot list the backup box's pools: {exc}"]

        # pool -> (scan start_time seen before we started it, job id); a
        # resumed scrub has no job and counts as started already.
        watching: dict[str, tuple[object, int | None]] = {}

        for name in self.s.backup_pools or list(pools):

            scan = (pools.get(name) or {}).get("scan") or {}

            if name not in pools:
                failures.append(f"Scrub of {name}: no pool named {name} on the backup box")
            elif scan.get("function") == "SCRUB" and scan.get("state") == "SCANNING":
                log.info("A scrub of %s is already running; following it.", name)
                watching[name] = (RESUMED, None)
            elif since and scan.get("function") == "SCRUB" and epoch(scan.get("end_time")) >= since:
                log.info("The scrub of %s finished while this run was interrupted.", name)
                watching[name] = (RESUMED, None)
            else:
                log.info("Starting a scrub of %s.", name)
                try:
                    watching[name] = (scan.get("start_time"), self.box.start_scrub(name))
                except ApiError as exc:
                    failures.append(f"Scrub of {name} could not be started: {exc}")

        left = set(watching)
        scans: dict[str, dict] = {}

        def all_done() -> bool:
            now = {p["name"]: p.get("scan") or {} for p in self.box.pools()}
            for name in sorted(left):
                before, job_id = watching[name]
                scan = now.get(name) or {}
                started = before is RESUMED or scan.get("start_time") != before
                if started and scan.get("function") == "SCRUB":
                    if scan.get("state") == "SCANNING" and not scan.get("pause"):
                        continue
                    scans[name] = scan
                    left.discard(name)
                elif job_id is not None:
                    # Not started yet: only the job can say it never will.
                    try:
                        job_done(self.box.job(job_id) or {}, f"Scrub of {name}")
                    except JobFailed as exc:
                        failures.append(exc.reason)
                        left.discard(name)
            return not left

        if left:
            try:
                self.follow("Scrub", all_done, self.s.scrub_timeout)
            except JobFailed as exc:
                # Still scrubbing (or out of reach): the box must stay on.
                self.still_running = True
                failures.append(exc.reason.replace("Scrub", f"Scrub of {', '.join(sorted(left))}", 1))

        for name, scan in sorted(scans.items()):
            errors = int(scan.get("errors") or 0)
            if scan.get("pause"):
                failures.append(f"Scrub of {name} is paused")
            elif scan.get("state") != "FINISHED":
                failures.append(f"Scrub of {name} ended {scan.get('state') or 'without a result'}")
            elif errors:
                failures.append(f"Scrub of {name} found {errors} errors")
            else:
                took = int(epoch(scan.get("end_time")) - epoch(scan.get("start_time")))
                results.append(f"Scrub of {name}: no errors" +
                               (f" ({took // 3600}h {(took % 3600) // 60:02d}m)" if took > 0 else ""))

        return results, failures

    # ---- health -------------------------------------------------------------

    def health(self) -> health_module.Health:
        """The backup box's pools, SMART status and trends (empty without
        its API), and its BMC's sensors and event log (with IPMI)."""

        report = health_module.Health()

        if self.box:
            try:
                report = health_module.report(
                    self.box.pools(), self.box.alerts(),
                    self.s.backup_pools, self.s.space_warn_percent,
                    runs=self.history.runs if self.history else None, now=self.now(),
                    full_warn_weeks=self.s.full_warn_weeks,
                )
            except ApiError as exc:
                report = health_module.Health(warnings=[f"Health check failed: {exc}"])

        hardware = self.hardware()
        report.lines += hardware.lines
        report.warnings += hardware.warnings
        return report

    def hardware(self) -> bmc.Report:
        """The BMC's sensors and new event-log entries (IPMI_SENSORS)."""

        if not (self.s.ipmi_sensors and self.s.has_ipmi):
            return bmc.Report()

        ok, output = self.power.ipmi("sdr", "list")
        report = bmc.sensors(output) if ok else bmc.Report(warnings=[f"BMC sensors could not be read: {output}"])

        ok, output = self.power.ipmi("sel", "elist")
        if ok:
            last = self.history.get("bmc_sel_last") if self.history else None
            events = bmc.events(output, last)
            report.warnings += events.warnings
            if self.history and events.sel_last is not None:
                self.history.set("bmc_sel_last", events.sel_last)

        return report

    # ---- power off ----------------------------------------------------------

    def shut_down(self) -> bool:

        log.info("Shutting down %s (%s).", self.s.display_name, ", ".join(self.s.power_off_methods))

        if not self.power.shut_down():
            log.warning("Every shutdown method failed.")
            return False

        if self.wait_until(self.power.is_off, self.s.shutdown_timeout, SHUTDOWN_POLL_SECONDS):
            if self.power.confirms_power_state:
                log.info("%s is powered off.", self.s.display_name)
            else:
                log.info("%s stopped answering (no IPMI to confirm the power state).", self.s.display_name)
            return True

        return False

    def end_power(self, failed: bool, no_shutdown: bool, box_up: bool) -> tuple[str, bool]:
        """Leaves the box on or shuts it down; returns (what happened, ok).

        ok=False means it should have shut down but didn't (a warning).
        """

        if not box_up:
            return "The backup box was left as it is.", True

        if self.still_running:
            return "The backup box was left on because a replication or scrub is still running.", True

        if no_shutdown:
            return "The backup box was left on (--no-shutdown).", True

        if self.was_on and not self.s.shutdown_if_already_on:
            return "The backup box was already on, so it was left on.", True

        if failed and not self.s.shutdown_on_failure:
            return "The backup box was left as it is.", True

        if self.shut_down():
            return f"The backup box {'was powered off' if failed else 'shut down'}.", True

        if failed:
            return "Powering the backup box off also failed.", True

        return (f"{self.s.display_name} did not shut down within "
                f"{self.s.shutdown_timeout // 60} minutes. Check it."), False

    # ---- the cycle ----------------------------------------------------------

    def run(self, no_shutdown: bool = False, replicate: bool = True, scrub: bool = False,
            resume: dict | None = None, quiet_postpone: bool = False) -> Outcome:
        """One cycle. resume: the journal of a run that was cut off; this run
        then does the same jobs, keeps its "was the box already on", and
        takes a scrub that finished meanwhile as its result. quiet_postpone:
        a retry of a postponed run, so another postponement isn't notified."""

        self.started = self.clock()
        self.was_on = False
        self.still_running = False
        self.verified = 0
        self.notes, self.warnings = [], []

        what = " and ".join(w for w, on in (("backup", replicate), ("scrub", scrub)) if on)

        # Not while the primary runs on its UPS battery: powering a second box
        # on for hours would drain it. A resumed run carries on regardless,
        # as the box is already on.
        if not resume and self.on_battery():
            log.warning("The primary's UPS is on battery, so the %s run is postponed.", what)
            outcome = Outcome(
                "warning", f"TrueNAS {what} postponed",
                f"The {what} did not start: the primary TrueNAS is running on its UPS battery. "
                f"A scheduled run is tried again every {UPS_RETRY_MINUTES} minutes "
                f"for up to {UPS_GIVE_UP_HOURS} hours.",
                postponed=True, details={"jobs": what.split(" and "), "postponed": True},
            )
            if not quiet_postpone:
                self.notifier.send(outcome.status, outcome.title, outcome.message, details=outcome.details)
            return outcome

        failures: list[str] = []   # make the run a failure
        warnings: list[str] = []   # make it a warning
        done: list[str] = []       # what worked
        backed_up = False
        box_up = True

        if resume:
            no_shutdown = no_shutdown or bool(resume.get("no_shutdown"))
            when = datetime.fromtimestamp(resume.get("started", 0)).strftime("%a %b %d, %H:%M")
            log.info("=== Resuming the %s run started %s ===", what, when)
            done.append(f"Resumed the run started {when}, which was cut off (the primary or the container restarted).")
            if self.journal:
                self.journal.write(resumes=int(resume.get("resumes", 0)) + 1)
        else:
            log.info("=== %s run started ===", what.capitalize())
            if self.journal:
                self.journal.clear()
                self.journal.write(jobs=what.split(" and "), started=time.time(),
                                   no_shutdown=no_shutdown, was_on=None, resumes=0)

        try:
            self.start_backup_box()
        except Aborted as exc:
            failures.append(str(exc))
            box_up = self.power.host_up()

        # A resumed run finds the box on because the original run powered it
        # on: what counts is whether it was on before that run (unknown if it
        # was cut off while booting the box, so: it wasn't).
        if resume:
            self.was_on = bool(resume.get("was_on"))
        elif self.journal:
            self.journal.write(was_on=self.was_on)

        if box_up and not failures:

            if replicate:
                failed = self.replicate()
                if failed:
                    failures.append("Replication failed: " + "; ".join(failed))
                else:
                    backed_up = True
                    done.append(f"Replication succeeded and was verified on {self.verified} "
                                f"dataset{'s' if self.verified != 1 else ''}." if self.verified
                                else "Replication succeeded.")

            if scrub and self.still_running:
                warnings.append("Scrub skipped: a replication is still running.")
            elif scrub:
                results, failed = self.scrub(since=(resume or {}).get("started"))
                done.extend(f"{r}." for r in results)
                failures.extend(failed)

        report = self.health() if box_up else health_module.Health()
        # A retried task plans its check again: keep each note and warning once.
        self.notes = list(dict.fromkeys(self.notes))
        warnings.extend(dict.fromkeys(self.warnings))
        warnings.extend(report.warnings)

        power_note, power_ok = self.end_power(bool(failures), no_shutdown, box_up)
        if not power_ok:
            warnings.append(power_note)

        if failures:
            status, verb = "failure", "failed"
        elif warnings:
            status, verb = "warning", "needs a look"
        else:
            status, verb = "success", "succeeded"

        sentences = [f"{f.rstrip('.')}." for f in failures] + done
        if power_ok:
            sentences.append(power_note)
        seconds = int(self.clock() - self.started)
        jobs = what.split(" and ")
        usual = history_module.usual_seconds(self.history.runs, jobs) if self.history else None
        took = f"Took {self.elapsed()}"
        if usual and seconds > 2 * usual:
            took += f", about {seconds / usual:.0f} times the usual {usual // 3600}h {(usual % 3600) // 60:02d}m"
        sentences.append(took + ".")

        # First line: what happened. Then one line per warning, then the
        # backup box's health (one line per pool, SMART and the BMC), then
        # notes such as a task that couldn't be verified.
        lines = [" ".join(sentences)]
        lines += [f"Warning: {w.rstrip('.')}." for w in warnings]
        lines += report.lines
        lines += self.notes

        details = {
            "jobs": jobs,
            "duration_seconds": seconds,
            "verified_datasets": self.verified,
            "pools": report.details,
            "postponed": False,
        }

        outcome = Outcome(status, f"TrueNAS {what} {verb}", "\n".join(lines), backed_up, details=details)

        if self.history:
            self.history.add({"finished": self.now(), "jobs": jobs, "status": status,
                              "seconds": seconds, "pools": report.pools})

        return self.finish(outcome)

    def on_battery(self) -> bool:
        """Whether the primary's UPS is on battery (UPS_CHECK), from its alerts.
        If the alerts can't be read, the run goes ahead."""

        if not self.s.ups_check:
            return False

        try:
            alerts = self.api.alerts()
        except ApiError as exc:
            log.warning("Could not read the primary's alerts to check its UPS: %s", exc)
            return False

        return any(a.get("klass") in UPS_ON_BATTERY and not a.get("dismissed") for a in alerts)

    def finish(self, outcome: Outcome) -> Outcome:

        if outcome.ok:
            log.info(outcome.message)
        else:
            log.warning(outcome.message)

        self.notifier.send(outcome.status, outcome.title, outcome.message, outcome.backed_up,
                           details=outcome.details)

        if self.journal:
            self.journal.clear()
        log.info("=== Run finished: %s ===", outcome.status)
        return outcome


# ---- wiring -------------------------------------------------------------------

def build(s: settings_module.Settings) -> BackupCycle:

    # The backup box's own API: shutdown (power.py), scrubs and health.
    box = None
    if s.has_backup_api:
        box = TrueNAS(s.backup_truenas_url, s.backup_truenas_api_key, verify_tls=s.backup_truenas_verify_tls)

    return BackupCycle(
        s,
        power=Power(s, backup_api=box),
        api=TrueNAS(s.truenas_url, s.truenas_api_key, verify_tls=s.truenas_verify_tls),
        notifier=Notifier(s),
        box=box,
        journal=Journal.for_settings(s),
        history=history_module.History.in_dir(s.data_dir),
    )


class RunLock:
    """An exclusive lock, so a manual run and a scheduled one never overlap."""

    def __init__(self, path: Path = LOCK_FILE):
        self.path = path
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "w")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self._fh.close()
            self._fh = None
            return False

    def release(self) -> None:
        if self._fh:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None


def run_locked(s: settings_module.Settings, no_shutdown: bool = False,
               replicate: bool = True, scrub: bool = False,
               resume: dict | None = None, quiet_postpone: bool = False) -> Outcome | None:
    """Runs one cycle unless another is running (then returns None)."""

    lock = RunLock()

    if not lock.acquire():
        log.warning("Another run is already in progress, so this one is skipped.")
        return None

    try:
        return build(s).run(no_shutdown=no_shutdown, replicate=replicate, scrub=scrub, resume=resume,
                            quiet_postpone=quiet_postpone)
    finally:
        lock.release()


# ---- the box on its own (Matrix commands: !wake, !shutdown) -------------------

def wake_box(s: settings_module.Settings, until: str) -> str | None:
    """Powers the backup box on and waits until it answers; returns what
    happened, or None when a run holds the lock. until: when it will be
    shut down again, for the message."""

    lock = RunLock()
    if not lock.acquire():
        return None

    try:
        cycle = build(s)
        try:
            cycle.start_backup_box()
        except Aborted as exc:
            return f"{exc}."
        return f"{s.display_name} is on and will be shut down at {until}."
    finally:
        lock.release()


def shut_down_box(s: settings_module.Settings) -> str | None:
    """Shuts the backup box down now; returns what happened, or None when a
    run holds the lock."""

    lock = RunLock()
    if not lock.acquire():
        return None

    try:
        cycle = build(s)
        if not cycle.power.is_on():
            return f"{s.display_name} is already off."
        if cycle.shut_down():
            return f"{s.display_name} shut down."
        return f"{s.display_name} did not shut down within {s.shutdown_timeout // 60} minutes. Check it."
    finally:
        lock.release()


def setup_logging(level: str = "info") -> None:
    """Plain lines on stdout, where `docker logs` finds them."""
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(description="Run one TrueNAS backup cycle now.")
    parser.add_argument("--no-shutdown", action="store_true", help="leave the backup box on afterwards")
    parser.add_argument("--scrub", action="store_true", help="also scrub the backup box's pools after the backup")
    parser.add_argument("--scrub-only", action="store_true", help="scrub the backup box's pools, no backup")
    parser.add_argument("--test-notify", action="store_true", help="only send a test message to Home Assistant and/or Matrix")
    args = parser.parse_args(argv)

    s, problems = settings_module.load()
    setup_logging(s.log_level)

    if args.test_notify:
        sent = Notifier(s).send(
            "test", "TrueNAS backup test",
            "Test message from the backup container. If you see this on your phone, alerts work.",
        )
        return 0 if sent else 1

    if problems:
        for problem in problems:
            log.error("Setting problem: %s", problem)
        return 2

    scrub = args.scrub or args.scrub_only

    if scrub and not s.has_backup_api:
        log.error("Scrubbing needs the backup box's API (BACKUP_TRUENAS_URL and BACKUP_TRUENAS_API_KEY).")
        return 2

    outcome = run_locked(s, no_shutdown=args.no_shutdown, replicate=not args.scrub_only, scrub=scrub)

    if outcome is None:
        return 1

    return 0 if outcome.ok else 1


if __name__ == "__main__":
    sys.exit(main())
