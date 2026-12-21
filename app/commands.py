"""
Commands from the Matrix room: the people in MATRIX_COMMAND_USERS can type

    !status            next runs, what is running, the last result, the box's power
    !backup            run a backup now (after the current run, if one is going)
    !scrub             scrub the backup box's pools now
    !wake [hours]      power the backup box on and keep it on (default 2 hours)
    !shutdown          shut the backup box down now (also ends a !wake)
    !help              this list

The container still serves nothing: it asks the homeserver for new messages
itself, with a long-poll /sync limited to the one room (Client-Server API).
Messages sent before the container started are skipped, so an old !backup is
never replayed after a restart. Messages from anyone not in
MATRIX_COMMAND_USERS, the bot's own posts and anything not starting with "!"
are ignored. The answers are quiet m.notice messages (notify.Notifier.say).

The scheduler (scheduler.py) does the work: Listener only reads the room
and hands each command to it.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from notify import Notifier, tls_context
from settings import Settings


log = logging.getLogger("commands")

# How long the homeserver may hold a /sync open, and how long we wait for it.
SYNC_TIMEOUT_MS = 30_000
REQUEST_TIMEOUT = 60

# After an error, wait this long before asking again (doubling, up to MAX).
RETRY_WAIT = 30
MAX_RETRY_WAIT = 600

COMMANDS = ("status", "backup", "scrub", "wake", "shutdown", "help")

HELP = (
    "Commands: !status · !backup · !scrub · !wake [hours] (power the backup box on, "
    "default 2 hours) · !shutdown · !help"
)


def parse(body: str) -> tuple[str, str] | None:
    """'!wake 3' -> ('wake', '3'); None when it isn't one of our commands."""

    words = body.strip().split(maxsplit=1)
    if not words or not words[0].startswith("!"):
        return None
    name = words[0][1:].lower()
    if name == "sleep":
        name = "shutdown"
    return (name, words[1].strip() if len(words) > 1 else "") if name in COMMANDS else None


def commands_in(sync: dict, room: str, users: list[str]) -> list[tuple[str, str, str]]:
    """The (sender, command, argument) of each command in a /sync answer."""

    events = ((sync.get("rooms") or {}).get("join") or {}).get(room, {}).get("timeline", {}).get("events") or []
    found = []

    for event in events:
        content = event.get("content") or {}
        if (event.get("type") != "m.room.message" or event.get("sender") not in users
                or content.get("msgtype") != "m.text"):
            continue
        command = parse(str(content.get("body") or ""))
        if command:
            found.append((event["sender"], *command))

    return found


class Listener:
    """Reads the room and passes each command to handle(command, argument),
    which returns the answer to post. Runs in its own thread until stop is set."""

    def __init__(self, s: Settings, handle: Callable[[str, str], str], stop: threading.Event,
                 opener=urllib.request.urlopen, notifier: Notifier | None = None):
        self.s = s
        self.handle = handle
        self.stop = stop
        self._open = opener
        self.notifier = notifier or Notifier(s)
        self.thread = threading.Thread(target=self.run, name="matrix-commands", daemon=True)

    def start(self) -> None:
        log.info("Listening for commands in the Matrix room from %s.", ", ".join(self.s.matrix_command_users))
        self.thread.start()

    def sync(self, since: str | None) -> dict:
        """One /sync of our room's messages; the first one (no since) returns
        at once and only marks where the room stands."""

        room_filter = {
            "presence": {"types": []},
            "account_data": {"types": []},
            "room": {
                "rooms": [self.s.matrix_room_id],
                "timeline": {"types": ["m.room.message"], "limit": 50},
                "state": {"types": []},
                "ephemeral": {"types": []},
                "account_data": {"types": []},
            },
        }
        query = {"filter": json.dumps(room_filter, separators=(",", ":")),
                 "timeout": str(SYNC_TIMEOUT_MS if since else 0)}
        if since:
            query["since"] = since

        request = urllib.request.Request(
            f"{self.s.matrix_homeserver_url}/_matrix/client/v3/sync?{urllib.parse.urlencode(query)}",
            headers={"Authorization": f"Bearer {self.s.matrix_access_token}"},
        )
        with self._open(request, timeout=REQUEST_TIMEOUT, context=tls_context(self.s.matrix_verify_tls)) as response:
            return json.loads(response.read())

    def run(self) -> None:

        since: str | None = None
        wait = RETRY_WAIT

        while not self.stop.is_set():

            try:
                answer = self.sync(since)
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    log.error("The homeserver refused the access token (HTTP %d); Matrix commands are off "
                              "until the container restarts with a working MATRIX_ACCESS_TOKEN.", exc.code)
                    return
                log.warning("Reading the Matrix room failed: HTTP %d %s. Trying again in %ds.",
                            exc.code, exc.reason, wait)
                self.stop.wait(wait)
                wait = min(wait * 2, MAX_RETRY_WAIT)
                continue
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log.warning("Reading the Matrix room failed: %s. Trying again in %ds.", exc, wait)
                self.stop.wait(wait)
                wait = min(wait * 2, MAX_RETRY_WAIT)
                continue

            wait = RETRY_WAIT

            if since is not None:
                for sender, command, argument in commands_in(answer, self.s.matrix_room_id,
                                                             self.s.matrix_command_users):
                    log.info("Matrix command from %s: !%s %s", sender, command, argument)
                    try:
                        reply = self.handle(command, argument)
                    except Exception as exc:  # noqa: BLE001  (a bad command must not end the listener)
                        log.exception("The !%s command failed.", command)
                        reply = f"!{command} failed: {exc}"
                    self.notifier.say(reply)

            since = answer.get("next_batch") or since
