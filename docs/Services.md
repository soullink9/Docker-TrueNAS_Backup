# Services

What the container talks to, which parts of each it uses, and why.

## TrueNAS API (both boxes)

The JSON-RPC 2.0 API over a WebSocket at `wss://<box>/api/current` (TrueNAS SCALE 25.10 or later), signed in with `auth.login_with_api_key`. The client is `app/truenas_api.py`, built on `websocket-client`.

| Method | Box | Why |
|--------|-----|-----|
| `replication.query` | primary | Finds each task in `REPLICATION_TASKS` by name (with its datasets and naming schemas), and reads its state after its job |
| `replication.run` | primary | Starts a task; returns a job id |
| `core.get_jobs` | both | Follows a replication job, and checks whether a scrub job is still running |
| `pool.snapshot.query` | both | Snapshot names of the task's source datasets (primary) and target datasets (backup box), names only, to check the copy landed |
| `alert.list` | primary | Whether its UPS is on battery (`UPSOnBattery`, `UPSBatteryLow`), for `UPS_CHECK` |
| `pool.query` | backup | Pool state, size, free space and per-disk error counts for the report and scrubs |
| `pool.scrub.scrub` | backup | Starts a scrub of each pool |
| `alert.list` | backup | SMART problems: TrueNAS 25.10 has no SMART API, it raises `SMART*` alerts instead |
| `system.shutdown` | backup | The `api` shutdown method |

A scrub is followed through each pool's own scan state (`pool.query`), not its job, so it survives the backup box rebooting.

### Checking that the copy landed

A replication task can report success while a dataset fell behind, so after each task (`VERIFY_REPLICATION`) the container looks at the snapshots themselves:

1. Before the task runs, it lists the snapshots of each source dataset on the primary and picks the newest one the task would send: the snapshots whose names match the naming schema of the task's periodic snapshot tasks (or its "also include" schemas), ordered by the time in the name, the way TrueNAS's own replication engine picks them.
2. After the task, it lists the snapshots of the matching target dataset on the backup box (the primary, for a local task). The target dataset is worked out as TrueNAS does: the path below the source datasets' common parent, under the task's target dataset.
3. If that snapshot isn't there, the task has failed: it is retried like any failed task, and the run reports which dataset is behind.

The report says "Replication succeeded and was verified on N datasets". Only the datasets named in the task are checked, not their children. Some tasks can't be checked this way, and the report says so on a line starting "Not verified": pull tasks, tasks that pick snapshots by a name regex, and tasks set to only replicate snapshots matching their schedule.

## IPMI (the backup box's BMC)

`ipmitool -I lanplus` over UDP port 623, with an Operator user: `chassis power on`, `chassis power soft` (a power-button press, which TrueNAS answers with a clean shutdown) and `chassis power status` (to confirm it is off). Optional.

### The BMC's hardware check

With IPMI set and `IPMI_SENSORS=true` (the default), each run also reads, while the box is on:

- `sdr list`: every sensor. The report gets one line, such as `BMC: 42 sensors read, none out of range, hottest CPU Temp 51 °C`. A sensor in a non-critical (`nc`), critical (`cr`) or non-recoverable (`nr`) state is a warning. Sensors with no reading (`ns`, such as an empty fan header) are skipped.
- `sel elist`: the System Event Log. Entries added since the last run are warnings (up to five listed, then a count), except the power and boot events every run causes itself (ACPI power states, power button, system boot and restart, log cleared). The first run only notes where the log stands, so old entries aren't reported. The newest entry seen is kept in `/data/history.json`.

## Wake-on-LAN

A magic packet (6 × `FF`, then the MAC 16 times) sent as a UDP broadcast to `WOL_BROADCAST`, ports 9 and 7 (both are in use for Wake-on-LAN). Power-on only. Optional.

## Home Assistant

One `POST` of a small JSON body to a webhook (`HA_WEBHOOK_URL`) after each run, retried 3 times. The body is described in [Home Assistant](Home-Assistant.md#what-the-container-sends). The blueprint in `homeassistant/` turns it into phone notifications and a missed-backup check, and passes it on as an event for the dashboard sensors.

## Matrix

One `PUT /_matrix/client/v3/rooms/<MATRIX_ROOM_ID>/send/m.room.message/<transaction id>` to your homeserver after each run, signed with the bot's access token, retried 3 times with the same transaction id (so a retry is never posted twice). A refusal (401, 403, 404) is not retried. The message is an `m.text` (an `m.notice` for success, which isn't pushed) with a plain-text `body` and an HTML `formatted_body` (`org.matrix.custom.html`) using only tags Element X renders. Not end-to-end encrypted. Setup: [Matrix](Matrix.md).

With `MATRIX_COMMAND_USERS` set, the container also reads the room for [commands](Matrix.md#commands): a long-poll `GET /_matrix/client/v3/sync` (held open up to 30 seconds by the homeserver, then asked again), filtered to that one room's messages, with the same token. The first sync only marks where the room stands, so nothing sent before the container started is acted on. Answers go back as `m.notice` messages through the same `PUT`. A refused token (401, 403) turns commands off until the container restarts; other errors are retried, waiting 30 seconds and doubling up to 10 minutes.

