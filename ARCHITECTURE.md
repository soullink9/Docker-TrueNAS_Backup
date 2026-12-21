# Architecture

TrueNAS Backup is one Python process in one container on the primary TrueNAS. It has no web server, no database and no port: it waits for a schedule, drives other machines through their own interfaces, and reports the result.

```text
 primary TrueNAS (host network)                                  backup TrueNAS (normally off)
┌───────────────────────────────────────────┐                  ┌───────────────────────────────┐
│ container truenas-backup                  │  IPMI (UDP 623)  │ BMC: power on / soft off /    │
│                                           │ ───────────────▶ │   status, sensors, event log  │
│  scheduler.py ──▶ backup.py (one cycle)   │  WoL broadcast   │ NIC: magic packet             │
│    ▲  │              │  power.py ─────────┼─────────────────▶│                               │
│    │  │              │  truenas_api.py ───┼── wss ──────────▶│ TrueNAS API: pools, scrubs,   │
│    │  │              │        │           │                  │   alerts, snapshots, shutdown │
│    │  │              │        └── wss ──▶ primary's API      │                               │
│    │  │              │          (127.0.0.1: replication.run, │ ◀── ZFS replication (SSH) ─── │
│    │  │              │           snapshots, UPS alerts)      └───────────────────────────────┘
│    │  │              │  verify.py, health.py, history.py, bmc.py
│    │  │              │  notify.py ──── HTTP POST ──▶ Home Assistant webhook ──▶ blueprint ──▶ phone
│    │  │              │      │                                     (event ──▶ sensors package)
│    │  │              │      └───────── HTTP PUT ──▶ Matrix homeserver room ◀──▶ Element X ◀──▶ you
│  commands.py ◀────────────────────────── GET /sync ──┘   (!status, !backup, !wake ...)
│       ▼              ▼                    │
│  /tmp/…/health.json   /data/run.json      │
│  (healthcheck.py)     (journal: resume)   │
│                       /data/history.json  │
│                       (trends, BMC log)   │
└───────────────────────────────────────────┘
```

## The parts

| Part | What it does |
|------|--------------|
| `scheduler.py` | Entry point (PID 1). Checks the settings, resumes an interrupted run, then wakes every 15 s: queues what `BACKUP_SCHEDULE` / `SCRUB_SCHEDULE` (or a Matrix command) made due and runs it in a worker thread. Retries a run postponed by the UPS check, ends a `!wake` on time. Writes a status file for the health check. |
| `backup.py` | One cycle: power on, wait for boot, replicate, scrub, health report, power off, notify. Holds a lock so a manual `backup` and a scheduled one never overlap; keeps a journal in `/data` so a cut-off run can resume. |
| `power.py` | Power on (IPMI, Wake-on-LAN) and off (the backup box's API, IPMI soft-off), in the configured order; "is it up" and "is it off" checks. |
| `truenas_api.py` | Minimal JSON-RPC 2.0 client over WebSocket for TrueNAS 25.10+, including job following. |
| `verify.py` | Works out which snapshot each replication task must deliver and checks it is on the target. Pure data in, data out. |
| `health.py` | Turns `pool.query` and `alert.list` into report lines and warnings, with each pool's growth and fill forecast. Pure data in, data out. |
| `history.py` | The run history in `/data/history.json`, and the trend sums (growth, fill forecast, usual run time). |
| `bmc.py` | Reads `ipmitool sdr list` and `sel elist` output into report lines and warnings. Pure data in, data out. |
| `commands.py` | Reads the Matrix room for commands from `MATRIX_COMMAND_USERS` (long-poll `/sync`) and hands them to the scheduler. |
| `notify.py` | Posts the result to the Home Assistant webhook and/or a Matrix room (formatted for Element X). |
| `settings.py` | Reads every environment variable (with `_FILE` and quote handling) and lists every problem at once. |
| `healthcheck.py` | Docker's health check: is the status file fresh and are the settings valid? |
| `homeassistant/truenas-backup.yaml` | The blueprint: phone alerts and the daily missed-backup check; passes each result on as a `truenas_backup_result` event. |
| `homeassistant/truenas-backup-sensors.yaml` | A Home Assistant package of template sensors that read that event: last result, last success, run time, pool use, full forecast. |
| `homeassistant/icon.png`, `icon@2x.png` | The blueprint's icon (256 and 512 px renders of `icon.svg`), shown by blueprint marketplaces next to the YAML. |

## A run, start to finish

1. The scheduler sees `BACKUP_SCHEDULE` come due and starts a cycle in a thread. If the primary's UPS is on battery the run is postponed and tried again later; otherwise the journal records it.
2. `power.py` checks whether the backup box answers on `CHECK_PORT`. If not, it tries `POWER_ON_ORDER` until one method works, then waits up to `BOOT_TIMEOUT` and `SETTLE_SECONDS`.
3. For each task in `REPLICATION_TASKS`, the primary's API runs it (`replication.run`) and the job is followed to the end; `verify.py` then checks the newest snapshot of each source dataset is on the target. A failure is retried.
4. If a scrub is due, every pool on the backup box is scrubbed at once and followed through its scan state.
5. `health.py` builds the health report from the backup box's API and the run history; `bmc.py` adds the BMC's sensors and new events.
6. `power.py` shuts the box down with `POWER_OFF_ORDER` and confirms it is off.
7. The run is added to the history, `notify.py` posts the outcome, and the journal is removed.

## Build, test and release

| What | Where | How |
|------|-------|-----|
| Offline checks | `tools/check.py` | Standard library only; versions, pins, approved dependencies, telemetry, workflows, docs; runs `tests/test_release.py` |
| Unit tests | `tests/`, Dockerfile stage `app-checks` | `docker build --target app-checks .` runs them in the image's own Python |
| Image | `scripts/build_image.sh` | `linux/amd64`, version from `VERSION` via `--build-arg` |
| Image check | `scripts/check_image.py` | User, volume, health check, no ports, labels, no baked-in secrets; the release file |
| Smoke test | `scripts/run_smoke_test.sh` + `smoke_test.py` | Read-only, no capabilities, no network; must become healthy |
| CI | `.gitea/workflows/test.yml`, `.github/workflows/ci.yml` | Every check; on `main`, `:latest` and `:sha-<commit>` |
| Release | `.gitea/workflows/release.yml`, `.github/workflows/release.yml` | On a `v<VERSION>` tag: checks, release with notes and image file, then `:<VERSION>` and `:latest` |

## Decisions worth knowing

- **Host networking, no port.** Wake-on-LAN broadcasts must reach the LAN, and the primary's API is reached on `127.0.0.1`, so the container shares the host's network. That departs from the usual "one shared Docker network, one published port": this container serves nothing, so there is no port to publish and nothing for other containers to reach. To make up for the wider network view it runs unprivileged, read-only and with no capabilities.
- **Commands without a port.** Matrix commands arrive by the container asking the homeserver (`/sync`), not by anything calling in, so it still listens on nothing. Only the users in `MATRIX_COMMAND_USERS` are heard.
- **Verification from snapshots, not the task's word.** A task's FINISHED state is TrueNAS's own claim; the snapshot lists on both boxes are the evidence. Only the datasets the task names are checked, which keeps it to two quick names-only queries per task.
- **History in a JSON file.** About 150 small records; a database would be more to maintain than the data is worth. Losing the file only resets the trends.
- **No HTTP health endpoint.** With no server, the health check reads a status file the scheduler rewrites every 15 seconds, using the image's own Python.
- **Failures are alerts, not an unhealthy container.** A failed backup is reported to Home Assistant or Matrix; the container only goes unhealthy when the scheduler stopped or the settings are wrong, which a restart can't fix either.
- **The box is never powered off under a running job.** A replication or scrub that times out is left running on TrueNAS and the box left on, because cutting power mid-write is worse than a box left on.
- **Named volume for `/data`.** Docker gives a new named volume to the image's user (uid 10001), so no `chown` is needed, which a bind mount would.
- **Alpine base.** The smallest official Python image that carries `ipmitool`. Alpine packages are not pinned by version (old versions leave Alpine's mirrors); the base image digest pins the Alpine release they come from.
- **Unprefixed setting names.** The settings predate the house rule of one prefix per app (`BACKUP_SCHEDULE`, `RUN_ON_START`, ...). Renaming them all would break every existing `.env`, so they stay; the services' own names (`TRUENAS_`, `IPMI_`, `HA_`) follow the rule anyway.
- **TLS verification off by default for TrueNAS.** TrueNAS ships self-signed certificates; the primary is reached on `127.0.0.1`. See [Security and Privacy](docs/Security-and-Privacy.md).
- **Info-level logs by default.** A run happens once a week and logs about twenty lines, each a step someone may need when something went wrong. `LOG_LEVEL=warning` quiets it.
