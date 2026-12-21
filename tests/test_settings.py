"""Tests for settings.py (environment variables)."""

import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401  (sets up the import path)

import settings

GOOD = {
    "BACKUP_HOST": "192.168.1.20",
    "IPMI_HOST": "192.168.1.21",
    "IPMI_USER": "backupctl",
    "IPMI_PASSWORD": "secret",
    "TRUENAS_URL": "wss://127.0.0.1/api/current",
    "TRUENAS_API_KEY": "1-abc",
    "REPLICATION_TASKS": "Primary to backup, Apps to backup",
}


class LoadTest(unittest.TestCase):

    def test_good_settings_and_defaults(self):
        s, problems = settings.load(GOOD)
        self.assertEqual(problems, [])
        self.assertEqual(s.schedule, "0 1 * * mon")
        self.assertEqual(s.replication_tasks, ["Primary to backup", "Apps to backup"])
        self.assertFalse(s.shutdown_on_failure)
        self.assertFalse(s.truenas_verify_tls)
        self.assertTrue(s.has_ipmi)
        self.assertEqual(s.display_name, "192.168.1.20")

    def test_everything_missing_lists_every_problem(self):
        _, problems = settings.load({})
        text = " ".join(problems)
        for name in ["BACKUP_HOST", "WOL_MAC", "BACKUP_TRUENAS_URL", "TRUENAS_URL", "TRUENAS_API_KEY", "REPLICATION_TASKS"]:
            self.assertIn(name, text)

    def test_bad_values(self):
        env = dict(GOOD, BACKUP_SCHEDULE="every monday", BOOT_TIMEOUT="soon",
                   SHUTDOWN_ON_FAILURE="maybe", WOL_MAC="nope", TRUENAS_URL="https://x")
        _, problems = settings.load(env)
        text = " ".join(problems)
        for name in ["BACKUP_SCHEDULE", "BOOT_TIMEOUT", "SHUTDOWN_ON_FAILURE", "WOL_MAC", "TRUENAS_URL"]:
            self.assertIn(name, text)

    def test_ipmi_needs_password(self):
        _, problems = settings.load(dict(GOOD, IPMI_PASSWORD=""))
        self.assertTrue(any("IPMI_PASSWORD" in p for p in problems))

    def test_ipmi_is_optional(self):
        env = {k: v for k, v in GOOD.items() if not k.startswith("IPMI")}
        env.update(WOL_MAC="aa:bb:cc:dd:ee:ff", BACKUP_TRUENAS_URL="wss://192.168.1.20/api/current",
                   BACKUP_TRUENAS_API_KEY="2-key")
        s, problems = settings.load(env)
        self.assertEqual(problems, [])
        self.assertFalse(s.has_ipmi)

    def test_matrix_is_optional_but_all_or_nothing(self):
        s, problems = settings.load(GOOD)
        self.assertFalse(s.has_matrix)
        matrix = {"MATRIX_HOMESERVER_URL": "https://matrix.lan/", "MATRIX_ACCESS_TOKEN": "syt_x",
                  "MATRIX_ROOM_ID": "!room:matrix.lan"}
        s, problems = settings.load(dict(GOOD, **matrix))
        self.assertEqual(problems, [])
        self.assertTrue(s.has_matrix)
        self.assertEqual(s.matrix_homeserver_url, "https://matrix.lan")
        _, problems = settings.load(dict(GOOD, **dict(matrix, MATRIX_ACCESS_TOKEN="")))
        self.assertTrue(any("MATRIX_ACCESS_TOKEN" in p for p in problems))

    def test_matrix_bad_values(self):
        env = dict(GOOD, MATRIX_HOMESERVER_URL="matrix.lan", MATRIX_ACCESS_TOKEN="syt_x",
                   MATRIX_ROOM_ID="#alerts:matrix.lan", MATRIX_VERIFY_TLS="maybe")
        text = " ".join(settings.load(env)[1])
        for name in ["MATRIX_HOMESERVER_URL", "MATRIX_ROOM_ID", "MATRIX_VERIFY_TLS"]:
            self.assertIn(name, text)

    def test_scrub_and_health_settings(self):
        s, problems = settings.load(GOOD)
        self.assertEqual((s.scrub_schedule, s.backup_pools, s.space_warn_percent), ("", [], 80))
        box = dict(GOOD, BACKUP_TRUENAS_URL="wss://192.168.1.20/api/current", BACKUP_TRUENAS_API_KEY="2-key")
        s, problems = settings.load(dict(box, SCRUB_SCHEDULE="0 1 1 * *", BACKUP_POOLS="tank, cold"))
        self.assertEqual(problems, [])
        self.assertEqual(s.backup_pools, ["tank", "cold"])

    def test_scrub_needs_the_box_api_and_a_good_schedule(self):
        _, problems = settings.load(dict(GOOD, SCRUB_SCHEDULE="monthly", SPACE_WARN_PERCENT="150"))
        text = " ".join(problems)
        self.assertIn("SCRUB_SCHEDULE: 'monthly'", text)
        self.assertIn("SCRUB_SCHEDULE needs the backup box's API", text)
        self.assertIn("SPACE_WARN_PERCENT", text)

    def test_booleans(self):
        s, problems = settings.load(dict(GOOD, SHUTDOWN_ON_FAILURE="Yes", RUN_ON_START="1", HA_VERIFY_TLS="false"))
        self.assertEqual(problems, [])
        self.assertTrue(s.shutdown_on_failure)
        self.assertTrue(s.run_on_start)
        self.assertFalse(s.ha_verify_tls)


class ResolveTest(unittest.TestCase):
    """_FILE secrets and forgiving quotes (Portainer, Dockge, `environment:`)."""

    def test_quotes_and_whitespace_are_removed_once(self):
        s, problems = settings.load(dict(GOOD, IPMI_PASSWORD=' "se cret" ', TRUENAS_API_KEY="'1-abc'",
                                         BACKUP_NAME="\"'quoted'\""))
        self.assertEqual(problems, [])
        self.assertEqual(s.ipmi_password, "se cret")
        self.assertEqual(s.truenas_api_key, "1-abc")
        self.assertEqual(s.backup_name, "'quoted'")      # only one pair goes

    def test_unmatched_quotes_stay(self):
        self.assertEqual(settings.clean("'abc"), "'abc")
        self.assertEqual(settings.clean("\"abc'"), "\"abc'")

    def test_file_variants(self):
        with tempfile.TemporaryDirectory() as folder:
            secret = Path(folder) / "key"
            secret.write_text("'2-from-file'\n")
            env = {k: v for k, v in GOOD.items() if k != "TRUENAS_API_KEY"}
            s, problems = settings.load(dict(env, TRUENAS_API_KEY_FILE=str(secret)))
            self.assertEqual(problems, [])
            self.assertEqual(s.truenas_api_key, "2-from-file")

            _, problems = settings.load(dict(GOOD, TRUENAS_API_KEY_FILE=str(secret)))
            self.assertIn("set TRUENAS_API_KEY or TRUENAS_API_KEY_FILE, not both", problems)

            _, problems = settings.load(dict(env, TRUENAS_API_KEY_FILE=str(Path(folder) / "missing")))
            self.assertTrue(any(p.startswith("TRUENAS_API_KEY_FILE: cannot read") for p in problems))

    def test_container_settings(self):
        s, problems = settings.load(GOOD)
        self.assertEqual((s.data_dir, s.log_level), ("/data", "info"))
        s, problems = settings.load(dict(GOOD, DATA_DIR="/tmp/x", LOG_LEVEL="DEBUG"))
        self.assertEqual((problems, s.data_dir, s.log_level), ([], "/tmp/x", "debug"))
        _, problems = settings.load(dict(GOOD, LOG_LEVEL="loud"))
        self.assertTrue(any("LOG_LEVEL" in p for p in problems))



class PowerMethodsTest(unittest.TestCase):

    def base(self, **extra):
        env = {k: v for k, v in GOOD.items() if not k.startswith("IPMI")}
        env.update(extra)
        return env

    def test_defaults_with_everything(self):
        s, problems = settings.load(dict(GOOD, WOL_MAC="aa:bb:cc:dd:ee:ff",
                                         BACKUP_TRUENAS_URL="wss://192.168.1.20/api/current",
                                         BACKUP_TRUENAS_API_KEY="2-key"))
        self.assertEqual(problems, [])
        self.assertEqual(s.power_on_methods, ["ipmi", "wol"])
        self.assertEqual(s.power_off_methods, ["api", "ipmi"])

    def test_wol_and_backup_api_without_ipmi(self):
        s, problems = settings.load(self.base(WOL_MAC="aa:bb:cc:dd:ee:ff",
                                              BACKUP_TRUENAS_URL="wss://192.168.1.20/api/current",
                                              BACKUP_TRUENAS_API_KEY="2-key"))
        self.assertEqual(problems, [])
        self.assertEqual(s.power_on_methods, ["wol"])
        self.assertEqual(s.power_off_methods, ["api"])

    def test_wol_alone_cannot_shut_down(self):
        _, problems = settings.load(self.base(WOL_MAC="aa:bb:cc:dd:ee:ff"))
        self.assertTrue(any("no way to shut the backup box down" in p for p in problems))

    def test_backup_api_alone_cannot_power_on(self):
        _, problems = settings.load(self.base(BACKUP_TRUENAS_URL="wss://192.168.1.20/api/current",
                                              BACKUP_TRUENAS_API_KEY="2-key"))
        self.assertTrue(any("no way to power the backup box on" in p for p in problems))

    def test_custom_order(self):
        s, problems = settings.load(dict(GOOD, WOL_MAC="aa:bb:cc:dd:ee:ff",
                                         POWER_ON_ORDER="wol, ipmi", POWER_OFF_ORDER="ipmi"))
        self.assertEqual(problems, [])
        self.assertEqual(s.power_on_methods, ["wol", "ipmi"])
        self.assertEqual(s.power_off_methods, ["ipmi"])

    def test_order_can_leave_a_method_out(self):
        _, problems = settings.load(dict(GOOD, POWER_ON_ORDER="wol"))
        self.assertTrue(any("no way to power the backup box on" in p for p in problems))

    def test_bad_order_and_half_configured(self):
        _, problems = settings.load(dict(GOOD, POWER_ON_ORDER="ipmi,magic", IPMI_PASSWORD="",
                                         BACKUP_TRUENAS_URL="wss://x/api/current"))
        text = " ".join(problems)
        self.assertIn("POWER_ON_ORDER: 'magic'", text)
        self.assertIn("IPMI needs all of", text)
        self.assertIn("BACKUP_TRUENAS_API_KEY", text)


class NewSettingsTest(unittest.TestCase):

    MATRIX = {"MATRIX_HOMESERVER_URL": "https://matrix.lan", "MATRIX_ACCESS_TOKEN": "t",
              "MATRIX_ROOM_ID": "!room:matrix.lan"}

    def test_defaults(self):
        s, problems = settings.load(GOOD)
        self.assertEqual(problems, [])
        self.assertTrue(s.verify_replication and s.ups_check and s.ipmi_sensors)
        self.assertEqual(s.full_warn_weeks, 12)
        self.assertFalse(s.has_commands)

    def test_command_users(self):
        s, problems = settings.load(dict(GOOD, **self.MATRIX, MATRIX_COMMAND_USERS="@soul:matrix.lan, @kid:matrix.lan"))
        self.assertEqual(problems, [])
        self.assertEqual(s.matrix_command_users, ["@soul:matrix.lan", "@kid:matrix.lan"])
        self.assertTrue(s.has_commands)

    def test_bad_command_users(self):
        _, problems = settings.load(dict(GOOD, MATRIX_COMMAND_USERS="soul"))
        text = " ".join(problems)
        self.assertIn("'soul' is not a Matrix user ID", text)
        self.assertIn("MATRIX_COMMAND_USERS needs the Matrix settings", text)


if __name__ == "__main__":
    unittest.main()
