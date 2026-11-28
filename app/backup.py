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
  1. If the backup box is off, power it on with the methods in
     POWER_ON_ORDER that are configured (IPMI, Wake-on-LAN). If it is
     already on, it is left on at the end, unless SHUTDOWN_IF_ALREADY_ON is
     true.
  2. Wait for it to answer on CHECK_PORT (SSH), then SETTLE_SECONDS more.
  3. Backup: run each replication task in REPLICATION_TASKS through the
     primary's TrueNAS API, wait for its job, and check the task's state is
     FINISHED. A failed task is retried REPLICATION_RETRIES times.
  4. Scrub: scrub each pool on the backup box (BACKUP_POOLS, default all)
     through its own API, one at a time, and check what each scrub found.
  5. Health: the backup box's pool states, used space and disk errors, and
     the SMART problems TrueNAS reports (health.py). Needs its API.
  6. Shut it down with the methods in POWER_OFF_ORDER that are configured
     (its own TrueNAS API, IPMI soft-off) and wait until it is off: IPMI's
     power status when available, else until it stops answering.
  7. Send the result to Home Assistant.

A failed replication or a scrub that found errors is a failure; health
problems and a box that won't shut down are warnings. Only one cycle runs at
a time; a second one started meanwhile exits at once.
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import health as health_module
import settings as settings_module
from notify import Notifier
from power import Power
from truenas_api import ApiError, TrueNAS


log = logging.getLogger("backup")

LOCK_FILE = Path("/tmp/truenas-backup/run.lock")

# How often a running replication or scrub is checked.
POLL_SECONDS = 30

# How often the backup box is checked while booting or shutting down.
BOOT_POLL_SECONDS = 10
SHUTDOWN_POLL_SECONDS = 15

# How many API failures in a row are tolerated while a job runs.
MAX_POLL_ERRORS = 10

# Job states that end a middleware job.
FINISHED_JOB_STATES = {"SUCCESS"}
FAILED_JOB_STATES = {"FAILED", "ABORTED"}


@dataclass
class Outcome:
    """The result of one cycle; it is what Home Assistant receives."""

    status: str              # success | failure | warning
    title: str
    message: str
    backed_up: bool = False  # every replication finished (feeds the missed-run check)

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
    sleep and clock are injectable so the tests can run a 12-hour
    replication in milliseconds.
    """

    def __init__(self, s: settings_module.Settings, power, api, notifier, box=None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.s = s
        self.power = power
        self.api = api
        self.notifier = notifier
        self.box = box
        self.sleep = sleep
        self.clock = clock
        self.started = 0.0
        self.was_on = False
        self.still_running = False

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
        can't be reached; a few of those in a row are tolerated. Raises
        JobFailed(still_running=True) on timeout or a lasting API outage.
        """

        deadline = self.clock() + timeout
        errors = 0

        while True:

            self.sleep(POLL_SECONDS)

            try:
                if done():
                    return
                errors = 0
            except ApiError as exc:
                errors += 1
                log.warning("Checking %s failed (%d in a row): %s", what, errors, exc)
                if errors >= MAX_POLL_ERRORS:
                    raise JobFailed(f"{what}: lost contact with the TrueNAS API ({exc})",
                                    retry=False, still_running=True) from None

            if self.clock() >= deadline:
                raise JobFailed(f"{what} was still running after {timeout // 3600}h",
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

    def scrub_pool(self, name: str) -> str:
        """Scrub one pool to the end; returns the result for the report.

        Raises JobFailed when the scrub could not run or found errors. A
        scrub cut short by an earlier shutdown resumes at boot; then that
        scrub is followed instead of starting a new one.
        """

        pool = self.find_pool(name)
        scan = pool.get("scan") or {}

        if scan.get("function") == "SCRUB" and scan.get("state") == "SCANNING":
            log.info("A scrub of %s is already running (resumed at boot); following it.", name)
            done = lambda: (self.find_pool(name).get("scan") or {}).get("state") != "SCANNING"  # noqa: E731
        else:
            log.info("Starting a scrub of %s.", name)
            try:
                job_id = self.box.start_scrub(name)
            except ApiError as exc:
                raise JobFailed(f"Scrub of {name} could not be started: {exc}") from None
            done = lambda: job_done(self.box.job(job_id) or {}, f"Scrub of {name}")  # noqa: E731

        started = self.clock()
        self.follow(f"Scrub of {name}", done, self.s.scrub_timeout)
        took = int(self.clock() - started)

        scan = self.find_pool(name).get("scan") or {}

        if scan.get("state") != "FINISHED":
            raise JobFailed(f"Scrub of {name} ended {scan.get('state') or 'without a result'}")

        errors = int(scan.get("errors") or 0)

        if errors:
            raise JobFailed(f"Scrub of {name} found {errors} errors")

        log.info("Scrub of %s finished with no errors.", name)
        return f"Scrub of {name}: no errors ({took // 3600}h {(took % 3600) // 60:02d}m)"

    def find_pool(self, name: str) -> dict:
        for pool in self.box.pools():
            if pool.get("name") == name:
                return pool
        raise JobFailed(f"Scrub of {name}: no pool named {name} on the backup box")

    def scrub(self) -> tuple[list[str], list[str]]:
        """Scrubs every pool, one after another; returns (results, failures)."""

        results: list[str] = []
        failures: list[str] = []

        try:
            names = self.s.backup_pools or [p["name"] for p in self.box.pools()]
        except ApiError as exc:
            return results, [f"Scrub: cannot list the backup box's pools: {exc}"]

        for name in names:
            try:
                results.append(self.scrub_pool(name))
            except ApiError as exc:
                failures.append(f"Scrub of {name}: {exc}")
            except JobFailed as exc:
                failures.append(exc.reason)
                if exc.still_running:
                    self.still_running = True
                    break

        return results, failures

    # ---- health -------------------------------------------------------------

    def health(self) -> health_module.Health:
        """The backup box's pools and SMART status; empty without its API."""

        if not self.box:
            return health_module.Health()

        try:
            return health_module.report(
                self.box.pools(), self.box.alerts(),
                self.s.backup_pools, self.s.space_warn_percent,
            )
        except ApiError as exc:
            return health_module.Health(warnings=[f"Health check failed: {exc}"])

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

    def run(self, no_shutdown: bool = False, replicate: bool = True, scrub: bool = False) -> Outcome:

        self.started = self.clock()
        self.was_on = False
        self.still_running = False

        what = " and ".join(w for w, on in (("backup", replicate), ("scrub", scrub)) if on)

        log.info("=== %s run started ===", what.capitalize())

        failures: list[str] = []   # make the run a failure
        warnings: list[str] = []   # make it a warning
        done: list[str] = []       # what worked
        backed_up = False
        box_up = True

        try:
            self.start_backup_box()
        except Aborted as exc:
            failures.append(str(exc))
            box_up = self.power.host_up()

        if box_up and not failures:

            if replicate:
                failed = self.replicate()
                if failed:
                    failures.append("Replication failed: " + "; ".join(failed))
                else:
                    backed_up = True
                    done.append("Replication succeeded.")

            if scrub and self.still_running:
                warnings.append("Scrub skipped: a replication is still running.")
            elif scrub:
                results, failed = self.scrub()
                done.extend(f"{r}." for r in results)
                failures.extend(failed)

        report = self.health() if box_up else health_module.Health()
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
        sentences.append(f"Took {self.elapsed()}.")

        # First line: what happened. Then one line per warning, then the
        # backup box's health (one line per pool, and SMART).
        lines = [" ".join(sentences)]
        lines += [f"Warning: {w.rstrip('.')}." for w in warnings]
        lines += report.lines

        return self.finish(Outcome(status, f"TrueNAS {what} {verb}", "\n".join(lines), backed_up))

    def finish(self, outcome: Outcome) -> Outcome:

        if outcome.ok:
            log.info(outcome.message)
        else:
            log.warning(outcome.message)

        self.notifier.send(outcome.status, outcome.title, outcome.message, outcome.backed_up)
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
               replicate: bool = True, scrub: bool = False) -> Outcome | None:
    """Runs one cycle unless another is running (then returns None)."""

    lock = RunLock()

    if not lock.acquire():
        log.warning("Another run is already in progress, so this one is skipped.")
        return None

    try:
        return build(s).run(no_shutdown=no_shutdown, replicate=replicate, scrub=scrub)
    finally:
        lock.release()


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(description="Run one TrueNAS backup cycle now.")
    parser.add_argument("--no-shutdown", action="store_true", help="leave the backup box on afterwards")
    parser.add_argument("--scrub", action="store_true", help="also scrub the backup box's pools after the backup")
    parser.add_argument("--scrub-only", action="store_true", help="scrub the backup box's pools, no backup")
    parser.add_argument("--test-notify", action="store_true", help="only send a test message to Home Assistant")
    args = parser.parse_args(argv)

    setup_logging()
    s, problems = settings_module.load()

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
