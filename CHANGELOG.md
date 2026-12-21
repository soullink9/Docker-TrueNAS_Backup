# Changelog

Everything in this repository shares one version. Newest first. Versions are release dates, `YYYY.M.D` (US Eastern
time, no leading zeros), with a fourth number from `.2` for another release on the same day. Each release is a
heading `## <version>`; changes not released yet collect under `## Unreleased`. Releases before 2026.11.30 used
`MAJOR.MINOR.PATCH` and keep their old headings.

## 2026.12.20

### Added

- **Checks that the copy landed.** After each replication task, the newest snapshot each source dataset had before
  the run must be on the backup box (found through `pool.snapshot.query` on both boxes, names only). If it isn't, the
  task counts as failed and is retried, even though TrueNAS said it finished. The report says "Replication
  succeeded and was verified on N datasets". Pull tasks, name-regex tasks and schedule-matching tasks can't be
  checked this way and get a "Not verified" line instead. On by default; `VERIFY_REPLICATION=false` turns it off.
  How it works: [Services](docs/Services.md#checking-that-the-copy-landed).
- **Trends.** Every finished run is kept in `/data/history.json` (the last 150). Each pool's report line now shows how
  much it grew since the last run and, with three runs over two weeks, when it will be full at that rate;
  `FULL_WARN_WEEKS` (default 12, `0` off) warns ahead of time. A run that takes more than twice its usual time says
  so. TrueNAS 25.10 has no SMART API to read attributes from, so SMART stays as TrueNAS's own alerts.
- **BMC hardware check.** With IPMI, each run reads the BMC's sensors (a line with the count and the hottest one; a
  warning for any out of range) and the new System Event Log entries since the last run (warnings, leaving out the
  power and boot events a run causes itself). `IPMI_SENSORS=false` turns it off.
- **UPS awareness.** While the primary's UPS is on battery (its `UPSOnBattery` or `UPSBatteryLow` alert), a run
  doesn't start: you get one "postponed" warning, it is tried again every 30 minutes quietly, and it is skipped with
  an alert after 12 hours. A run already under way carries on. `UPS_CHECK=false` turns it off.
- **Matrix commands.** With `MATRIX_COMMAND_USERS` set, the people named can type `!status`, `!backup`, `!scrub`,
  `!wake [hours]` (power the backup box on, 2 hours by default) and `!shutdown` in the room. The container reads the
  room with a long-poll `/sync`, so it still publishes no port. Commands sent before it started are skipped. See
  [Matrix](docs/Matrix.md#commands).
- **Home Assistant dashboard sensors.** `homeassistant/truenas-backup-sensors.yaml` is a package of template sensors:
  last result, last success, run time, verified datasets, pool use and days until full. The webhook body gains a
  `details` object with those figures, and the blueprint (now **v2026.12.20**) passes every result on as a
  `truenas_backup_result` event for them. Re-import the blueprint to use the sensors; nothing else changes in it. See
  [Home Assistant](docs/Home-Assistant.md#dashboard-sensors).

## 2026.12.13

### Added

- **Matrix notifications.** Set `MATRIX_HOMESERVER_URL`, `MATRIX_ACCESS_TOKEN` and `MATRIX_ROOM_ID` and a bot account
  posts each run's result to a room on your homeserver, alongside Home Assistant or instead of it. Messages are laid
  out for Element X: an emoji status line, which boxes, then short bullet lists with bold labels for warnings and
  each pool's health, plus a plain-text version for the notification. Success is posted as a quiet notice; failures,
  warnings and tests push to your phone. `--test-notify` tests both channels. Setup, including the bot account,
  its token and an unencrypted room: [Matrix](docs/Matrix.md). Optional; nothing changes until it is set.
- Notifications stop retrying after a refusal (wrong token, bot not in the room, a 4xx answer other than 429), since
  a retry can't fix it.

## 2026.12.12

### Dependencies

Pinned dependencies updated to their latest releases. Nothing else changed.

- Base image `python` 3.15.2-alpine3.24 -> 3.15.3-alpine3.25 (Python 3.15.3 on Alpine 3.25; `ipmitool` and `tzdata`
  now come from Alpine 3.25).
- CI check image `python` 3.15.2-trixie -> 3.15.3-trixie.
- Gitea image jobs `docker` 29.10.1-cli -> 29.10.2-cli.
- `actions/checkout` v6.1.0 -> v7.0.1 in the GitHub release workflow. v7's one breaking change (no fork pull
  request checkouts on `pull_request_target` and `workflow_run`) doesn't apply: the workflow runs only on tag pushes
  and Run workflow.
- `websocket-client` stays at 1.9.2, already the latest.

## 2026.12.5.2

### Fixed

- **GitHub CI's checks job failed at "Fetch the code"** with git's "detected dubious ownership": in a job container
  the workspace belongs to the runner's user. Every plain-git fetch, on GitHub and Gitea, now marks the workspace as
  a safe directory first, and `tools/check.py` fails a workflow whose fetch doesn't.

## 2026.12.5

### Repository

- The Gitea workflows read the registry token from the Actions secret `REGISTRY_TOKEN` again (2026.11.30 had renamed
  it to `RELEASE_TOKEN`), so a runner already set up with `REGISTRY_TOKEN` publishes without changes. It is still a
  personal access token with package and repository Read and Write. `tools/check.py` now checks the name.

## 2026.11.30

The repository now follows the house rules for Docker images: date versions, a hardened image, pinned builds and
shared, tested CI scripts. What the container does is unchanged.

- **Breaking:** the container now runs as an unprivileged user (uid 10001) and keeps its run journal in `/data`
  instead of `/var/lib/truenas-backup`. Replace the `volumes:` line with `- data:/data` and the `state:` volume with
  `data:` as in the new [`docker-compose.yml`](docker-compose.yml) (renamed from `compose.example.yaml`), then
  `docker compose up -d`. The old `state` volume only ever held the journal of an interrupted run and can be removed
  (`docker volume rm <project>_state`). A bind-mounted folder needs `chown 10001` first.
- **Breaking:** versions are now release dates. A compose file pinned to an old `:0.x.y` tag stays there until you
  change it; `:latest` and `:2026.11.30` carry this release.
- **Breaking (Gitea runner):** the Gitea workflows read the registry token from the Actions secret `RELEASE_TOKEN`
  (was `REGISTRY_TOKEN`): a personal access token with package and repository Read and Write. The `DOCKER_HOST`
  variable is gone; the image jobs use the runner's Docker socket (see CONTRIBUTING.md, "Runner setup").

### Added

- **Secrets from files.** Every setting also works as `<NAME>_FILE`, read from that file (Docker secrets).
- **Forgiving quotes.** Values are trimmed and lose one pair of matching outer quotes, so a password typed with
  quotes in Portainer, Dockge or compose's `environment:` list works.
- `LOG_LEVEL` is checked (`debug`, `info`, `warning`, `error`) and `DATA_DIR` sets the writable folder.
- New docs: [Getting Started](docs/Getting-Started.md) and [Configuration](docs/Configuration.md) (replacing
  `setup.md`), [Security and Privacy](docs/Security-and-Privacy.md), [Services](docs/Services.md),
  [Roadmap](docs/Roadmap.md), [ARCHITECTURE.md](ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), an MIT
  [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Security

- The example compose file runs the container with a read-only root filesystem, `/tmp` in memory, every Linux
  capability dropped and `no-new-privileges`. The smoke test starts it the same way, with no network at all.
- The image's `source` label links it to the GitHub repository; nothing secret is baked into it (checked on every
  build).

### Build

- Base image pinned by digest: `python:3.15.2-alpine3.24`. `websocket-client` pinned to exactly `1.9.2`.
- pip runs with `--disable-pip-version-check`. The unit tests run in the `app-checks` stage
  (`docker build --target app-checks .`), not in the published image's build.

### Repository

- Four workflows replace the two `build.yml` files: Gitea `test.yml` and `release.yml` (no actions, bash, the
  runner's Docker socket, job images pinned by digest) and GitHub `ci.yml` and `release.yml` (actions pinned by commit
  SHA, plain git on pull requests, job-level permissions). A release is now started by pushing its tag; every push to
  `main` that passes publishes `:latest` and `:sha-<commit>`, including doc-only pushes (rebuilt from unchanged code).
- Every image step is one shared script: `build_image.sh`, `check_image.py`, `run_smoke_test.sh` with
  `smoke_test.py`, `push_image.sh`, `check_runner_docker.sh`, `publish_gitea_release.py` and `release_notes.py`,
  tested by `tests/test_release.py` against a fake Gitea.
- Each release publishes `truenas-backup-<version>.tar.gz` for `docker load` without a registry.
- `tools/check.py` enforces the version rules, pins, the approved dependency list, no telemetry (`GH_TELEMETRY` and
  `DO_NOT_TRACK` in every workflow), workflow rules, the compose hardening and the docs layout;
  `tools/git-hooks/commit-msg` checks commit messages.
- `CLAUDE.md` carries the rules for AI assistants; docs pages are named `Title-Case.md`.

## [0.5.0] - 2026-11-29

### Changed

- **All pools scrub at the same time** instead of one after another, so a scrub run takes about as long as the biggest pool. A scrub that finds errors on one pool no longer hides the others' results.
- Scrubs are followed through each pool's own scan state rather than the middleware job, so a scrub survives the backup box rebooting (ZFS resumes it at boot). The container waits up to `BOOT_TIMEOUT` (at least 5 minutes) for an unreachable TrueNAS API to come back, for replications too, instead of giving up after 10 failed checks.
- `SCRUB_TIMEOUT` defaults to 48 h (was 24 h), for large pools.

### Added

- **Resuming interrupted runs.** The run in progress is kept in a journal on a new `state` volume (`/var/lib/truenas-backup`; add it from `compose.example.yaml`). If the primary or the container restarts mid-run, the run is resumed at start-up: replication runs again, a scrub still going is followed rather than restarted, one that finished meanwhile is reported, and the backup box is powered off as the original run would have. After three resumes in a row the run is dropped with an alert. See [Interruptions](docs/setup.md#interruptions).

## [0.4.0] - 2026-11-28

### Added

- **Scheduled scrubs.** `SCRUB_SCHEDULE` (cron syntax, off by default) powers the backup box on to scrub its pools on its own schedule, e.g. monthly while backups run weekly. When a backup is due at the same time, both run in one power-on, backup first; a scrub that comes due during a backup waits for it. A scrub that finds errors is a failure alert. A scrub resumed after a reboot is followed instead of restarted. `SCRUB_TIMEOUT` (24 h) leaves the box on under a long scrub. `docker exec truenas-backup backup --scrub` / `--scrub-only` run one by hand. Needs the backup box's API.
- **Disk health in every report.** After each backup or scrub, the report lists each backup-box pool's state, used and free space and disk read/write/checksum errors, and the SMART problems TrueNAS has raised. An unhealthy pool, disk errors, a SMART alert or a pool fuller than `SPACE_WARN_PERCENT` (80 by default, `0` = off) makes the result a warning. `BACKUP_POOLS` limits scrubs and the report to some pools. Needs the backup box's API.
- The webhook payload has `backed_up`: `true` when every replication finished, even if the run ends in a warning.

### Changed

- **Missed-backup alert** (Home Assistant blueprint **v0.4.0**, renamed to "TrueNAS backup alerts"): it now checks every day and alerts when no backup has succeeded for a number of days you set (8 by default), instead of checking on set weekdays against a number of hours. It counts completed backups (`backed_up`), so a health warning no longer looks like a missed backup. After re-importing, check the automation's **Alert after** and **Check daily at** fields, and update the container at the same time.
- Result titles say what ran ("TrueNAS backup succeeded", "TrueNAS scrub failed", "TrueNAS backup and scrub needs a look"), and messages end with how long the run took.

## [0.3.4] - 2026-11-26

### Fixed

- Docs: [Wake-on-LAN on an ASRock Rack X570D4U-2L2T](docs/wake-on-lan-x570d4u-2l2t.md) said to use an i210 1GbE port. Per ASRock's manual only the 10GbE ports (LAN3/LAN4, Intel X550) wake the board from off, so it now says to use those. The BIOS settings now match the manual's names and menu paths (PCIE Devices Power On, Onboard X550 LAN1/LAN2, Restore AC Power Loss; this board has no Deep S5 or ErP setting). Added the switch-port link-speed gotcha, a Shutdown init script and a step-by-step troubleshooting list. Docs only: the image is not rebuilt.

## [0.3.3] - 2026-11-26

### Added

- Docs: [Wake-on-LAN on an ASRock Rack X570D4U-2L2T](docs/wake-on-lan-x570d4u-2l2t.md). The BIOS settings, why to use an i210 1GbE port rather than the 10GbE X550 ports, finding the interface and MAC, keeping Wake-on-LAN on in TrueNAS 25.10 with an init script, testing it, and how it fits with IPMI in `POWER_ON_ORDER`. Docs only: the image is not rebuilt.

## [0.3.2] - 2026-11-25

### Changed

- Updated dependencies to their latest versions:
  - Base image `python:3.13-alpine` -> `python:3.15-alpine` (Python 3.15, Alpine 3.24).
  - `websocket-client` now requires 1.9.2 or newer (still below 2).
  - `actions/checkout` v4 -> v6 in the Gitea and GitHub workflows.
  - Gitea workflow: Docker CLI 27.5.1 -> 29.10.1, buildx 0.19.3 -> 0.39.1.

## [0.3.1] - 2026-11-25

### Added

- This changelog. Each release's notes on Gitea and GitHub now come from its section here.

### Changed

- Pushes that only change docs, the Home Assistant blueprint or the examples no longer rebuild the image. A new version without image changes is released by tagging the existing image with it.

## [0.3.0] - 2026-11-25

### Added

- The Home Assistant blueprint shows its version in its name (now **v0.3.0**), so you can see when there is an update to re-import.

## [0.2.0] - 2026-11-24

### Added

- Power control is configurable: `POWER_ON_ORDER` (default `ipmi,wol`) and `POWER_OFF_ORDER` (default `api,ipmi`). IPMI is optional; the container uses whichever methods are set up and tries the next one if a method fails.
- Shutdown through the backup box's own TrueNAS API (`BACKUP_TRUENAS_URL`, `BACKUP_TRUENAS_API_KEY`), so a box without IPMI can be shut down cleanly.
- Home Assistant blueprint, replacing the two automations: pick the phone in the UI, record successes, and get warned about missed runs. The README has an Import Blueprint button.
- GitHub workflow: when the repo is mirrored to GitHub, it publishes to ghcr.io and creates the release.

### Changed

- The compose example pulls from ghcr.io by default; `TRUENAS_BACKUP_IMAGE` in `.env` switches it to Gitea. One `.env` holds both the image and the container's settings.
- Supports TrueNAS SCALE 25.10 or later and Home Assistant 2026.11 or later only. `IPMI_INTERFACE` is gone (always `lanplus`).

### Fixed

- GitHub builds and releases a new `VERSION` even when the newest mirrored commit only touches docs.

## [0.1.0] - 2026-11-24

### Added

- First release. A container on the primary TrueNAS that, on a cron schedule (`BACKUP_SCHEDULE`, Mondays at 1:00 AM by default), powers the backup box on over IPMI or Wake-on-LAN, runs the replication tasks through the TrueNAS API, shuts the box down with an IPMI soft power-off, and reports to a Home Assistant webhook.
- Gitea workflow that tests, builds and publishes the image and creates the release.
