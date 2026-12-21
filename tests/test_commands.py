"""Tests for commands.py and the scheduler's side of the Matrix commands,
the UPS retries and the !wake timer."""

import json
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta

import support  # noqa: F401  (sets up the import path)

import commands
import scheduler
import settings

ROOM = "!room:matrix.lan"
SOUL = "@soul:matrix.lan"

ENV = {
    "BACKUP_HOST": "192.168.1.20",
    "WOL_MAC": "aa:bb:cc:dd:ee:ff",
    "BACKUP_TRUENAS_URL": "wss://192.168.1.20/api/current",
    "BACKUP_TRUENAS_API_KEY": "2-key",
    "TRUENAS_URL": "wss://127.0.0.1/api/current",
    "TRUENAS_API_KEY": "1-abc",
    "REPLICATION_TASKS": "Primary to backup",
    "MATRIX_HOMESERVER_URL": "https://matrix.lan",
    "MATRIX_ACCESS_TOKEN": "syt_token",
    "MATRIX_ROOM_ID": ROOM,
    "MATRIX_COMMAND_USERS": SOUL,
}


def message(body, sender=SOUL, msgtype="m.text"):
    return {"type": "m.room.message", "sender": sender, "content": {"msgtype": msgtype, "body": body}}


def sync_answer(events, batch):
    return {"next_batch": batch, "rooms": {"join": {ROOM: {"timeline": {"events": events}}}}}


class ParseTest(unittest.TestCase):

    def test_parse(self):
        self.assertEqual(commands.parse("!wake 3"), ("wake", "3"))
        self.assertEqual(commands.parse("  !STATUS "), ("status", ""))
        self.assertEqual(commands.parse("!sleep"), ("shutdown", ""))
        self.assertIsNone(commands.parse("!reboot"))
        self.assertIsNone(commands.parse("backup please"))

    def test_only_allowed_users_and_text_messages(self):
        answer = sync_answer([message("!backup"), message("!backup", sender="@stranger:evil.org"),
                              message("!backup", msgtype="m.notice"), message("hello")], "s2")
        self.assertEqual(commands.commands_in(answer, ROOM, [SOUL]), [(SOUL, "backup", "")])


class Answer:
    def __init__(self, body):
        self.body = json.dumps(body).encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self.body


class ListenerTest(unittest.TestCase):

    def setUp(self):
        self.s, problems = settings.load(ENV)
        self.assertEqual(problems, [])
        self.stop = threading.Event()
        self.handled, self.said, self.urls = [], [], []

    def listener(self, answers):
        answers = list(answers)

        def opener(request, timeout, context):
            self.urls.append(request.full_url)
            if not answers:
                self.stop.set()
                return Answer({"next_batch": "end"})
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Answer(answer)

        class Say:
            def say(_self, text):
                self.said.append(text)

        def handle(name, argument):
            self.handled.append((name, argument))
            return f"did {name}"

        listener = commands.Listener(self.s, handle, self.stop, opener=opener, notifier=Say())
        listener.stop.wait = lambda seconds: None
        return listener

    def test_messages_before_the_start_are_skipped(self):
        self.listener([sync_answer([message("!backup")], "s1"),
                       sync_answer([message("!wake 3")], "s2")]).run()
        self.assertEqual(self.handled, [("wake", "3")])
        self.assertEqual(self.said, ["did wake"])
        self.assertIn("timeout=0", self.urls[0])
        self.assertIn("since=s1", self.urls[1])

    def test_errors_are_retried_and_a_refused_token_stops(self):
        error = urllib.error.URLError("down")
        self.listener([error, sync_answer([], "s1"), sync_answer([message("!status")], "s2")]).run()
        self.assertEqual(self.handled, [("status", "")])
        refused = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
        self.handled = []
        self.listener([refused, sync_answer([message("!status")], "s1")]).run()
        self.assertEqual(self.handled, [])


class SchedulerCommandTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        s, problems = settings.load(dict(ENV, DATA_DIR=self.dir.name))
        self.assertEqual(problems, [])
        self.sched = scheduler.Scheduler(s, problems)
        self.started, self.powered = [], []
        self.sched.start_cycle = lambda jobs, reason, resume=None, retry=False: \
            self.started.append((set(jobs), reason, retry))
        self.sched.start_power_job = self.powered.append
        self.sent = []
        self.real_send = scheduler.backup.Notifier.send
        scheduler.backup.Notifier.send = lambda _self, *a, **k: self.sent.append(a)

    def tearDown(self):
        scheduler.backup.Notifier.send = self.real_send
        self.dir.cleanup()

    def test_backup_and_scrub_are_queued(self):
        self.assertEqual(self.sched.command("backup", ""), "Backup starting.")
        self.sched.command("scrub", "")
        self.sched.start_next(datetime.now())
        self.assertEqual(self.started, [({"backup", "scrub"}, "scheduled", False)])

    def test_wake_powers_on_and_its_end_shuts_down(self):
        answer = self.sched.command("wake", "3h")
        self.assertTrue(answer.startswith("Powering 192.168.1.20 on until "))
        self.assertTrue(self.sched.wake_file.exists())
        self.sched.start_next(datetime.now())
        self.assertEqual(self.powered, ["wake"])
        self.sched.start_next(datetime.now() + timedelta(hours=2))
        self.assertEqual(self.powered, ["wake"])
        self.sched.start_next(datetime.now() + timedelta(hours=3, minutes=1))
        self.assertEqual(self.powered, ["wake", "shutdown"])
        self.assertFalse(self.sched.wake_file.exists())

    def test_wake_survives_a_restart(self):
        self.sched.command("wake", "1")
        again = scheduler.Scheduler(self.sched.s, [])
        again.load_wake()
        self.assertAlmostEqual(again.wake_until.timestamp(), self.sched.wake_until.timestamp(), places=0)

    def test_bad_wake_and_shutdown(self):
        self.assertIn("Usage", self.sched.command("wake", "soon"))
        self.assertIn("1 to 72 hours", self.sched.command("wake", "100"))
        self.sched.command("wake", "2")
        self.assertTrue(self.sched.command("shutdown", "").startswith("Shutting"))
        self.assertIsNone(self.sched.wake_until)
        self.assertEqual(self.sched.power_job, "shutdown")

    def test_status(self):
        class Off:
            def __init__(self, s):
                pass
            def is_on(self):
                return False
        real, scheduler.Power = scheduler.Power, Off
        try:
            self.sched.next["backup"] = datetime(2026, 12, 21, 1, 0)
            self.sched.pending.add("scrub")
            text = self.sched.status_text()
        finally:
            scheduler.Power = real
        self.assertIn("Next backup: Mon Dec 21, 01:00. Next scrub: not scheduled.", text)
        self.assertIn("Queued: scrub.", text)
        self.assertIn("No run since the container started.", text)
        self.assertTrue(text.endswith("192.168.1.20 is off."))

    def test_help(self):
        self.assertEqual(self.sched.command("help", ""), commands.HELP)

    def test_postponed_run_is_retried_quietly_then_given_up(self):
        start = datetime(2026, 12, 20, 1, 0)
        self.sched.postponed({"backup"}, True, start)
        self.sched.start_next(start + timedelta(minutes=10))
        self.assertEqual(self.started, [])
        self.sched.start_next(start + timedelta(minutes=31))
        self.assertEqual(self.started, [({"backup"}, "postponed", True)])
        # Still on battery 12 hours later: given up, with an alert.
        self.sched.postponed({"backup"}, True, start + timedelta(hours=12))
        self.assertIsNone(self.sched.retry)
        self.assertEqual(self.sent[0][1], "TrueNAS backup skipped")

    def test_a_run_that_goes_ahead_ends_the_retries(self):
        start = datetime(2026, 12, 20, 1, 0)
        self.sched.postponed({"backup"}, True, start)
        self.sched.postponed({"backup"}, False, start + timedelta(minutes=31))
        self.assertIsNone(self.sched.retry)


if __name__ == "__main__":
    unittest.main()
