"""Tests for verify.py, history.py and bmc.py: plain data in, data out."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import support  # noqa: F401  (sets up the import path)

import bmc
import history
import verify

SCHEMA = "auto-%Y-%m-%d_%H-%M"

TASK = {
    "name": "Primary to backup", "direction": "PUSH", "transport": "SSH",
    "source_datasets": ["tank/data"], "target_dataset": "backup/tank-data",
    "periodic_snapshot_tasks": [{"naming_schema": SCHEMA}], "also_include_naming_schema": [],
    "naming_schema": [], "name_regex": None, "only_matching_schedule": False,
}

DAY = 86400


class VerifyTest(unittest.TestCase):

    def test_one_source_maps_to_the_target_itself(self):
        self.assertEqual(verify.target_dataset(TASK, "tank/data"), "backup/tank-data")

    def test_several_sources_map_below_the_target(self):
        task = dict(TASK, source_datasets=["tank/data", "tank/photos"], target_dataset="backup/tank")
        self.assertEqual(verify.target_dataset(task, "tank/data"), "backup/tank/data")
        self.assertEqual(verify.target_dataset(task, "tank/photos"), "backup/tank/photos")
        # Siblings whose names share a prefix: the common parent is "tank/".
        task = dict(task, source_datasets=["tank/app", "tank/apps"])
        self.assertEqual(verify.target_dataset(task, "tank/apps"), "backup/tank/apps")

    def test_newest_goes_by_the_time_in_the_name(self):
        names = ["auto-2026-12-14_00-00", "manual-before-upgrade", "auto-2026-12-20_00-00", "auto-2026-12-07_00-00"]
        self.assertEqual(verify.newest(names, [SCHEMA]), "auto-2026-12-20_00-00")
        self.assertIsNone(verify.newest(["manual"], [SCHEMA]))

    def test_utc_offset_and_epoch_schemas(self):
        self.assertIsNotNone(verify.snapshot_time("snap-2026-12-20_01-00--0100", "snap-%Y-%m-%d_%H-%M%z"))
        self.assertEqual(verify.snapshot_time("e-1700000000", "e-%s"), 1700000000.0)
        self.assertIsNone(verify.snapshot_time("e-x", "e-%s"))

    def test_plan_and_missing(self):
        plan = verify.plan(TASK, {"tank/data": ["auto-2026-12-13_00-00", "auto-2026-12-20_00-00"]})
        self.assertEqual(plan.expected, {"tank/data": ("backup/tank-data", "auto-2026-12-20_00-00")})
        self.assertEqual(plan.target_side, "backup")
        self.assertEqual(verify.missing(plan, {"backup/tank-data": ["auto-2026-12-20_00-00"]}), [])
        self.assertEqual(verify.missing(plan, {"backup/tank-data": ["auto-2026-12-13_00-00"]}),
                         ["tank/data@auto-2026-12-20_00-00 is not on the target (backup/tank-data)"])
        self.assertEqual(verify.checked(plan), 1)

    def test_local_task_is_checked_on_the_primary(self):
        self.assertEqual(verify.plan(dict(TASK, transport="LOCAL"), {}).target_side, "primary")

    def test_tasks_that_cannot_be_checked(self):
        for change, why in (({"direction": "PULL"}, "pull task"), ({"name_regex": "auto-.*"}, "name regex"),
                            ({"only_matching_schedule": True}, "schedule"),
                            ({"periodic_snapshot_tasks": []}, "no naming schema")):
            with self.assertRaisesRegex(verify.Unverifiable, why):
                verify.plan(dict(TASK, **change), {})


def run(days_ago, allocated_tib, now, jobs=("backup",), seconds=3600, status="success"):
    return {"finished": now - days_ago * DAY, "jobs": list(jobs), "status": status, "seconds": seconds,
            "pools": {"tank": {"size": 100 * 2**40, "allocated": allocated_tib * 2**40}}}


class HistoryTest(unittest.TestCase):

    NOW = 1_800_000_000.0

    def test_growth_since_the_last_run(self):
        runs = [run(14, 40, self.NOW), run(7, 41, self.NOW)]
        self.assertEqual(history.growth(runs, "tank", 42 * 2**40), 2**40)
        self.assertIsNone(history.growth([], "tank", 1))

    def test_full_forecast(self):
        # 1 TiB a week, 50 TiB free: 50 weeks.
        runs = [run(21, 47, self.NOW), run(14, 48, self.NOW), run(7, 49, self.NOW)]
        weeks = history.weeks_until_full(runs, "tank", self.NOW, 100 * 2**40, 50 * 2**40)
        self.assertAlmostEqual(weeks, 50, places=3)

    def test_no_forecast_without_enough_history_or_growth(self):
        self.assertIsNone(history.weeks_until_full([run(7, 49, self.NOW)], "tank", self.NOW, 100 * 2**40, 50 * 2**40))
        flat = [run(21, 50, self.NOW), run(14, 50, self.NOW), run(7, 50, self.NOW)]
        self.assertIsNone(history.weeks_until_full(flat, "tank", self.NOW, 100 * 2**40, 50 * 2**40))
        old = [run(400, 10, self.NOW), run(300, 20, self.NOW)]                 # outside the 90 days
        self.assertIsNone(history.weeks_until_full(old, "tank", self.NOW, 100 * 2**40, 50 * 2**40))

    def test_usual_run_time(self):
        runs = [run(30, 1, self.NOW, seconds=3000), run(20, 1, self.NOW, seconds=3600),
                run(10, 1, self.NOW, seconds=4000), run(5, 1, self.NOW, jobs=("scrub",), seconds=90000),
                run(2, 1, self.NOW, seconds=99999, status="failure")]
        self.assertEqual(history.usual_seconds(runs, ["backup"]), 3600)
        self.assertIsNone(history.usual_seconds(runs, ["scrub"]))

    def test_file_keeps_the_newest_runs_and_other_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            h = history.History.in_dir(folder)
            self.assertEqual(h.runs, [])
            for i in range(history.KEEP_RUNS + 5):
                h.add({"finished": i})
            h.set("bmc_sel_last", 7)
            self.assertEqual(len(h.runs), history.KEEP_RUNS)
            self.assertEqual(h.runs[0]["finished"], 5)
            self.assertEqual(h.get("bmc_sel_last"), 7)
            (Path(folder) / history.HISTORY_NAME).write_text("not json")
            self.assertEqual(h.runs, [])                                      # a bad file starts over


SDR = """CPU Temp         | 45 degrees C      | ok
MB Temp          | 38 degrees C      | ok
FAN1             | 1200 RPM          | ok
FAN4             | no reading        | ns
PSU1 Status      | 0x00              | cr
"""

SEL = """   1 | 12/07/2026 | 01:00:12 | System ACPI Power State #0x80 | S0/G0: working | Asserted
   2 | 12/14/2026 | 01:00:10 | Memory #0x50 | Correctable ECC | Asserted
   a | 12/20/2026 | 01:00:09 | Temperature CPU Temp | Upper Critical going high | Asserted
"""


class BmcTest(unittest.TestCase):

    def test_sensors(self):
        report = bmc.sensors(SDR)
        self.assertEqual(report.lines, ["BMC: 4 sensors read, 1 out of range, hottest CPU Temp 45 °C"])
        self.assertEqual(report.warnings, ["BMC sensor PSU1 Status: 0x00 (cr)"])
        self.assertEqual(bmc.sensors("").lines, [])

    def test_first_run_only_notes_where_the_log_stands(self):
        report = bmc.events(SEL, None)
        self.assertEqual(report.warnings, [])
        self.assertEqual(report.sel_last, 10)

    def test_new_entries_except_routine_power_events(self):
        report = bmc.events(SEL, 0)
        self.assertEqual(report.warnings, [
            "BMC event: 12/14/2026 01:00:10 Memory #0x50 Correctable ECC Asserted",
            "BMC event: 12/20/2026 01:00:09 Temperature CPU Temp Upper Critical going high Asserted",
        ])
        self.assertEqual(len(bmc.events(SEL, 2).warnings), 1)
        self.assertEqual(bmc.events(SEL, 10).warnings, [])

    def test_cleared_log_counts_as_new(self):
        self.assertEqual(len(bmc.events(SEL, 40).warnings), 2)

    def test_many_entries_are_summed_up(self):
        sel = "\n".join(f"{i:x} | 12/20/2026 | 01:00 | Memory | Correctable ECC | Asserted" for i in range(1, 12))
        report = bmc.events(sel, 0)
        self.assertEqual(len(report.warnings), bmc.MAX_EVENTS_LISTED + 1)
        self.assertEqual(report.warnings[-1], "BMC event log: 6 more new entries")


if __name__ == "__main__":
    unittest.main()
