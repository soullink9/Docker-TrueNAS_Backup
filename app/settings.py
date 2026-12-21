"""
Settings for the TrueNAS backup cycle, read from environment variables.

Every variable is described in docs/Configuration.md. load() never raises for
a bad value: it returns the settings plus a list of problems, so the scheduler
can log them all at once and wait instead of crash-looping.

Two things apply to every variable (see resolve()):

  * NAME_FILE=/run/secrets/x reads NAME from that file, for Docker secrets.
  * Values are trimmed and lose one pair of matching outer quotes, because
    Portainer, Dockge and compose's `environment:` list pass quotes on
    literally (IPMI_PASSWORD="abc" would otherwise arrive as "abc" with quotes).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

import cronspec


DEFAULT_SCHEDULE = "0 1 * * mon"

# The one writable folder: the journal of the run in progress, the run
# history and the Matrix commands' wake timer live here.
DEFAULT_DATA_DIR = "/data"

LOG_LEVELS = ("debug", "info", "warning", "error")

# Power methods, tried in this order unless POWER_ON_ORDER / POWER_OFF_ORDER
# say otherwise. Methods that aren't configured are skipped.
POWER_ON_METHODS = ("ipmi", "wol")
POWER_OFF_METHODS = ("api", "ipmi")

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")

TRUE_WORDS = {"1", "true", "yes", "on"}
FALSE_WORDS = {"0", "false", "no", "off", ""}


@dataclass
class Settings:

    # When the cycle runs (cron syntax, container time zone)
    schedule: str = DEFAULT_SCHEDULE
    run_on_start: bool = False

    # Scrubs of the backup box's pools, on their own schedule ("" = never)
    scrub_schedule: str = ""
    scrub_timeout: int = 172800

    # Health report on the backup box: which pools ([] = all of them), and
    # the used-space percentage that raises a warning (0 = never)
    backup_pools: list[str] = field(default_factory=list)
    space_warn_percent: int = 80
    # Warn when a pool's growth says it will be full within this many weeks
    # (0 = never); the forecast comes from the run history in DATA_DIR
    full_warn_weeks: int = 12

    # The backup box
    backup_host: str = ""
    backup_name: str = ""
    check_port: int = 22

    # Power control
    ipmi_host: str = ""
    ipmi_user: str = ""
    ipmi_password: str = ""
    wol_mac: str = ""
    wol_broadcast: str = "255.255.255.255"
    power_on_order: list[str] = field(default_factory=lambda: list(POWER_ON_METHODS))
    power_off_order: list[str] = field(default_factory=lambda: list(POWER_OFF_METHODS))
    # Read the BMC's sensors and new event-log entries during each run (IPMI only)
    ipmi_sensors: bool = True

    # The backup box's own TrueNAS API (shuts it down cleanly)
    backup_truenas_url: str = ""
    backup_truenas_api_key: str = ""
    backup_truenas_verify_tls: bool = False

    # The primary's TrueNAS API (runs the replication)
    truenas_url: str = ""
    truenas_api_key: str = ""
    truenas_verify_tls: bool = False

    # Replication
    replication_tasks: list[str] = field(default_factory=list)
    replication_retries: int = 1
    retry_wait: int = 300
    replication_timeout: int = 43200
    # Check that each source dataset's newest snapshot reached the target
    verify_replication: bool = True
    # Postpone a run while the primary's UPS is on battery
    ups_check: bool = True

    # Timing
    boot_timeout: int = 900
    settle_seconds: int = 120
    shutdown_timeout: int = 900

    # Behaviour
    shutdown_on_failure: bool = False
    shutdown_if_already_on: bool = False

    # Home Assistant
    ha_webhook_url: str = ""
    ha_verify_tls: bool = True

    # Matrix (optional): a bot account posts the result to one room
    matrix_homeserver_url: str = ""
    matrix_access_token: str = ""
    matrix_room_id: str = ""
    matrix_verify_tls: bool = True
    # Matrix users allowed to send commands (!backup, !status, ...); [] = off
    matrix_command_users: list[str] = field(default_factory=list)

    # The container itself
    data_dir: str = DEFAULT_DATA_DIR
    log_level: str = "info"

    @property
    def has_ipmi(self) -> bool:
        return bool(self.ipmi_host and self.ipmi_user)

    @property
    def has_wol(self) -> bool:
        return bool(self.wol_mac)

    @property
    def has_backup_api(self) -> bool:
        return bool(self.backup_truenas_url and self.backup_truenas_api_key)

    def configured(self, method: str) -> bool:
        return {
            "ipmi": self.has_ipmi,
            "wol": self.has_wol,
            "api": self.has_backup_api,
        }.get(method, False)

    @property
    def power_on_methods(self) -> list[str]:
        """The configured power-on methods, in the order they are tried."""
        return [m for m in self.power_on_order if self.configured(m)]

    @property
    def power_off_methods(self) -> list[str]:
        """The configured shutdown methods, in the order they are tried."""
        return [m for m in self.power_off_order if self.configured(m)]

    @property
    def has_matrix(self) -> bool:
        return bool(self.matrix_homeserver_url and self.matrix_access_token and self.matrix_room_id)

    @property
    def has_commands(self) -> bool:
        return self.has_matrix and bool(self.matrix_command_users)

    @property
    def display_name(self) -> str:
        return self.backup_name or self.backup_host


def clean(value: str) -> str:
    """A value without surrounding whitespace and one pair of matching outer quotes."""

    value = value.strip()

    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]

    return value


def resolve(env: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """The environment with every NAME_FILE read into NAME and every value
    cleaned, plus problems (an unreadable file, or both NAME and NAME_FILE)."""

    resolved: dict[str, str] = {}
    problems: list[str] = []

    for name, value in env.items():
        if not name.endswith("_FILE"):
            resolved.setdefault(name, clean(value))

    for name, path in env.items():

        if not name.endswith("_FILE") or not path.strip():
            continue

        target = name[: -len("_FILE")]

        if env.get(target, "").strip():
            problems.append(f"set {target} or {name}, not both")
            continue

        try:
            with open(clean(path), encoding="utf-8") as fh:
                resolved[target] = clean(fh.read())
        except OSError as exc:
            # The path is not secret; the file's content never reaches the log.
            problems.append(f"{name}: cannot read {clean(path)} ({exc.strerror})")

    return resolved, problems


def _bool(env: Mapping[str, str], name: str, default: bool, problems: list[str]) -> bool:

    raw = env.get(name)

    if raw is None:
        return default

    word = raw.strip().lower()

    if word in TRUE_WORDS:
        return True

    if word in FALSE_WORDS:
        return False

    problems.append(f"{name} must be true or false, not '{raw}'")
    return default


def _int(env: Mapping[str, str], name: str, default: int, problems: list[str], minimum: int = 0) -> int:

    raw = env.get(name)

    if raw is None or raw.strip() == "":
        return default

    try:
        value = int(raw.strip())
    except ValueError:
        problems.append(f"{name} must be a whole number, not '{raw}'")
        return default

    if value < minimum:
        problems.append(f"{name} must be at least {minimum}, not {value}")
        return default

    return value


def _str(env: Mapping[str, str], name: str, default: str = "") -> str:
    return env.get(name) or default


def parse_list(raw: str) -> list[str]:
    """A comma-separated list (REPLICATION_TASKS, BACKUP_POOLS,
    MATRIX_COMMAND_USERS), in order, no repeats."""

    names: list[str] = []

    for part in raw.split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)

    return names


def parse_order(env: Mapping[str, str], name: str, allowed: tuple[str, ...], problems: list[str]) -> list[str]:
    """POWER_ON_ORDER / POWER_OFF_ORDER: method names, comma-separated."""

    raw = env.get(name)

    if raw is None or raw.strip() == "":
        return list(allowed)

    order: list[str] = []

    for part in raw.split(","):
        method = part.strip().lower()
        if not method:
            continue
        if method not in allowed:
            problems.append(f"{name}: '{method}' is not one of {', '.join(allowed)}")
            continue
        if method not in order:
            order.append(method)

    return order or list(allowed)


def load(env: Mapping[str, str] | None = None) -> tuple[Settings, list[str]]:
    """Settings from the environment, and a list of problems ([] = usable)."""

    env, problems = resolve(os.environ if env is None else env)

    s = Settings(
        schedule=_str(env, "BACKUP_SCHEDULE", DEFAULT_SCHEDULE),
        run_on_start=_bool(env, "RUN_ON_START", False, problems),
        scrub_schedule=_str(env, "SCRUB_SCHEDULE"),
        scrub_timeout=_int(env, "SCRUB_TIMEOUT", 172800, problems, minimum=600),
        backup_pools=parse_list(env.get("BACKUP_POOLS", "")),
        space_warn_percent=_int(env, "SPACE_WARN_PERCENT", 80, problems),
        full_warn_weeks=_int(env, "FULL_WARN_WEEKS", 12, problems),
        backup_host=_str(env, "BACKUP_HOST"),
        backup_name=_str(env, "BACKUP_NAME"),
        check_port=_int(env, "CHECK_PORT", 22, problems, minimum=1),
        ipmi_host=_str(env, "IPMI_HOST"),
        ipmi_user=_str(env, "IPMI_USER"),
        ipmi_password=_str(env, "IPMI_PASSWORD"),
        wol_mac=_str(env, "WOL_MAC"),
        wol_broadcast=_str(env, "WOL_BROADCAST", "255.255.255.255"),
        power_on_order=parse_order(env, "POWER_ON_ORDER", POWER_ON_METHODS, problems),
        power_off_order=parse_order(env, "POWER_OFF_ORDER", POWER_OFF_METHODS, problems),
        ipmi_sensors=_bool(env, "IPMI_SENSORS", True, problems),
        backup_truenas_url=_str(env, "BACKUP_TRUENAS_URL"),
        backup_truenas_api_key=_str(env, "BACKUP_TRUENAS_API_KEY"),
        backup_truenas_verify_tls=_bool(env, "BACKUP_TRUENAS_VERIFY_TLS", False, problems),
        truenas_url=_str(env, "TRUENAS_URL"),
        truenas_api_key=_str(env, "TRUENAS_API_KEY"),
        truenas_verify_tls=_bool(env, "TRUENAS_VERIFY_TLS", False, problems),
        replication_tasks=parse_list(env.get("REPLICATION_TASKS", "")),
        replication_retries=_int(env, "REPLICATION_RETRIES", 1, problems),
        retry_wait=_int(env, "RETRY_WAIT", 300, problems),
        replication_timeout=_int(env, "REPLICATION_TIMEOUT", 43200, problems, minimum=60),
        verify_replication=_bool(env, "VERIFY_REPLICATION", True, problems),
        ups_check=_bool(env, "UPS_CHECK", True, problems),
        boot_timeout=_int(env, "BOOT_TIMEOUT", 900, problems, minimum=10),
        settle_seconds=_int(env, "SETTLE_SECONDS", 120, problems),
        shutdown_timeout=_int(env, "SHUTDOWN_TIMEOUT", 900, problems, minimum=10),
        shutdown_on_failure=_bool(env, "SHUTDOWN_ON_FAILURE", False, problems),
        shutdown_if_already_on=_bool(env, "SHUTDOWN_IF_ALREADY_ON", False, problems),
        ha_webhook_url=_str(env, "HA_WEBHOOK_URL"),
        ha_verify_tls=_bool(env, "HA_VERIFY_TLS", True, problems),
        matrix_homeserver_url=_str(env, "MATRIX_HOMESERVER_URL").rstrip("/"),
        matrix_access_token=_str(env, "MATRIX_ACCESS_TOKEN"),
        matrix_room_id=_str(env, "MATRIX_ROOM_ID"),
        matrix_verify_tls=_bool(env, "MATRIX_VERIFY_TLS", True, problems),
        matrix_command_users=parse_list(env.get("MATRIX_COMMAND_USERS", "")),
        data_dir=_str(env, "DATA_DIR", DEFAULT_DATA_DIR),
        log_level=_str(env, "LOG_LEVEL", "info").lower(),
    )

    if s.log_level not in LOG_LEVELS:
        problems.append(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, not '{s.log_level}'")
        s.log_level = "info"

    try:
        cronspec.parse(s.schedule)
    except ValueError as exc:
        problems.append(f"BACKUP_SCHEDULE: {exc}")

    if s.scrub_schedule:
        try:
            cronspec.parse(s.scrub_schedule)
        except ValueError as exc:
            problems.append(f"SCRUB_SCHEDULE: {exc}")
        if not s.has_backup_api:
            problems.append("SCRUB_SCHEDULE needs the backup box's API (BACKUP_TRUENAS_URL and BACKUP_TRUENAS_API_KEY)")

    if s.space_warn_percent > 100:
        problems.append(f"SPACE_WARN_PERCENT must be 0-100, not {s.space_warn_percent}")

    if not s.backup_host:
        problems.append("BACKUP_HOST is not set (the backup box's TrueNAS IP)")

    # IPMI is optional, but once any of it is set, all of it must be.
    if (s.ipmi_host or s.ipmi_user or s.ipmi_password) and not (s.ipmi_host and s.ipmi_user and s.ipmi_password):
        problems.append("IPMI needs all of IPMI_HOST, IPMI_USER and IPMI_PASSWORD (or none of them)")

    # The backup box's API is optional too, but needs both parts.
    if bool(s.backup_truenas_url) != bool(s.backup_truenas_api_key):
        problems.append("the backup box's API needs both BACKUP_TRUENAS_URL and BACKUP_TRUENAS_API_KEY (or neither)")
    elif s.backup_truenas_url and not s.backup_truenas_url.startswith(("wss://", "ws://")):
        problems.append("BACKUP_TRUENAS_URL must start with wss:// (ws:// only for testing)")

    # Matrix is optional, but once any of it is set, all of it must be.
    matrix = (s.matrix_homeserver_url, s.matrix_access_token, s.matrix_room_id)
    if any(matrix) and not all(matrix):
        problems.append("Matrix needs all of MATRIX_HOMESERVER_URL, MATRIX_ACCESS_TOKEN and MATRIX_ROOM_ID (or none of them)")
    if s.matrix_homeserver_url and not s.matrix_homeserver_url.startswith(("https://", "http://")):
        problems.append("MATRIX_HOMESERVER_URL must start with https:// (http:// only on a trusted LAN)")
    if s.matrix_room_id and not s.matrix_room_id.startswith("!"):
        problems.append(f"MATRIX_ROOM_ID must be a room ID starting with '!', not '{s.matrix_room_id}' (an #alias won't do)")

    for user in s.matrix_command_users:
        if not re.match(r"^@[^:\s]+:\S+$", user):
            problems.append(f"MATRIX_COMMAND_USERS: '{user}' is not a Matrix user ID like @soul:example.org")
    if s.matrix_command_users and not s.has_matrix:
        problems.append("MATRIX_COMMAND_USERS needs the Matrix settings (MATRIX_HOMESERVER_URL, MATRIX_ACCESS_TOKEN, MATRIX_ROOM_ID)")

    if not s.power_on_methods:
        problems.append(
            "no way to power the backup box on: set WOL_MAC (Wake-on-LAN) and/or "
            "IPMI_HOST, IPMI_USER and IPMI_PASSWORD, and keep them in POWER_ON_ORDER"
        )

    if not s.power_off_methods:
        problems.append(
            "no way to shut the backup box down: set BACKUP_TRUENAS_URL and BACKUP_TRUENAS_API_KEY "
            "(its own TrueNAS API) and/or IPMI, and keep them in POWER_OFF_ORDER"
        )

    if s.wol_mac and not MAC_RE.match(s.wol_mac):
        problems.append(f"WOL_MAC '{s.wol_mac}' is not a MAC address")

    if not s.truenas_url:
        problems.append("TRUENAS_URL is not set (e.g. wss://127.0.0.1/api/current)")
    elif not s.truenas_url.startswith(("wss://", "ws://")):
        problems.append("TRUENAS_URL must start with wss:// (ws:// only for testing)")

    if not s.truenas_api_key:
        problems.append("TRUENAS_API_KEY is not set (an API key from the primary TrueNAS)")

    if not s.replication_tasks:
        problems.append("REPLICATION_TASKS is not set (replication task names, comma-separated)")

    return s, problems
