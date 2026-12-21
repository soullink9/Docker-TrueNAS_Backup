# Development

## Layout

```
app/
  scheduler.py             container entry point: runs a cycle on BACKUP_SCHEDULE / SCRUB_SCHEDULE
  backup.py                one cycle (backup and/or scrub); also `docker exec ... backup` by hand
  health.py                the backup box's pool and SMART health, for the report
  history.py               the run history in /data and the trends (growth, fill forecast, usual run time)
  verify.py                checks a replication's newest snapshots reached the target
  bmc.py                   the BMC's sensors and event log, from ipmitool's output
  commands.py              Matrix room commands (!status, !backup, !wake ...)
  settings.py              environment variables (with _FILE and quote handling), checked at start
  cronspec.py              the cron-syntax schedule parser
  power.py                 power on/off: IPMI, Wake-on-LAN, the backup box's API
  truenas_api.py           TrueNAS JSON-RPC 2.0 WebSocket client
  notify.py                Home Assistant webhook and Matrix messages
  healthcheck.py           Docker health check
homeassistant/             the Home Assistant blueprint (imported by URL), the sensors package
                           (truenas-backup-sensors.yaml) and the blueprint's icon:
                           icon.svg (source), icon.png 256 px, icon@2x.png 512 px
tests/                     unit tests (standard library unittest) and the release-script tests
scripts/                   image and release helpers shared by every workflow
tools/check.py             offline checks; tools/git-hooks/commit-msg
.gitea/workflows/          test.yml, release.yml (Gitea, the main copy)
.github/workflows/         ci.yml, release.yml (the GitHub mirror)
docs/assets/icon.svg       the logo (source); icon.png is the 512 px render
VERSION                    the version
```

The only Python package is `websocket-client` (exact pin in `requirements.txt`); `ipmitool` and `tzdata` come from Alpine. Everything else, including every script and check, is the Python standard library.

## Running it while developing

```sh
uv venv -p 3.15 .venv && uv pip install -p .venv -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v        # the unit tests
docker compose up -d --build                             # with build: . in docker-compose.yml
```

`.venv/` stays out of git. A real run needs real boxes; `backup --no-shutdown` and `backup --test-notify` are the safe first steps ([Getting Started](Getting-Started.md#6-test-before-the-first-scheduled-run)).

## Checks

The commands, and what each covers, are in [CONTRIBUTING.md](../CONTRIBUTING.md#checking-a-change); the test suites are described in [tests/README.md](../tests/README.md).

## What must stay in step

| These | Must agree | Checked by |
|-------|------------|------------|
| `VERSION` and the newest `CHANGELOG.md` heading | the same date version | `tools/check.py`, `release_notes.py` |
| A release tag and the code | `v` + the version | `release_notes.py` (refuses to publish) |
| `PLATFORM` in `build_image.sh` and `check_image.py` | the same platform | `tools/check.py` |
| The Dockerfile's Python and the CI check jobs' Python image | the same version | `tools/check.py` |
| The blueprint's name and description | the same version | `tools/check.py` |
| `requirements.txt`, apk packages, images, actions | on the approved list in `tools/check.py` | `tools/check.py` |
| The image's uid (10001), user and `/data` | Dockerfile, `check_image.py`, `smoke_test.py`, docs | `check_image.py`, smoke test |
| Settings | `app/settings.py`, `.env.example`, [Configuration](Configuration.md) | review |
| `.dockerignore` and the folders in the repo | every folder the image doesn't need is left out | `tools/check.py` (the main ones), review |
