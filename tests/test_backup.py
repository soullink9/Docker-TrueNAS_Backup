"""Tests for backup.py: the whole cycle against fake power, API and Home Assistant."""

import unittest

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


class FakeApi:
    """Job states are handed out in order, one per poll."""

    def __init__(self, tasks=None, job_states=None, final_state="FINISHED", fail_start=False):
        self.tasks = tasks if tasks is not None else {"Primary to backup": 7}
        self.job_states = list(job_states) if job_states is not None else ["RUNNING", "SUCCESS"]
        self.final_state = final_state
        self.fail_start = fail_start
        self.runs = []

    def find_replication(self, name):
        return {"id": self.tasks[name], "name": name} if name in self.tasks else None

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

    def send(self, status, title, message, backed_up=False):
        self.sent.append((status, title, message, backed_up))
        return True


def pool(name="tank", used=50, scan_state="FINISHED", scan_errors=0, scanning=False, healthy=True):
    return {
        "name": name, "status": "ONLINE" if healthy else "DEGRADED", "healthy": healthy,
        "status_detail": None if healthy else "One or more devices are faulted.",
        "size": 100 * 2**40, "allocated": used * 2**40, "free": (100 - used) * 2**40,
        "scan": {"function": "SCRUB", "state": "SCANNING" if scanning else scan_state, "errors": scan_errors},
        "topology": {"data": [{"type": "MIRROR", "children": [
            {"type": "DISK", "stats": {"read_errors": 0, "write_errors": 0, "checksum_errors": 0}},
        ]}]},
    }


class FakeBox:
    """The backup box's own API. scrub_states: one job state per poll."""

    def __init__(self, pools=None, alerts=(), scrub_states=("RUNNING", "SUCCESS"), down=False):
        self._pools = pools if pools is not None else [pool()]
        self._alerts = list(alerts)
        self.scrub_states = list(scrub_states)
        self.down = down
        self.scrubbed = []

    def pools(self):
        if self.down:
            raise ApiError("cannot connect")
        return self._pools

    def alerts(self):
        return self._alerts

    def start_scrub(self, name):
        self.scrubbed.append(name)
        return 500 + len(self.scrubbed)

    def job(self, job_id):
        state = self.scrub_states.pop(0) if self.scrub_states else "RUNNING"
        if state == "SUCCESS":
            # The scrub has ended: the pool shows it as finished.
            for p in self._pools:
                if p["scan"]["state"] == "SCANNING":
                    p["scan"]["state"] = "FINISHED"
        return {"id": job_id, "state": state, "error": "pool is busy" if state == "FAILED" else None}


def make(power=None, api=None, box=None, **env):
    s, problems = settings.load(dict(ENV, **env))
    assert problems == [], problems
    clock = Clock()
    cycle = backup.BackupCycle(
        s, power or FakePower(), api or FakeApi(), FakeNotifier(), box=box,
        sleep=clock.sleep, clock=clock.time,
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

    def test_backup_and_scrub_share_one_power_on(self):
        box = FakeBox(pools=[pool("tank"), pool("cold")], scrub_states=["SUCCESS", "SUCCESS"])
        cycle = make(box=box)
        outcome = cycle.run(scrub=True)
        self.assertEqual(outcome.title, "TrueNAS backup and scrub succeeded")
        self.assertEqual(box.scrubbed, ["tank", "cold"])
        self.assertEqual(cycle.power.calls, ["on", "shut_down"])
        self.assertTrue(outcome.backed_up)

    def test_backup_pools_limits_the_scrub(self):
        box = FakeBox(pools=[pool("tank"), pool("cold")], scrub_states=["SUCCESS"])
        make(box=box, BACKUP_POOLS="cold").run(replicate=False, scrub=True)
        self.assertEqual(box.scrubbed, ["cold"])

    def test_scrub_errors_are_a_failure(self):
        box = FakeBox(pools=[pool(scan_errors=3)], scrub_states=["SUCCESS"])
        outcome = make(box=box).run(scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertIn("Scrub of tank found 3 errors", outcome.message)
        self.assertTrue(outcome.backed_up)                   # the replication itself worked

    def test_failed_scrub_job(self):
        outcome = make(box=FakeBox(scrub_states=["FAILED"])).run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertIn("pool is busy", outcome.message)

    def test_resumed_scrub_is_followed_not_restarted(self):
        box = FakeBox(pools=[pool(scanning=True)])
        box.job = None                                       # no job: it is followed through the pool
        polls = iter([True, True, False])

        def pools():
            p = box._pools[0]
            p["scan"]["state"] = "SCANNING" if next(polls, False) else "FINISHED"
            return box._pools

        box.pools = pools
        outcome = make(box=box).run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(box.scrubbed, [])

    def test_scrub_timeout_leaves_the_box_on(self):
        box = FakeBox(scrub_states=[])                       # RUNNING forever
        cycle = make(box=box, SCRUB_TIMEOUT="3600", SHUTDOWN_ON_FAILURE="yes")
        outcome = cycle.run(replicate=False, scrub=True)
        self.assertEqual(outcome.status, "failure")
        self.assertNotIn("shut_down", cycle.power.calls)
        self.assertIn("still running after 1h", outcome.message)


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


if __name__ == "__main__":
    unittest.main()
