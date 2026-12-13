# Services

What the container talks to, which parts of each it uses, and why.

## TrueNAS API (both boxes)

The JSON-RPC 2.0 API over a WebSocket at `wss://<box>/api/current` (TrueNAS SCALE 25.10 or later), signed in with `auth.login_with_api_key`. The client is `app/truenas_api.py`, built on `websocket-client`.

| Method | Box | Why |
|--------|-----|-----|
| `replication.query` | primary | Finds each task in `REPLICATION_TASKS` by name, and reads its state after its job |
| `replication.run` | primary | Starts a task; returns a job id |
| `core.get_jobs` | both | Follows a replication job, and checks whether a scrub job is still running |
| `pool.query` | backup | Pool state, size, free space and per-disk error counts for the report and scrubs |
| `pool.scrub.scrub` | backup | Starts a scrub of each pool |
| `alert.list` | backup | SMART problems: TrueNAS 25.10 has no SMART API, it raises `SMART*` alerts instead |
| `system.shutdown` | backup | The `api` shutdown method |

A scrub is followed through each pool's own scan state (`pool.query`), not its job, so it survives the backup box rebooting.

## IPMI (the backup box's BMC)

`ipmitool -I lanplus` over UDP port 623, with an Operator user: `chassis power on`, `chassis power soft` (a power-button press, which TrueNAS answers with a clean shutdown) and `chassis power status` (to confirm it is off). Optional.

## Wake-on-LAN

A magic packet (6 × `FF`, then the MAC 16 times) sent as a UDP broadcast to `WOL_BROADCAST`, ports 9 and 7 (both are in use for Wake-on-LAN). Power-on only. Optional.

## Home Assistant

One `POST` of a small JSON body to a webhook (`HA_WEBHOOK_URL`) after each run, retried 3 times. The body is described in [Home Assistant](Home-Assistant.md#what-the-container-sends). The blueprint in `homeassistant/` turns it into phone notifications and a missed-backup check.

## Matrix

One `PUT /_matrix/client/v3/rooms/<MATRIX_ROOM_ID>/send/m.room.message/<transaction id>` to your homeserver after each run, signed with the bot's access token, retried 3 times with the same transaction id (so a retry is never posted twice). A refusal (401, 403, 404) is not retried. The message is an `m.text` (an `m.notice` for success, which isn't pushed) with a plain-text `body` and an HTML `formatted_body` (`org.matrix.custom.html`) using only tags Element X renders. Not end-to-end encrypted. Setup: [Matrix](Matrix.md).
