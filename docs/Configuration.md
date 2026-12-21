# Configuration

Every setting is an environment variable. Most live in `.env` (copied from [`.env.example`](../.env.example)); the schedules and time zone are in [`docker-compose.yml`](../docker-compose.yml). After changing either, run `docker compose up -d`: that recreates the container. A `docker restart` keeps the old values.

## Special characters and quoting

- **Compose's `.env` rules:** `$` starts a variable and ` #` (space, hash) starts a comment. Wrap a value containing either in **single quotes**, which compose takes literally: `IPMI_PASSWORD='pa$$ #1'`.
- **Quotes are forgiven:** each value is trimmed and loses **one pair of matching outer quotes** (`"..."` or `'...'`). Portainer's and Dockge's environment editors and compose's `environment:` list pass quotes on literally; this makes `"secret"` arrive as `secret` wherever you typed it.
- **A value that contains a single quote**, or anything you'd rather not have in `.env`: put it in a file and use `_FILE` (below).

## Secrets from files (`_FILE`)

Every variable also works as `<NAME>_FILE`: the value is read from that file, trimmed, and its outer quotes removed. Use it with Docker secrets or a root-only file:

```yaml
    environment:
      TRUENAS_API_KEY_FILE: /run/secrets/truenas_api_key
    secrets: [truenas_api_key]

secrets:
  truenas_api_key:
    file: ./secrets/truenas_api_key.txt
```

Set either `NAME` or `NAME_FILE`, not both: that is reported as a setting problem. The file must be readable by the container's user (uid 10001).

## Schedule

| Variable | Default | What it does |
|----------|---------|--------------|
| `TZ` | UTC | Your time zone, e.g. `America/New_York`. Both schedules use it. |
| `BACKUP_SCHEDULE` | `0 1 * * mon` | When to back up, cron syntax: minute hour day month weekday. `0 2 * * sat` = Saturdays at 2:00 AM; `0 1 * * mon,thu` = twice a week. |
| `SCRUB_SCHEDULE` | empty (off) | When to scrub the backup box's pools, cron syntax. `0 1 1 * *` = the 1st of every month at 1:00 AM. Needs the backup box's API. |
| `RUN_ON_START` | `false` | `true` also runs a backup right after the container starts. |

## The backup box

| Variable | Default | What it does |
|----------|---------|--------------|
| `BACKUP_HOST` | (required) | The backup box's TrueNAS IP, the one the replication's SSH connection uses. |
| `BACKUP_NAME` | `BACKUP_HOST` | Friendly name in notifications. |
| `CHECK_PORT` | `22` | The port that answers once the box has booted. |
| `BACKUP_POOLS` | empty (all) | Pools to scrub and report on, comma-separated. |
| `SPACE_WARN_PERCENT` | `80` | Warn when a pool is at least this full. `0` turns it off. |
| `FULL_WARN_WEEKS` | `12` | Warn when a pool will be full within this many weeks at its recent growth (a straight line through the last 90 days of runs; needs three runs over two weeks). `0` turns the warning off; the forecast still shows in the report. |
| `SCRUB_TIMEOUT` | `172800` | Seconds (48 h) before a scrub still running counts as failed. All pools scrub at once, so it is about the biggest pool. The box is left on under it. |

## Power on and shut down

| Variable | Default | What it does |
|----------|---------|--------------|
| `POWER_ON_ORDER` | `ipmi,wol` | Power-on methods to try, in order. Unconfigured ones are skipped. |
| `POWER_OFF_ORDER` | `api,ipmi` | Shutdown methods to try, in order. Unconfigured ones are skipped. |
| `IPMI_HOST`, `IPMI_USER`, `IPMI_PASSWORD` | empty | Optional. The BMC's IP and an Operator user; all three or none. |
| `IPMI_SENSORS` | `true` | With IPMI, read the BMC's sensors and new event-log entries during each run ([Services](Services.md#the-bmcs-hardware-check)). `false` turns it off. |
| `WOL_MAC`, `WOL_BROADCAST` | empty, `255.255.255.255` | Optional Wake-on-LAN. Use your LAN's broadcast, e.g. `192.168.1.255`. |
| `BACKUP_TRUENAS_URL`, `BACKUP_TRUENAS_API_KEY` | empty | Optional but recommended. The backup box's own API: `wss://<backup-box-IP>/api/current` and a key made on the backup box. Both or neither. Needed for `api` shutdown, scrubs and the health report. |
| `BACKUP_TRUENAS_VERIFY_TLS` | `false` | `true` only if the backup box has a trusted certificate. |

## The primary and replication

| Variable | Default | What it does |
|----------|---------|--------------|
| `TRUENAS_URL` | (required) | The primary's API, e.g. `wss://127.0.0.1/api/current`. `wss://` only: TrueNAS revokes a key sent over `ws://`. |
| `TRUENAS_API_KEY` | (required) | A key made on the primary ([Getting Started](Getting-Started.md#3-create-an-api-key-on-the-primary-required)). |
| `TRUENAS_VERIFY_TLS` | `false` | `true` only with a trusted certificate for the name in the URL. |
| `REPLICATION_TASKS` | (required) | Task names exactly as shown in TrueNAS, comma-separated. Run in order. |
| `REPLICATION_RETRIES` | `1` | Retries for a failed task. |
| `RETRY_WAIT` | `300` | Seconds between tries. |
| `REPLICATION_TIMEOUT` | `43200` | Seconds (12 h) before a task still running counts as failed. It is never stopped, and the box is never powered off under it. |
| `VERIFY_REPLICATION` | `true` | After each task, check that the newest snapshot of every source dataset reached the target; a missing one fails the task ([Services](Services.md#checking-that-the-copy-landed)). Needs the backup box's API for push tasks. |

## Timing and behaviour

| Variable | Default | What it does |
|----------|---------|--------------|
| `BOOT_TIMEOUT` | `900` | Seconds to wait for the box to answer after power-on (and for its API to come back if it reboots mid-scrub; at least 5 minutes). |
| `SETTLE_SECONDS` | `120` | Extra wait after it answers, so every TrueNAS service is up. |
| `SHUTDOWN_TIMEOUT` | `900` | Seconds to wait for the box to be off (IPMI power status, else no longer answering). |
| `SHUTDOWN_ON_FAILURE` | `false` | `true` powers the box off even after a failed replication. `false` leaves it on so you can look. |
| `SHUTDOWN_IF_ALREADY_ON` | `false` | `true` powers the box off at the end even if it was already on when the run started. |
| `UPS_CHECK` | `true` | Postpone a run while the primary's UPS is on battery (TrueNAS's UPS service must be set up on the primary). A scheduled run is tried again every 30 minutes, quietly, for up to 12 hours, then skipped with an alert. A run already under way carries on. |

## Home Assistant

| Variable | Default | What it does |
|----------|---------|--------------|
| `HA_WEBHOOK_URL` | empty | The webhook the result is posted to. See [Home Assistant](Home-Assistant.md). |
| `HA_VERIFY_TLS` | `true` | `false` only for HTTPS with a self-signed certificate. |

## Matrix

Optional: set all three to post each result to a Matrix room as well (or instead). Setup: [Matrix](Matrix.md).

| Variable | Default | What it does |
|----------|---------|--------------|
| `MATRIX_HOMESERVER_URL` | empty | Your homeserver's client API, e.g. `https://matrix.example.org`. |
| `MATRIX_ACCESS_TOKEN` | empty | The bot account's access token. A secret: `MATRIX_ACCESS_TOKEN_FILE` works too. |
| `MATRIX_ROOM_ID` | empty | The room's ID, starting with `!` (not a `#` alias). The bot must be in the room. |
| `MATRIX_VERIFY_TLS` | `true` | `false` only for HTTPS with a self-signed certificate. |
| `MATRIX_COMMAND_USERS` | empty (off) | Matrix users allowed to send commands in the room, comma-separated full IDs such as `@soul:example.org`. See [Matrix](Matrix.md#commands). |

## The container

| Variable | Default | What it does |
|----------|---------|--------------|
| `LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error`. |
| `DATA_DIR` | `/data` | The one writable folder. Leave it alone unless you mount the volume elsewhere. |
| `TRUENAS_BACKUP_IMAGE` | `ghcr.io/soullink9/docker-truenas_backup:latest` | Read by compose, not the container: the image to pull. |

If a setting is missing or wrong, the log lists every problem at start, no backup is scheduled, and the container shows as **unhealthy**.

## Logs

Everything goes to the container's output: `docker logs truenas-backup`. A run logs each step (power on, each replication, each scrub, shutdown, the result) at `info`; `warning` and above are things to look at. API keys, passwords, the webhook URL and the Matrix token are never logged.

## The data folder

`/data` holds three small files:

| File | What it is |
|------|------------|
| `run.json` | The journal of the run in progress, removed when the run ends. |
| `history.json` | The last 150 runs: when, what, the result, how long, and each pool's size and used space; and the newest BMC event-log entry already reported. The trends in the report come from it. Delete it to start the trends over. |
| `wake.json` | When a Matrix `!wake` ends, so a restart still shuts the box down on time. Only while a `!wake` is on. |

None of it is worth backing up: losing it only resets the trends. Compose mounts a named volume (`data`) there, which Docker hands to the container's user (uid 10001) by itself. If you bind-mount a host folder instead, make it writable by that user first: `chown 10001 <folder>`.

### Interruptions

A scrub of a 20 TB pool runs for many hours, so a restart in the middle is likely sooner or later.

| What happens mid-run | What the container does |
|----------------------|-------------------------|
| **The primary reboots** (or the container restarts, or is updated) | At start-up the container finds the journal and resumes the run: replication runs again (it only sends what is missing), a scrub still going on the backup box is followed, a scrub that finished meanwhile is reported, and the box is powered off as the original run would have (left on if it was already on before). The report starts with "Resumed the run started ...". |
| **The backup box reboots** | ZFS carries the scrub on at boot. The container waits up to `BOOT_TIMEOUT` (at least 5 minutes) for the box's API to answer again, then keeps following the scrub. |
| **The backup box loses power** | The API stays silent past `BOOT_TIMEOUT`: the run fails with "lost contact", the box is left as it is, and you get an alert. |
| **The primary is off when a run is due** | That run is missed (it is not made up later). Home Assistant's missed-backup alert catches it. |

If a resumed run is cut off three times in a row, it is dropped and you get a "TrueNAS backup interrupted" alert, so a fault can't loop forever.

## Health and status

The container is **healthy** when the scheduler is running and the settings are valid. A failed backup does not make it unhealthy: that is what the Home Assistant alert is for. The next backup and scrub times and the last result:

```sh
docker exec truenas-backup python /opt/truenas-backup/healthcheck.py --status
```
