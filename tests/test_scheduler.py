"""Tests for scheduler.py: backup and scrub on their own schedules."""

import unittest
from datetime import datetime

import support  # noqa: F401  (sets up the import path)

import scheduler
import settings

ENV = {
    "BACKUP_HOST": "192.168.1.20",
    "WOL_MAC": "aa:bb:cc:dd:ee:ff",
    "BACKUP_TRUENAS_URL": "wss://192.168.1.20/api/current",
    "BACKUP_TRUENAS_API_KEY": "2-key",
    "TRUENAS_URL": "wss://127.0.0.1/api/current",
    "TRUENAS_API_KEY": "1-abc",
    "REPLICATION_TASKS": "Primary to backup",
    "BACKUP_SCHEDULE": "0 1 * * mon",       # weekly
    "SCRUB_SCHEDULE": "0 1 1 * *",          # monthly, on the 1st
}


def make(**env):
    s, problems = settings.load(dict(ENV, **env))
    assert problems == [], problems
    sched = scheduler.Scheduler(s, problems)
    start = datetime(2026, 11, 28, 12, 0)
    for job, schedule in sched.schedules.items():
        sched.next[job] = schedule.next_after(start)
    return sched


class QueueTest(unittest.TestCase):

    def test_each_job_has_its_own_next_time(self):
        sched = make()
        self.assertEqual(sched.next["backup"], datetime(2026, 11, 30, 1, 0))   # Monday
        self.assertEqual(sched.next["scrub"], datetime(2026, 12, 1, 1, 0))     # the 1st

    def test_only_what_is_due_is_queued(self):
        sched = make()
        sched.queue_due(datetime(2026, 11, 30, 1, 0))
        self.assertEqual(sched.pending, {"backup"})
        self.assertEqual(sched.next["backup"], datetime(2026, 12, 7, 1, 0))
        sched.queue_due(datetime(2026, 12, 1, 1, 0))
        self.assertEqual(sched.pending, {"backup", "scrub"})                  # waits for a free moment

    def test_both_due_together_share_a_cycle(self):
        sched = make(SCRUB_SCHEDULE="0 1 * * mon")
        sched.queue_due(datetime(2026, 11, 30, 1, 0))
        self.assertEqual(sched.pending, {"backup", "scrub"})

    def test_no_scrub_schedule(self):
        self.assertNotIn("scrub", make(SCRUB_SCHEDULE="").schedules)


if __name__ == "__main__":
    unittest.main()
