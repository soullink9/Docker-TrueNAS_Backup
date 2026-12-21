"""
The backup box's hardware, as its BMC sees it, for the report.

While the box is on for a run, two ipmitool commands are read through the
same IPMI login that powers it on (power.py):

  * `sdr list`: every sensor with its reading and status. A sensor whose
    status is anything but ok (ns = no reading, which an empty fan header
    gives) is a warning: nc non-critical, cr critical, nr non-recoverable.
    The report shows how many sensors were read and the hottest one.
  * `sel elist`: the System Event Log. Entries newer than the last one
    already reported (kept in the run history) are warnings, except the
    power and boot events every run causes itself. The first run only notes
    where the log stands, so years of old entries aren't reported at once.

Off with IPMI_SENSORS=false. Plain text in, data out; tested without a BMC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


# Sensor statuses that need no warning.
FINE_STATUSES = {"ok", "ns", ""}

# Event-log entries that every power-on and shutdown makes, so not news.
ROUTINE_EVENTS = re.compile(
    r"ACPI|Power Button|System Restart|System Boot|OS Boot|Log area reset|Event Logging Disabled",
    re.IGNORECASE,
)

# At most this many new event-log entries are listed one by one.
MAX_EVENTS_LISTED = 5

TEMPERATURE = re.compile(r"^(-?\d+(?:\.\d+)?) degrees C$")


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sel_last: int | None = None      # the newest event-log entry, to remember


def sensors(sdr: str) -> Report:
    """`ipmitool sdr list` output -> a summary line and a warning per bad sensor."""

    report = Report()
    read, hottest = 0, None

    for line in sdr.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3 or not parts[0]:
            continue
        name, value, status = parts[0], parts[1], parts[2].lower()
        if status == "ns":
            continue
        read += 1
        if status not in FINE_STATUSES:
            report.warnings.append(f"BMC sensor {name}: {value} ({status})")
        match = TEMPERATURE.match(value)
        if match and (hottest is None or float(match.group(1)) > hottest[1]):
            hottest = (name, float(match.group(1)))

    if read:
        line = f"BMC: {read} sensors read, {len(report.warnings) or 'none'} out of range"
        if hottest:
            line += f", hottest {hottest[0]} {hottest[1]:.0f} °C"
        report.lines.append(line)

    return report


def events(sel: str, last: int | None) -> Report:
    """`ipmitool sel elist` output -> warnings for entries newer than `last`.

    Entry IDs are hex. When the newest ID is below `last` the log was cleared,
    so every entry is new. last=None (the first run) reports nothing.
    """

    entries: list[tuple[int, str]] = []

    for line in sel.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        try:
            entry_id = int(parts[0], 16)
        except ValueError:
            continue
        entries.append((entry_id, " ".join(p for p in parts[1:] if p)))

    report = Report(sel_last=max((i for i, _ in entries), default=last))

    if last is None or not entries:
        return report

    if report.sel_last < last:
        last = -1          # cleared since the last run

    new = [text for i, text in entries if i > last and not ROUTINE_EVENTS.search(text)]

    report.warnings += [f"BMC event: {text}" for text in new[:MAX_EVENTS_LISTED]]
    if len(new) > MAX_EVENTS_LISTED:
        report.warnings.append(f"BMC event log: {len(new) - MAX_EVENTS_LISTED} more new entries")

    return report
