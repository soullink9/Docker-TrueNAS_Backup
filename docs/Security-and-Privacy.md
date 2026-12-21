# Security and Privacy

The container holds keys that can run replications on the primary and shut down the backup box, so it is built to do that and nothing else.

## What stays where

- **Secrets** (the two TrueNAS API keys, the IPMI password, the Home Assistant webhook URL, the Matrix access token) come only from environment variables or `_FILE` files at run time ([Configuration](Configuration.md#secrets-from-files-_file)). None is baked into the image, a build argument or a layer; `scripts/check_image.py` fails a build whose image carries a value under a secret-looking name.
- They stay in the container's process. They are never logged, never written to `/data`, and never sent anywhere but the service they belong to.
- The IPMI password reaches `ipmitool` through its environment (`-E`), not its command line, so it doesn't show in a process list.
- `.env` holds them in plain text on the primary: make it `chmod 600`, or use `_FILE` with Docker secrets.
- `/data` holds the journal of the run in progress (which steps ran, timestamps), the run history (times, results, pool sizes and used space, the last BMC event-log entry seen) and the end of a Matrix `!wake`. No secrets.

## The API keys

- TrueNAS API keys belong to a user and carry that user's rights. The container needs to run replication tasks and read jobs on the primary, and to shut down, scrub and read pools and alerts on the backup box.
- Always `wss://`: TrueNAS revokes a key that is ever sent over plain `ws://`.
- `TRUENAS_VERIFY_TLS` and `BACKUP_TRUENAS_VERIFY_TLS` default to `false` because TrueNAS ships a self-signed certificate. On the primary the connection is to `127.0.0.1`, so nothing crosses the network. For the backup box, a trusted certificate and `true` stop anyone on the LAN from impersonating it.
- The Home Assistant webhook ID works like a password: anyone who knows it can post fake results. Keep the automation `local_only` (the blueprint does).
- The Matrix access token can post as the bot in any room it is in, and read them: give the bot its own plain account, not yours or an admin. Messages are not end-to-end encrypted ([Matrix](Matrix.md#encryption)); they hold names and states, never secrets.
- Matrix commands are off until `MATRIX_COMMAND_USERS` names who may send them; everyone else's messages are ignored. The homeserver vouches for each message's sender. Commands can start a backup or scrub and power the backup box on or off, nothing more: no settings, no shell, no data.

## Nothing leaves your network

The container contacts only the hosts you configure:

| Host | Why | Setting |
|------|-----|---------|
| The primary's TrueNAS API (normally `127.0.0.1`) | Runs and follows the replication tasks, lists source snapshots, reads its UPS alerts | `TRUENAS_URL` |
| The backup box's TrueNAS API | Shutdown, scrubs, pool and SMART health, lists target snapshots | `BACKUP_TRUENAS_URL` |
| The backup box's `CHECK_PORT` | Is it up? (a TCP connect, nothing sent) | `BACKUP_HOST`, `CHECK_PORT` |
| The backup box's BMC, UDP 623 | IPMI power on, soft off, power status, sensors and event log | `IPMI_HOST` |
| Your LAN's broadcast address, UDP 9 and 7 | The Wake-on-LAN magic packet | `WOL_BROADCAST`, `WOL_MAC` |
| Home Assistant | The result of each run | `HA_WEBHOOK_URL` |
| Your Matrix homeserver | The result of each run, as a message in one room; with commands on, reads that room | `MATRIX_HOMESERVER_URL`, `MATRIX_ROOM_ID` |

There is **no telemetry**: no analytics, crash reporting, usage reporting, update checks or phone-home, in the app, the image, its dependencies or the build. `tools/check.py` fails the build if a known telemetry package appears in the requirements, if app code names an outside host, or if a workflow loses its opt-outs. What was switched off, and where:

| Source | What was done |
|--------|---------------|
| pip | `--disable-pip-version-check` on every install, so it doesn't ask PyPI for newer pips. Its User-Agent still feeds PyPI's public download statistics at build time; that is PyPI's own server log and can't be switched off. |
| GitHub CLI (`gh`) in the GitHub release workflow | Telemetry is on by default; off through `GH_TELEMETRY=false` and `DO_NOT_TRACK=1` in every workflow. |
| `actions/checkout` on pull requests | Sends a report with no off switch, so workflows that run on pull requests fetch with plain git. |
| Docker CLI, BuildKit | No usage reporting in CI; re-checked at each update. |
| `websocket-client` | No telemetry, no dependencies. |

The smoke test starts the image with **no network at all** and checks that it comes up healthy.

## The container

- Runs as a fixed unprivileged user, `backup` (uid 10001), never root.
- Works with a read-only root filesystem: `/data` and an in-memory `/tmp` are the only writable places.
- Needs no Linux capabilities (`cap_drop: [ALL]`) and can't gain any (`no-new-privileges`).
- Serves nothing and publishes no port; it only connects out.
- Uses **host networking**, so Wake-on-LAN broadcasts reach the LAN. That gives it the primary's network view, which is why it holds no capabilities and listens on nothing.
- The base image and every CI image are pinned by digest, so a build is repeatable from its tag.

## Reporting a problem

For a security problem, use GitHub's **Report a vulnerability** (Security tab of [the repository](https://github.com/soullink9/Docker-TrueNAS_Backup/security)) rather than a public issue. Anything else: [CONTRIBUTING.md](../CONTRIBUTING.md#reporting-a-problem).
