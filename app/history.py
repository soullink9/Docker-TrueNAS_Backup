"""
The run history: a short record of every finished run, kept in DATA_DIR, so
a report can say how things are changing and not only how they are now.

Each record holds when the run ended, what it did, its status, how long it
took and the size and use of each pool on the backup box. From those:

  * growth: how much a pool's used space changed since the last run;
  * fill forecast: when a pool will be full at its recent rate of growth (a
    straight line through the last 90 days of runs), with a warning when that
    is within FULL_WARN_WEEKS;
  * usual run time: the median of the last runs that did the same jobs.

The file also keeps the newest BMC event-log entry already reported (bmc.py),
so each report only shows what is new.

History is a nicety: when the file can't be read or written the run goes on
as before, with a line in the log.
"""

from __future__ import annotations

import json
import logging
import statistics
from pathlib import Path


log = logging.getLogger("history")

HISTORY_NAME = "history.json"

# About two years of weekly runs plus monthly scrubs; the file stays small.
KEEP_RUNS = 150

# The fill forecast uses runs from this far back, needs at least this many
# points and this much time between the first and the last.
FORECAST_DAYS = 90
FORECAST_MIN_POINTS = 3
FORECAST_MIN_SPAN_DAYS = 14

# The usual run time: the median of this many earlier runs of the same jobs.
USUAL_RUNS = 8

DAY = 86400


class History:
    """history.json in DATA_DIR: {"runs": [...oldest first], "bmc_sel_last": id}."""

    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def in_dir(cls, data_dir: str) -> "History":
        return cls(Path(data_dir) / HISTORY_NAME)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"runs": []}
        except (OSError, ValueError) as exc:
            log.warning("Could not read %s (%s); starting a new history.", self.path, exc)
            return {"runs": []}
        if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
            return {"runs": []}
        return data

    def save(self, data: dict) -> None:
        data["runs"] = data.get("runs", [])[-KEEP_RUNS:]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not write %s: %s", self.path, exc)

    @property
    def runs(self) -> list[dict]:
        return self.load()["runs"]

    def add(self, record: dict) -> None:
        data = self.load()
        data["runs"].append(record)
        self.save(data)

    def get(self, key: str):
        return self.load().get(key)

    def set(self, key: str, value) -> None:
        data = self.load()
        data[key] = value
        self.save(data)


def pool_record(pool: dict) -> dict:
    """What history keeps of one pool from pool.query."""
    return {"size": int(pool.get("size") or 0), "allocated": int(pool.get("allocated") or 0)}


def growth(runs: list[dict], name: str, allocated: int) -> int | None:
    """Bytes the pool grew (or shrank) since the last run that saw it."""

    for run in reversed(runs):
        before = (run.get("pools") or {}).get(name)
        if before:
            return allocated - int(before.get("allocated") or 0)
    return None


def weeks_until_full(runs: list[dict], name: str, now: float, size: int, allocated: int) -> float | None:
    """Weeks until the pool is full at the recent rate; None when it isn't
    growing or there is too little history to say."""

    points = [
        (float(run["finished"]), float(run["pools"][name]["allocated"]))
        for run in runs
        if name in (run.get("pools") or {}) and now - float(run.get("finished") or 0) <= FORECAST_DAYS * DAY
    ]
    points.append((now, float(allocated)))

    if len(points) < FORECAST_MIN_POINTS or points[-1][0] - points[0][0] < FORECAST_MIN_SPAN_DAYS * DAY:
        return None

    # Least-squares slope, in bytes per second.
    mean_t = statistics.fmean(t for t, _ in points)
    mean_a = statistics.fmean(a for _, a in points)
    spread = sum((t - mean_t) ** 2 for t, _ in points)
    slope = sum((t - mean_t) * (a - mean_a) for t, a in points) / spread if spread else 0

    if slope <= 0:
        return None

    return (size - allocated) / slope / (7 * DAY)


def usual_seconds(runs: list[dict], jobs: list[str]) -> int | None:
    """The median run time of the last successful runs of the same jobs."""

    same = [int(r["seconds"]) for r in runs
            if r.get("jobs") == jobs and r.get("status") == "success" and r.get("seconds")]
    return int(statistics.median(same[-USUAL_RUNS:])) if len(same) >= 2 else None
