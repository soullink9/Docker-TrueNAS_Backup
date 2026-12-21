"""
The backup box's health, for the report the notifications carry.

Reads what the backup box's own TrueNAS API already knows, while the box is
on for a backup or a scrub:

  * each pool's state, used space and the read/write/checksum errors of its
    disks (pool.query)
  * SMART problems. TrueNAS 25.10 has no SMART API of its own: it reads every
    disk's SMART data itself and raises SMART* alerts (failed self-test,
    uncorrected errors, ...), so those alerts are the SMART status (alert.list).
  * trends, from the run history (history.py): how much each pool grew since
    the last run, and when it will be full at its recent rate.

report() is plain data in, plain data out, so it is tested without a TrueNAS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import history


@dataclass
class Health:
    """lines: one per pool plus the SMART line, always shown in the report.
    warnings: anything that needs a look; any of them makes the run a warning.
    pools: per pool, what the run history keeps (history.pool_record).
    details: per pool, the figures Home Assistant's sensors show."""

    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pools: dict[str, dict] = field(default_factory=dict)
    details: list[dict] = field(default_factory=list)


def size(nbytes: int) -> str:
    """1234567890123 -> '1.1 TiB'; a negative number keeps its sign."""

    if nbytes < 0:
        return "-" + size(-nbytes)

    value = float(nbytes)

    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024

    return f"{value:.1f} PiB"


def disk_errors(topology: dict | None) -> int:
    """Read + write + checksum errors over every disk in a pool's topology."""

    total = 0

    def walk(vdevs: list) -> None:
        nonlocal total
        for vdev in vdevs or []:
            if vdev.get("type") == "DISK":
                stats = vdev.get("stats") or {}
                total += sum(int(stats.get(k) or 0) for k in ("read_errors", "write_errors", "checksum_errors"))
            walk(vdev.get("children") or [])

    for vdevs in (topology or {}).values():
        walk(vdevs)

    return total


def plain(text: str) -> str:
    """Alert text without TrueNAS's HTML tags."""
    return re.sub(r"<[^>]+>", "", text or "").strip()


def report(pools: list[dict], alerts: list[dict], wanted: list[str], warn_percent: int,
           runs: list[dict] | None = None, now: float = 0.0, full_warn_weeks: int = 0) -> Health:
    """The health of the pools named in `wanted` ([] = all) and the SMART
    alerts. runs (the run history, oldest first) and now (epoch seconds) add
    each pool's growth and fill forecast; full_warn_weeks warns on the latter."""

    health = Health()
    by_name = {p.get("name"): p for p in pools}

    for name in wanted:
        if name not in by_name:
            health.warnings.append(f"Pool {name} was not found on the backup box")

    for pool in pools:

        name = pool.get("name")

        if wanted and name not in wanted:
            continue

        line = f"{name}: {pool.get('status', 'UNKNOWN')}"

        total, used = pool.get("size") or 0, pool.get("allocated") or 0
        if total:
            percent = round(used * 100 / total)
            line += f", {percent}% used, {size(pool.get('free') or 0)} free"
            if warn_percent and percent >= warn_percent:
                health.warnings.append(f"Pool {name} is {percent}% full (warning at {warn_percent}%)")

            weeks = None
            if runs is not None:
                grew = history.growth(runs, name, used)
                if grew is not None:
                    line += f", {'+' if grew >= 0 else ''}{size(grew)} since the last run"
                weeks = history.weeks_until_full(runs, name, now, total, used)
                if weeks is not None and weeks < 520:
                    line += f", full in about {round(weeks)} weeks"
                    if full_warn_weeks and weeks < full_warn_weeks:
                        health.warnings.append(
                            f"Pool {name} will be full in about {round(weeks)} weeks at its current growth")

            health.pools[name] = history.pool_record(pool)
            health.details.append({
                "name": name, "used_percent": percent, "free_bytes": int(pool.get("free") or 0),
                "full_in_weeks": round(weeks, 1) if weeks is not None else None,
            })

        if not pool.get("healthy", True):
            detail = pool.get("status_detail") or "not healthy"
            health.warnings.append(f"Pool {name} is {pool.get('status')}: {detail}")

        errors = disk_errors(pool.get("topology"))
        if errors:
            line += f", {errors} disk errors"
            health.warnings.append(f"Pool {name} has {errors} read/write/checksum errors on its disks")

        health.lines.append(line)

    smart = [
        plain(a.get("formatted") or a.get("text") or a.get("klass", ""))
        for a in alerts
        if str(a.get("klass", "")).startswith("SMART") and not a.get("dismissed")
    ]

    if smart:
        health.lines.append(f"SMART: {len(smart)} problem(s)")
        health.warnings.extend(f"SMART: {text}" for text in smart)
    else:
        health.lines.append("SMART: no problems reported")

    return health
