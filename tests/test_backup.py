"""Tests for backup.py: the whole cycle against fake power, API and Home Assistant."""

import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401  (sets up the import path)

import backup
import settings
from truenas_api import ApiError

ENV = {
    "BACKUP_HOST": "192.168.1.20",
    "BACKUP_NAME": "backup box",
    "IPMI_HOST": "192.168.1.21",
    "IPMI_USER": "backupctl",
    "IPMI_PASSWORD": "secret",
    "TRUENAS_URL": "wss://127.0.0.1/api/current",
    "TRUENAS_API_KEY": "1-abc",
    "REPLICATION_TASKS": "Primary to backup",
    "RETRY_WAIT": "300",
}


class Clock:
    """A fake clock: sleeping just moves time forward."""

    def __init__(self):
        self.now = 1_000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakePower:

    def __init__(self, on=False, boots=True, powers_off=True, power_on_works=True):
        self.on = on
        self.boots = boots
        self.powers_off = powers_off
        self.power_on_works = power_on_works
        self.calls = []
        self.ipmi_calls = []

    def is_on(self):
        return self.on

    confirms_power_state = True

    def power_on(self):
        self.calls.append("on")
        if self.power_on_works:
            self.on = self.boots
            return "ipmi"
        return None

    def host_up(self):
        return self.on

    def shut_down(self):
        self.calls.append("shut_down")
        if self.powers_off:
            self.on = False
        return "api"

    def is_off(self):
        return not self.on

    def ipmi(self, *args):
        """The BMC: no sensors and an empty event log unless a test sets them."""
        self.ipmi_calls.append(" ".join(args))
        return True, getattr(self, "bmc_" + args[0], "")


class FakeApi:
    """Job states are handed out in order, one per poll."""

    def __init__(self, tasks=None, job_states=None, final_state="FINISHED", fail_start=False,
                 alerts=(), snapshots=None, task_fields=None):
        self.tasks = tasks if tasks is not None else {"Primary to backup": 7}
        self.job_states = list(job_states) if job_states is not None else ["RUNNING", "SUCCESS"]
        self.final_state = final_state
        self.fail_start = fail_start
        self.runs = []
        self._alerts = list(alerts)
        self.snapshots = snapshots or {}          # dataset -> snapshot names
        self.task_fields = task_fields or {}      # extra fields of every task (verify.py)

    def find_replication(self, name):
        return dict(self.task_fields, id=self.tasks[name], name=name) if name in self.tasks else None

    def alerts(self):
        return self._alerts

    def snapshot_names(self, datasets):
        return {d: list(self.snapshots.get(d, [])) for d in datasets}

    def run_replication(self, task_id):
        if self.fail_start:
            raise ApiError("replication.run: boom")
        self.runs.append(task_id)
        return 100 + len(self.runs)

    def job(self, job_id):
        state = self.job_states.pop(0) if self.job_states else "RUNNING"
        if state == "API_DOWN":
            raise ApiError("cannot connect")
        return {"id": job_id, "state": state, "error": "cannot receive: dataset busy" if state == "FAILED" else None}

    def replication_state(self, task_id):
        return {"state": self.final_state, "datetime": {"$date": 2_000_000}}


class FakeNotifier:

    def __init__(self):
        self.sent = []
        self.details = []

    def send(self, status, title, message, backed_up=False, details=None):
        self.sent.append((status, title, message, backed_up))
        self.details.append(details)
        return True


def pool(name="tank", used=50, healthy=True, scanning=False):
    return {
        "name": name, "status": "ONLINE" if healthy else "DEGRADED", "healthy": healthy,
        "status_detail": None if healthy else "One or more devices are faulted.",
        "size": 100 * 2**40, "allocated": used * 2**40, "free": (100 - used) * 2**40,
        # The last scrub, long ago (or one running now).
        "scan": {"function": "SCRUB", "state": "SCANNING" if scanning else "FINISHED", "errors": 0,
                 "start_time": {"$date": 1_000}, "end_time": None if scanning else {"$date": 2_000},
                 "pause": None},
        "topology": {"data": [{"type": "MIRROR", "children": [
            {"type": "DISK", "stats": {"read_errors": 0, "write_errors": 0, "checksum_errors": 0}},
        ]}]},
    }


class FakeBox:
    """The backup box's own API. A scrub runs for `polls` looks at the pools,
    then finishes with errors[pool] errors. scrub_job: the job's state."""

    def __init__(self, pools=None, alerts=(), polls=2, errors=None, scrub_job="RUNNING", down=False,
                 snapshots=None):
        self._pools = pools if pools is not None else [pool()]
        self._alerts = list(alerts)
        self.snapshots = snapshots or {}          # dataset -> snapshot names
        self.polls = polls
        self.errors = errors or {}
        self.scrub_job = scrub_job
        self.down = down
        self.scrubbed = []
        self.running = {}          # pool -> looks left before it finishes
        self.max_parallel = 0

    def pools(self):
        if self.down:
            raise ApiError("cannot connect")
        for p in self._pools:
            name, scan = p["name"], p["scan"]
            if scan["state"] == "SCANNING" and name in self.running:
                self.running[name] -= 1
                if self.running[name] <= 0:
                    del self.running[name]
                    scan.update(state="FINISHED", errors=self.errors.get(name, 0), end_time={"$date": 9_000_000})
        return self._pools

    def alerts(self):
        return self._alerts

    def start_scrub(self, name):
        self.scrubbed.append(name)
        if self.scrub_job != "FAILED":
            p = next(p for p in self._pools if p["name"] == name)
            p["scan"].update(state="SCANNING", start_time={"$date": 5_000_000}, end_time=None)
            self.running[name] = self.polls
            self.max_parallel = max(self.max_parallel, len(self.running))
        return 500 + len(self.scrubbed)

    def job(self, job_id):
        return {"id": job_id, "state": self.scrub_job,
                "error": "pool is busy" if self.scrub_job == "FAILED" else None}

    def snapshot_names(self, datasets):
        if self.down:
            raise ApiError("cannot connect")
        return {d: list(self.snapshots.get(d, [])) for d in datasets}


def make(power=None, api=None, box=None, journal=None, history=None, now=None, **env):
    s, problems = settings.load(dict(ENV, **env))
    assert problems == [], problems
    clock = Clock()
    cycle = backup.BackupCycle(
        s, power or FakePower(), api or FakeApi(), FakeNotifier(), box=box, journal=journal,
        history=history, sleep=clock.sleep, clock=clock.time, now=now or (lambda: 1_800_000_000.0),
    )
    return cycle


class CycleTest(unittest.TestCase):

    def test_success_powers_on_replicates_and_powers_off(self):
        cycle = make()
        outcome = cycle.run()
        self.assertEqual(outcome.status, "success")
        self.assertEqual(cycle.power.calls, ["on", "shut_down"])
        self.assertEqual(cycle.api.runs, [7])
        self.assertEqual(cycle.notifier.sent[0][0], "success")
        self.assertTrue(cycle.notifier.sent[0][3])          # backed_up
        self.assertIn("shut down", outcome.message)

    def test_already_on_is_left_on(self):
        cycle = make(power=FakePower(on=True))
        outcome = cycle.run()
        self.assertEqual(outcome.status, "success")
        self.assertEqual(cycle.power.calls, [])
        self.assertIn("already on", outcome.message)

    def test_already_on_powered_off_when_asked(self):
        cycle = make(power=FakePower(on=True), SHUTDOWN_IF_ALREADY_ON="true")
        cycle.run()
        self.assertEqual(cycle.power.calls, ["shut_down"])

    def test_no_shutdown(self):
        cycle = make()
        outcome = cycle.run(no_shutdown=True)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(cycle.power.calls, ["on"])

    def test_failure_retries_once_then_leaves_box_on(self):
        api = FakeApi(job_states=["FAILED", "FAILED"])
        cycle = make(api=api)
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertEqual(len(api.runs), 2)
        self.assertEqual(cycle.power.calls, ["on"])
        self.assertIn("dataset busy", outcome.message)
        self.assertIn("left as it is", outcome.message)

    def test_retry_that_works_is_a_success(self):
        api = FakeApi(job_states=["FAILED", "RUNNING", "SUCCESS"])
        cycle = make(api=api)
        self.assertEqual(cycle.run().status, "success")
        self.assertEqual(len(api.runs), 2)

    def test_failure_can_power_off(self):
        cycle = make(api=FakeApi(job_states=["FAILED", "FAILED"]), SHUTDOWN_ON_FAILURE="yes")
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertIn("shut_down", cycle.power.calls)
        self.assertIn("was powered off", outcome.message)

    def test_missing_task_is_not_retried(self):
        api = FakeApi(tasks={})
        cycle = make(api=api)
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertEqual(api.runs, [])
        self.assertIn("no replication task named 'Primary to backup'", outcome.message)

    def test_timeout_never_powers_off_a_running_replication(self):
        api = FakeApi(job_states=[])          # RUNNING forever
        cycle = make(api=api, REPLICATION_TIMEOUT="3600", SHUTDOWN_ON_FAILURE="yes")
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertNotIn("shut_down", cycle.power.calls)
        self.assertIn("still running after 1h", outcome.message)
        self.assertEqual(len(api.runs), 1)

    def test_short_api_outage_while_polling_is_tolerated(self):
        api = FakeApi(job_states=["API_DOWN", "API_DOWN", "RUNNING", "SUCCESS"])
        self.assertEqual(make(api=api).run().status, "success")

    def test_task_state_must_be_finished(self):
        api = FakeApi(final_state="ERROR")
        outcome = make(api=api, REPLICATION_RETRIES="0").run()
        self.assertEqual(outcome.status, "failure")
        self.assertIn("state ERROR", outcome.message)

    def test_start_error_is_retried(self):
        api = FakeApi(fail_start=True)
        outcome = make(api=api).run()
        self.assertEqual(outcome.status, "failure")
        self.assertIn("could not be started", outcome.message)

    def test_power_on_failure(self):
        cycle = make(power=FakePower(power_on_works=False))
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertIn("Could not power on backup box (ipmi failed)", outcome.message)
        self.assertEqual(cycle.api.runs, [])

    def test_box_that_never_boots(self):
        cycle = make(power=FakePower(boots=False), BOOT_TIMEOUT="60")
        outcome = cycle.run()
        self.assertEqual(outcome.status, "failure")
        self.assertIn("did not come up on port 22 within 1 minutes", outcome.message)

    def test_box_that_does_not_power_off_is_a_warning(self):
        cycle = make(power=FakePower(powers_off=False), SHUTDOWN_TIMEOUT="60")
        outcome = cycle.run()
        self.assertEqual(outcome.status, "warning")
        self.assertEqual(cycle.notifier.sent[0][0], "warning")
        self.assertTrue(outcome.backed_up)

    def test_several_tasks_run_in_order(self):
        api = FakeApi(tasks={"A": 1, "B": 2}, job_states=["SUCCESS", "SUCCESS"])
        make(api=api, REPLICATION_TASKS="A,B").run()
        self.assertEqual(api.runs, [1, 2])


class ScrubTest(unittest.TestCase):

    def test_scrub_only_powers_on_scrubs_and_powers_off(self):
        box = FakeBox()
        cycle = make(box=box)
        outcome = cycle.run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(cycle.api.runs, [])
        self.assertEqual(box.scrubbed, ["tank"])
        self.assertEqual(cycle.power.calls, ["on", "shut_down"])
        self.assertFalse(outcome.backed_up)                  # no backup, no missed-run reset
        self.assertEqual(outcome.title, "TrueNAS scrub succeeded")
        self.assertIn("Scrub of tank: no errors", outcome.message)

    def test_all_pools_scrub_at_the_same_time(self):
        box = FakeBox(pools=[pool("tank"), pool("cold"), pool("media")], polls=3)
        outcome = make(box=box).run(scrub=True)
        self.assertEqual(outcome.title, "TrueNAS backup and scrub succeeded")
        self.assertEqual(sorted(box.scrubbed), ["cold", "media", "tank"])
        self.assertEqual(box.max_parallel, 3)
        self.assertTrue(outcome.backed_up)

    def test_backup_pools_limits_the_scrub(self):
        box = FakeBox(pools=[pool("tank"), pool("cold")])
        make(box=box, BACKUP_POOLS="cold").run(replicate=False, scrub=True)
        self.assertEqual(box.scrubbed, ["cold"])

    def test_scrub_errors_are_a_failure_for_that_pool_only(self):
        box = FakeBox(pools=[pool("tank"), pool("cold")], errors={"tank": 3})
        outcome = make(box=box).run(scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertIn("Scrub of tank found 3 errors", outcome.message)
        self.assertIn("Scrub of cold: no errors", outcome.message)
        self.assertTrue(outcome.backed_up)                   # the replication itself worked

    def test_scrub_that_never_starts(self):
        outcome = make(box=FakeBox(scrub_job="FAILED")).run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertIn("pool is busy", outcome.message)

    def test_running_scrub_is_followed_not_restarted(self):
        box = FakeBox(pools=[pool(scanning=True)])
        box.running["tank"] = 2
        outcome = make(box=box).run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(box.scrubbed, [])

    def test_backup_box_reboot_mid_scrub_is_waited_out(self):
        box = FakeBox(polls=20)
        real = box.pools
        looks = iter([True] * 3 + [False] * 8 + [True] * 100)   # 8 polls (4 min) unreachable

        def pools():
            if not next(looks):
                raise ApiError("cannot connect")
            return real()

        box.pools = pools
        outcome = make(box=box).run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "success")

    def test_scrub_timeout_leaves_the_box_on(self):
        box = FakeBox(polls=10_000)
        cycle = make(box=box, SCRUB_TIMEOUT="3600", SHUTDOWN_ON_FAILURE="yes")
        outcome = cycle.run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertNotIn("shut_down", cycle.power.calls)
        self.assertIn("Scrub of tank still running after 1h", outcome.message)


class InterruptionTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.journal = backup.Journal(Path(self.dir.name) / "run.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_journal_is_kept_during_a_run_and_removed_after(self):
        seen = []
        power = FakePower()
        original = power.power_on

        def power_on():
            seen.append(self.journal.read())
            return original()

        power.power_on = power_on
        make(power=power, box=FakeBox(), journal=self.journal).run(scrub=True)
        self.assertEqual(seen[0]["jobs"], ["backup", "scrub"])
        self.assertIsNone(self.journal.read())

    def test_resume_follows_the_running_scrub_and_powers_off(self):
        # The primary rebooted mid-scrub: the box is still on and scrubbing.
        box = FakeBox(pools=[pool("tank", scanning=True), pool("cold", scanning=True)])
        box.running.update(tank=2, cold=4)
        cut_off = {"jobs": ["scrub"], "started": 4_000, "was_on": False, "resumes": 0}
        self.journal.write(**cut_off)
        cycle = make(power=FakePower(on=True), box=box, journal=self.journal)
        outcome = cycle.run(replicate=False, scrub=True, resume=cut_off)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(box.scrubbed, [])                   # not restarted
        self.assertEqual(cycle.power.calls, ["shut_down"])   # it was off before the run
        self.assertIn("Resumed the run started", outcome.message)
        self.assertIsNone(self.journal.read())

    def test_resume_takes_a_scrub_that_finished_meanwhile(self):
        finished = pool("tank")
        finished["scan"].update(start_time={"$date": 4_500_000}, end_time={"$date": 8_000_000}, errors=2)
        box = FakeBox(pools=[finished])
        cut_off = {"jobs": ["scrub"], "started": 4_000, "was_on": False}
        outcome = make(power=FakePower(on=True), box=box).run(replicate=False, scrub=True, resume=cut_off)
        self.assertEqual(box.scrubbed, [])
        self.assertIn("Scrub of tank found 2 errors", outcome.message)

    def test_resume_starts_a_scrub_that_never_ran(self):
        box = FakeBox()                                       # last scrub long before the run
        cut_off = {"jobs": ["scrub"], "started": 4_000, "was_on": None}
        make(power=FakePower(on=True), box=box).run(replicate=False, scrub=True, resume=cut_off)
        self.assertEqual(box.scrubbed, ["tank"])

    def test_resume_leaves_a_box_on_that_was_already_on(self):
        cut_off = {"jobs": ["backup"], "started": 4_000, "was_on": True}
        cycle = make(power=FakePower(on=True))
        cycle.run(resume=cut_off)
        self.assertEqual(cycle.power.calls, [])


class HealthReportTest(unittest.TestCase):

    def test_healthy_box_is_in_the_success_report(self):
        outcome = make(box=FakeBox(pools=[pool(used=40)])).run()
        self.assertEqual(outcome.status, "success")
        self.assertIn("tank: ONLINE, 40% used, 60.0 TiB free", outcome.message)
        self.assertIn("SMART: no problems reported", outcome.message)

    def test_low_space_is_a_warning_but_still_backed_up(self):
        outcome = make(box=FakeBox(pools=[pool(used=91)]), SPACE_WARN_PERCENT="90").run()
        self.assertEqual(outcome.status, "warning")
        self.assertTrue(outcome.backed_up)
        self.assertIn("Pool tank is 91% full (warning at 90%)", outcome.message)
        self.assertEqual(outcome.title, "TrueNAS backup needs a look")

    def test_smart_alert_is_a_warning(self):
        alert = {"klass": "SMARTFailedSelfTest", "formatted": "sdb (ZL123) failed a SMART selftest.", "dismissed": False}
        outcome = make(box=FakeBox(alerts=[alert])).run()
        self.assertEqual(outcome.status, "warning")
        self.assertIn("SMART: sdb (ZL123) failed a SMART selftest", outcome.message)

    def test_unreachable_api_is_a_warning(self):
        outcome = make(box=FakeBox(down=True)).run()
        self.assertEqual(outcome.status, "warning")
        self.assertIn("Health check failed", outcome.message)

    def test_no_box_api_means_no_health_section(self):
        outcome = make().run()
        self.assertNotIn("SMART", outcome.message)


TASK_FIELDS = {
    "direction": "PUSH", "transport": "SSH", "source_datasets": ["tank/data"],
    "target_dataset": "backup/tank-data", "periodic_snapshot_tasks": [{"naming_schema": "auto-%Y-%m-%d_%H-%M"}],
}
NEWEST = "auto-2026-12-20_00-00"


class VerifyTest(unittest.TestCase):

    def api(self, **kw):
        return FakeApi(task_fields=TASK_FIELDS,
                       snapshots={"tank/data": ["auto-2026-12-13_00-00", NEWEST]}, **kw)

    def test_newest_snapshot_on_the_target_is_verified(self):
        box = FakeBox(snapshots={"backup/tank-data": ["auto-2026-12-13_00-00", NEWEST]})
        outcome = make(api=self.api(), box=box).run()
        self.assertEqual(outcome.status, "success")
        self.assertIn("Replication succeeded and was verified on 1 dataset.", outcome.message)
        self.assertEqual(outcome.details["verified_datasets"], 1)

    def test_missing_snapshot_fails_after_a_retry(self):
        api = self.api(job_states=["SUCCESS", "SUCCESS"])
        box = FakeBox(snapshots={"backup/tank-data": ["auto-2026-12-13_00-00"]})
        outcome = make(api=api, box=box).run()
        self.assertEqual(outcome.status, "failure")
        self.assertEqual(len(api.runs), 2)
        self.assertIn(f"tank/data@{NEWEST} is not on the target (backup/tank-data)", outcome.message)
        self.assertFalse(outcome.backed_up)

    def test_retry_that_delivers_is_a_success(self):
        api = self.api(job_states=["SUCCESS", "SUCCESS"])
        box = FakeBox(snapshots={"backup/tank-data": []})
        real = api.run_replication

        def run_replication(task_id):
            if api.runs:                                    # the second run delivers
                box.snapshots["backup/tank-data"] = [NEWEST]
            return real(task_id)

        api.run_replication = run_replication
        self.assertEqual(make(api=api, box=box).run().status, "success")

    def test_task_that_cannot_be_checked_is_a_note(self):
        api = FakeApi(task_fields=dict(TASK_FIELDS, name_regex="auto-.*"))
        outcome = make(api=api, box=FakeBox()).run()
        self.assertEqual(outcome.status, "success")
        self.assertIn("Not verified: 'Primary to backup' picks snapshots by a name regex", outcome.message)

    def test_can_be_turned_off(self):
        box = FakeBox(snapshots={})
        outcome = make(api=self.api(), box=box, VERIFY_REPLICATION="false").run()
        self.assertEqual(outcome.status, "success")
        self.assertIn("Replication succeeded.", outcome.message)


class UpsTest(unittest.TestCase):

    ON_BATTERY = [{"klass": "UPSOnBattery", "dismissed": False}]

    def test_on_battery_postpones_without_powering_on(self):
        cycle = make(api=FakeApi(alerts=self.ON_BATTERY))
        outcome = cycle.run()
        self.assertTrue(outcome.postponed)
        self.assertEqual(outcome.title, "TrueNAS backup postponed")
        self.assertEqual(cycle.power.calls, [])
        self.assertEqual(cycle.api.runs, [])
        self.assertEqual(cycle.notifier.sent[0][0], "warning")

    def test_a_retry_is_postponed_quietly(self):
        cycle = make(api=FakeApi(alerts=self.ON_BATTERY))
        self.assertTrue(cycle.run(quiet_postpone=True).postponed)
        self.assertEqual(cycle.notifier.sent, [])

    def test_other_alerts_and_the_setting(self):
        online = [{"klass": "UPSOnline", "dismissed": False}]
        self.assertFalse(make(api=FakeApi(alerts=online)).run().postponed)
        self.assertFalse(make(api=FakeApi(alerts=self.ON_BATTERY), UPS_CHECK="false").run().postponed)

    def test_a_resumed_run_carries_on(self):
        cut_off = {"jobs": ["backup"], "started": 4_000, "was_on": False}
        outcome = make(api=FakeApi(alerts=self.ON_BATTERY), power=FakePower(on=True)).run(resume=cut_off)
        self.assertFalse(outcome.postponed)


class TrendAndHardwareTest(unittest.TestCase):

    NOW = 1_800_000_000.0

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        from history import History
        self.history = History(Path(self.dir.name) / "history.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_runs_are_recorded_and_trends_reported(self):
        for days, used in ((21, 85), (14, 86), (7, 87)):
            self.history.add({"finished": self.NOW - days * 86400, "jobs": ["backup"], "status": "success",
                              "seconds": 3600, "pools": {"tank": {"size": 100 * 2**40, "allocated": used * 2**40}}})
        cycle = make(box=FakeBox(pools=[pool(used=88)]), history=self.history, now=lambda: self.NOW,
                     SPACE_WARN_PERCENT="0")
        outcome = cycle.run()
        self.assertIn("tank: ONLINE, 88% used, 12.0 TiB free, +1.0 TiB since the last run, full in about 12 weeks",
                      outcome.message)
        self.assertEqual(outcome.status, "success")              # 12 weeks is not under 12
        self.assertEqual(outcome.details["pools"][0]["full_in_weeks"], 12.0)
        self.assertEqual(len(self.history.runs), 4)
        self.assertEqual(self.history.runs[-1]["pools"]["tank"]["allocated"], 88 * 2**40)

    def test_filling_up_soon_is_a_warning(self):
        for days, used in ((21, 85), (14, 87), (7, 89)):
            self.history.add({"finished": self.NOW - days * 86400, "pools": {
                "tank": {"size": 100 * 2**40, "allocated": used * 2**40}}})
        outcome = make(box=FakeBox(pools=[pool(used=91)]), history=self.history, now=lambda: self.NOW,
                       SPACE_WARN_PERCENT="0").run()
        self.assertEqual(outcome.status, "warning")
        self.assertIn("Pool tank will be full in about 4 weeks at its current growth", outcome.message)

    def test_a_slow_run_says_so(self):
        for days in (21, 14, 7):
            self.history.add({"finished": self.NOW - days * 86400, "jobs": ["backup"], "status": "success",
                              "seconds": 600})
        api = FakeApi(job_states=["RUNNING"] * 5 + ["SUCCESS"])            # 3 minutes of polling, after 20 of settling
        outcome = make(api=api, history=self.history, SETTLE_SECONDS="1200").run()
        self.assertIn("Took 0h 23m, about 2 times the usual 0h 10m.", outcome.message)

    def test_bmc_sensors_and_new_events(self):
        self.history.set("bmc_sel_last", 1)
        power = FakePower()
        power.bmc_sdr = "CPU Temp | 91 degrees C | cr\nFAN1 | 1200 RPM | ok"
        power.bmc_sel = ("1 | 12/07/2026 | 01:00 | Memory | Correctable ECC | Asserted\n"
                         "2 | 12/20/2026 | 01:00 | Memory | Correctable ECC | Asserted")
        outcome = make(power=power, history=self.history).run()
        self.assertEqual(outcome.status, "warning")
        self.assertIn("BMC: 2 sensors read, 1 out of range, hottest CPU Temp 91 °C", outcome.message)
        self.assertIn("Warning: BMC sensor CPU Temp: 91 degrees C (cr).", outcome.message)
        self.assertIn("Warning: BMC event: 12/20/2026 01:00 Memory Correctable ECC Asserted.", outcome.message)
        self.assertNotIn("12/07/2026", outcome.message)
        self.assertEqual(self.history.get("bmc_sel_last"), 2)
        self.assertEqual(power.ipmi_calls, ["sdr list", "sel elist"])

    def test_bmc_check_can_be_turned_off(self):
        power = FakePower()
        make(power=power, IPMI_SENSORS="false").run()
        self.assertEqual(power.ipmi_calls, [])


if __name__ == "__main__":
    unittest.main()
