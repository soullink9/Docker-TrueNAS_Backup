"""
Checks that a replication really landed: after a task reports success, the
newest snapshot each of its source datasets had when the run started must be
on the target.

A replication task can end FINISHED while a dataset was skipped or the target
quietly fell behind, so this looks at the snapshots themselves instead of
trusting the task's own state:

  1. Before the task runs, the source datasets' snapshot names are listed on
     the primary (pool.snapshot.query, names only, which TrueNAS answers fast).
  2. The newest one the task would send is picked: TrueNAS replicates the
     snapshots whose names match the naming schemas of the task's periodic
     snapshot tasks (and "also include" schemas), and the time in that name
     orders them, as TrueNAS's own replication engine does.
  3. After the task, the target datasets' snapshot names are listed on the
     box that holds them (the backup box for a push, the primary for a local
     task), and that snapshot must be among them.

Each source dataset maps to its target the way TrueNAS maps it: the path
below the source datasets' common parent, under the task's target dataset.
Only the datasets named in the task are checked, not their children.

Some tasks can't be checked this way and are reported as such: pull tasks
(the target is the primary, but the source isn't reachable from here), tasks
that pick snapshots by a name regex (names say nothing about order), and
tasks that only send snapshots matching a schedule (the newest may be skipped
on purpose).

The functions here are plain data in, data out, so they are tested without
a TrueNAS.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime


@dataclass
class Plan:
    """What to check for one task: source dataset -> (target dataset, the
    snapshot name that must arrive, or None when the source had none)."""

    task: str
    expected: dict[str, tuple[str, str | None]]
    target_side: str          # "backup" (push) or "primary" (local)


class Unverifiable(Exception):
    """The task can't be checked; the message says why."""


def source_base(sources: list[str]) -> str:
    """The common parent of the source datasets, as TrueNAS computes it."""

    common = os.path.commonpath(sources).rstrip("/")
    if not all(s == common or s.startswith(f"{common}/") for s in sources):
        common = common[:common.rfind("/") + 1]
    return common


def target_dataset(task: dict, source: str) -> str:
    """Where TrueNAS puts `source` on the target, for this task."""

    rel = os.path.relpath(source, source_base(task["source_datasets"]))
    return os.path.normpath(os.path.join(task["target_dataset"], rel))


def schemas(task: dict) -> list[str]:
    """The naming schemas whose snapshots the task sends."""

    found = [t.get("naming_schema") for t in task.get("periodic_snapshot_tasks") or []]
    found += list(task.get("naming_schema") or []) + list(task.get("also_include_naming_schema") or [])
    return [s for s in dict.fromkeys(found) if s]


def snapshot_time(name: str, schema: str) -> float | None:
    """The time in a snapshot name made from `schema`, or None if it isn't one.

    Same rules as TrueNAS: %s is epoch seconds, and a "+" in a %z offset is
    written as "--" in the name (an older form used ":").
    """

    try:
        if "%s" in schema:
            match = re.fullmatch(re.escape(schema).replace("%s", "([0-9]+)"), name)
            return float(match.group(1)) if match else None
        if "%z" in schema:
            name = name.replace("--", "+") if "--" in name else name.replace(":", "+")
        return datetime.strptime(name, schema).timestamp()
    except (ValueError, re.error):
        return None


def newest(names: list[str], task_schemas: list[str]) -> str | None:
    """The newest of `names` that the task would send, by the time in its name."""

    best, best_time = None, None

    for name in names:
        times = [t for t in (snapshot_time(name, s) for s in task_schemas) if t is not None]
        if times and (best_time is None or max(times) > best_time):
            best, best_time = name, max(times)

    return best


def plan(task: dict, source_names: dict[str, list[str]]) -> Plan:
    """What must arrive, from the snapshot names the sources had before the
    run. Raises Unverifiable for tasks this check doesn't cover."""

    name = task.get("name", "?")

    if task.get("direction") == "PULL":
        raise Unverifiable(f"'{name}' is a pull task")
    if task.get("name_regex"):
        raise Unverifiable(f"'{name}' picks snapshots by a name regex")
    if task.get("only_matching_schedule"):
        raise Unverifiable(f"'{name}' only sends snapshots that match its schedule")

    task_schemas = schemas(task)
    if not task_schemas:
        raise Unverifiable(f"'{name}' has no naming schema")

    expected = {
        source: (target_dataset(task, source), newest(source_names.get(source) or [], task_schemas))
        for source in task["source_datasets"]
    }

    return Plan(name, expected, "primary" if task.get("transport") == "LOCAL" else "backup")


def missing(p: Plan, target_names: dict[str, list[str]]) -> list[str]:
    """One line per source dataset whose newest snapshot isn't on the target."""

    problems = []

    for source, (target, snapshot) in p.expected.items():
        if snapshot and snapshot not in (target_names.get(target) or []):
            problems.append(f"{source}@{snapshot} is not on the target ({target})")

    return problems


def checked(p: Plan) -> int:
    """How many datasets had a snapshot to check."""
    return sum(1 for _, snapshot in p.expected.values() if snapshot)
