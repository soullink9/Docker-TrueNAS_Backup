"""Tests for scheduler.py: backup and scrub on their own schedules."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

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


class ResumeTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.journal = scheduler.backup.Journal(Path(self.dir.name) / "run.json")
        self.sched = make()
        self.started = []
        self.sched.start_cycle = lambda jobs, reason, resume=None: self.started.append((jobs, reason, resume))
        self.sent = []
        self.real_send = scheduler.backup.Notifier.send
        scheduler.backup.Notifier.send = lambda _self, *a, **k: self.sent.append(a)

    def tearDown(self):
        scheduler.backup.Notifier.send = self.real_send
        self.dir.cleanup()

    def test_nothing_to_resume(self):
        self.sched.resume_interrupted(self.journal)
        self.assertEqual(self.started, [])

    def test_cut_off_run_is_resumed(self):
        self.journal.write(jobs=["backup", "scrub"], started=1.0, was_on=False, resumes=0)
        self.sched.resume_interrupted(self.journal)
        self.assertEqual(self.started[0][0], {"backup", "scrub"})
        self.assertEqual(self.started[0][1], "interrupted")

    def test_gives_up_after_too_many_resumes(self):
        self.journal.write(jobs=["scrub"], started=1.0, resumes=scheduler.backup.MAX_RESUMES)
        self.sched.resume_interrupted(self.journal)
        self.assertEqual(self.started, [])
        self.assertIsNone(self.journal.read())
        self.assertEqual(self.sent[0][0], "failure")


if __name__ == "__main__":
    unittest.main()
