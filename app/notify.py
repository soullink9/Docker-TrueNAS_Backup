"""
Sends the result of a run to Home Assistant and/or a Matrix room. Each
channel is optional and is used when its settings are set.

Home Assistant gets a JSON body on its webhook: {"status", "title",
"message", "backed_up", "source", "target", "details"}. status is success,
failure, warning or test. backed_up is true when every replication finished,
even if the run ends in a warning (say, a nearly full pool). details holds
figures for dashboards: jobs, duration_seconds, verified_datasets, postponed,
and per pool name, used_percent, free_bytes and full_in_weeks. The blueprint
in homeassistant/truenas-backup.yaml pushes everything except success to a
phone, records backed_up runs so a missed backup can be noticed, and passes
the result on as a truenas_backup_result event for the sensors in
homeassistant/truenas-backup-sensors.yaml.

Matrix gets an m.room.message in one room, posted by a bot account through
the Client-Server API (docs/Matrix.md). It is laid out for a phone (Element X):
a status line with an emoji, then short bullet lists. Success is sent as an
m.notice, which Matrix's default push rules don't push, so only failures,
warnings and tests buzz the phone; every result still shows in the room.

Matrix also carries the answers to commands sent in the room (commands.py),
as quiet m.notice messages (say()).

Both channels retry three times, 5 seconds apart, and never raise.
"""

from __future__ import annotations

import html
import json
import logging
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from settings import Settings


log = logging.getLogger("notify")

ATTEMPTS = 3
RETRY_WAIT = 5

# The status line's marker in Matrix.
STATUS_ICONS = {"success": "✅", "warning": "⚠️", "failure": "❌", "test": "🔔"}


class Notifier:

    def __init__(self, settings: Settings, opener=urllib.request.urlopen, sleep=time.sleep):
        self.s = settings
        self._open = opener
        self._sleep = sleep

    def payload(self, status: str, title: str, message: str, backed_up: bool = False,
                details: dict | None = None) -> dict:
        """The Home Assistant webhook's JSON body."""
        return {
            "status": status,
            "title": title,
            "message": message,
            "backed_up": backed_up,
            "source": socket.gethostname(),
            "target": self.s.display_name,
            "details": details or {},
        }

    def send(self, status: str, title: str, message: str, backed_up: bool = False,
             details: dict | None = None) -> bool:
        """Sends to every configured channel; True when all of them got it."""

        channels = []
        if self.s.ha_webhook_url:
            channels.append(self._home_assistant)
        if self.s.has_matrix:
            channels.append(self._matrix)

        if not channels:
            log.info("Neither HA_WEBHOOK_URL nor Matrix is set, so no notification was sent.")
            return False

        # A list, not a generator: one channel failing must not skip the next.
        return all([channel(status, title, message, backed_up, details) for channel in channels])

    def say(self, text: str) -> bool:
        """Posts a plain answer to a command in the Matrix room, quietly."""

        if not self.s.has_matrix:
            return False
        return self._matrix_post({"msgtype": "m.notice", "body": text}, "reply")

    # ---- the channels ----------------------------------------------------------

    def _home_assistant(self, status: str, title: str, message: str, backed_up: bool,
                        details: dict | None) -> bool:

        request = urllib.request.Request(
            self.s.ha_webhook_url,
            data=json.dumps(self.payload(status, title, message, backed_up, details)).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        return self._deliver(request, "Home Assistant", status, self.s.ha_verify_tls)

    def _matrix(self, status: str, title: str, message: str, backed_up: bool,
                details: dict | None) -> bool:
        return self._matrix_post(matrix_message(status, title, message, self.s.display_name), status)

    def _matrix_post(self, content: dict, status: str) -> bool:

        # One transaction ID for every try: if a try reached the homeserver
        # but its answer was lost, the retry is not posted a second time.
        room = urllib.parse.quote(self.s.matrix_room_id, safe="")
        url = (f"{self.s.matrix_homeserver_url}/_matrix/client/v3/rooms/{room}"
               f"/send/m.room.message/truenas-backup-{uuid.uuid4().hex}")

        request = urllib.request.Request(
            url,
            data=json.dumps(content).encode(),
            method="PUT",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.s.matrix_access_token}",
            },
        )
        return self._deliver(request, "Matrix", status, self.s.matrix_verify_tls)

    def _deliver(self, request: urllib.request.Request, name: str, status: str, verify_tls: bool) -> bool:
        """Sends one request, retrying network errors and busy servers."""

        context = tls_context(verify_tls)

        for attempt in range(1, ATTEMPTS + 1):
            try:
                with self._open(request, timeout=20, context=context) as response:
                    response.read()
                log.info("Sent '%s' notification to %s.", status, name)
                return True
            except urllib.error.HTTPError as exc:
                # A refusal (bad token, bot not in the room) won't change on a
                # retry; only "too many requests" and server errors might.
                log.warning("%s refused the notification (try %d of %d): HTTP %d %s",
                            name, attempt, ATTEMPTS, exc.code, exc.reason)
                if exc.code < 500 and exc.code != 429:
                    return False
            except (urllib.error.URLError, OSError) as exc:
                log.warning("%s not reached (try %d of %d): %s", name, attempt, ATTEMPTS, exc)
            if attempt < ATTEMPTS:
                self._sleep(RETRY_WAIT)

        return False


def tls_context(verify_tls: bool) -> ssl.SSLContext | None:
    """None (Python's default checks) or, for a self-signed certificate, no checks."""

    if verify_tls:
        return None
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


# ---- the Matrix message ----------------------------------------------------------

def sections(message: str) -> tuple[list[str], list[str], list[str]]:
    """Splits a run's message (backup.py) into what happened, warnings and health.

    The message's first line is what happened, in a few sentences; then one
    "Warning: ..." line per warning; then one "label: value" line per pool
    and one for SMART.
    """

    lines = [line.strip() for line in message.splitlines() if line.strip()]
    if not lines:
        return [], [], []

    # One bullet per sentence: a sentence ends at ". " before a capital.
    summary = re.split(r"(?<=\.)\s+(?=[A-Z])", lines[0])
    warnings = [line[len("Warning: "):] for line in lines[1:] if line.startswith("Warning: ")]
    health = [line for line in lines[1:] if not line.startswith("Warning: ")]
    return summary, warnings, health


def _html_item(line: str) -> str:
    """A list item whose leading "label:" (a pool's name, SMART) is bold."""

    label, sep, value = line.partition(": ")
    if sep and len(label) <= 40:
        return f"<li><strong>{html.escape(label)}:</strong> {html.escape(value)}</li>"
    return f"<li>{html.escape(line)}</li>"


def _html_list(items: list[str]) -> str:
    return "<ul>" + "".join(_html_item(i) for i in items) + "</ul>" if items else ""


def matrix_message(status: str, title: str, message: str, box: str) -> dict:
    """The m.room.message content: HTML for Element X, plus plain text for
    the lock-screen notification and clients without HTML."""

    icon = STATUS_ICONS.get(status, "ℹ️")
    summary, warnings, health = sections(message)
    # Which boxes: the backup box, and the primary this container runs on.
    who = [("Backup box", box), ("Sent by", socket.gethostname())]
    who = [(label, value) for label, value in who if value]

    # Plain text: the status line first, as that is what a notification shows.
    text = [f"{icon} {title}", " · ".join(f"{label}: {value}" for label, value in who), ""]
    text += [f"• {s}" for s in summary]
    if warnings:
        text += ["", "⚠️ Warnings"] + [f"• {w}" for w in warnings]
    if health:
        text += ["", "💽 Backup box health"] + [f"• {h}" for h in health]

    # HTML: only tags Element X renders (p, strong, br, ul, li).
    who_html = " · ".join(f"<strong>{label}:</strong> {html.escape(value)}" for label, value in who)
    parts = [f"<p>{icon} <strong>{html.escape(title)}</strong><br>{who_html}</p>", _html_list(summary)]
    if warnings:
        parts.append("<p><strong>⚠️ Warnings</strong></p>" + _html_list(warnings))
    if health:
        parts.append("<p><strong>💽 Backup box health</strong></p>" + _html_list(health))

    return {
        # m.notice is not pushed under Matrix's default rules: a success stays quiet.
        "msgtype": "m.notice" if status == "success" else "m.text",
        "body": "\n".join(text).strip(),
        "format": "org.matrix.custom.html",
        "formatted_body": "".join(parts),
    }
