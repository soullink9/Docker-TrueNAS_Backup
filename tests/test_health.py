"""Tests for health.py: the backup box's pools and SMART status in the report."""

import unittest

import support  # noqa: F401  (sets up the import path)

from health import disk_errors, report, size

TIB = 2**40


def pool(name="tank", used=50, healthy=True, errors=0):
    disk = {"type": "DISK", "stats": {"read_errors": 0, "write_errors": errors, "checksum_errors": errors}}
    return {
        "name": name, "status": "ONLINE" if healthy else "DEGRADED", "healthy": healthy,
        "status_detail": None if healthy else "One or more devices are faulted.",
        "size": 100 * TIB, "allocated": used * TIB, "free": (100 - used) * TIB,
        "topology": {"data": [{"type": "RAIDZ1", "children": [disk, dict(disk)]}], "log": []},
    }


class HealthTest(unittest.TestCase):

    def test_size(self):
        self.assertEqual(size(512), "512 B")
        self.assertEqual(size(3 * 2**30), "3.0 GiB")
        self.assertEqual(size(2048 * TIB), "2048.0 TiB")

    def test_disk_errors_add_up_over_every_disk(self):
        self.assertEqual(disk_errors(pool(errors=2)["topology"]), 8)
        self.assertEqual(disk_errors(None), 0)

    def test_all_good(self):
        h = report([pool()], [], [], 80)
        self.assertEqual(h.warnings, [])
        self.assertEqual(h.lines, ["tank: ONLINE, 50% used, 50.0 TiB free", "SMART: no problems reported"])

    def test_problems_become_warnings(self):
        alerts = [
            {"klass": "SMARTUncorrectedErrors", "formatted": "<b>4</b> uncorrectable errors on sda", "dismissed": False},
            {"klass": "SMARTFailedSelfTest", "formatted": "dismissed one", "dismissed": True},
            {"klass": "ZpoolCapacityWarning", "formatted": "not a SMART alert", "dismissed": False},
        ]
        h = report([pool(used=85, healthy=False, errors=1)], alerts, ["tank", "gone"], 80)
        text = " | ".join(h.warnings)
        self.assertIn("Pool gone was not found", text)
        self.assertIn("Pool tank is 85% full (warning at 80%)", text)
        self.assertIn("Pool tank is DEGRADED: One or more devices are faulted.", text)
        self.assertIn("4 read/write/checksum errors", text)
        self.assertIn("SMART: 4 uncorrectable errors on sda", text)
        self.assertNotIn("dismissed one", text)
        self.assertNotIn("not a SMART alert", text)

    def test_space_warning_off_and_pool_filter(self):
        h = report([pool("tank", used=99), pool("cold")], [], ["cold"], 0)
        self.assertEqual(h.warnings, [])
        self.assertTrue(h.lines[0].startswith("cold:"))


if __name__ == "__main__":
    unittest.main()
