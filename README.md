# Disclosure

> This project was primarily created for personal use and for my family. While I may provide updates, they are not
> guaranteed. However, if you've stumbled upon this and find it interesting, feel free to download and use it. I
> had a great time building this and hope you enjoy it.
>
> Note: Built with the assistance of Claude.ai. I'm putting it here now so you don't have to hunt for it below.

<p align="center"><img src="docs/assets/icon.png" width="160" alt="TrueNAS Backup's logo"></p>

# TrueNAS Backup: a backup TrueNAS that wakes, copies and sleeps on its own

One small container on your **primary** TrueNAS looks after a **backup** TrueNAS that is normally switched off. On a schedule it powers the backup box on, runs your existing replication tasks, checks the box's disks, shuts it down again and tells Home Assistant and/or a Matrix room how it went. It is a single container that publishes no port.

- **Hands-off weekly backups.** Mondays at 1:00 AM by default (cron syntax): power on, replicate, power off.
- **Your choice of power control.** IPMI and/or Wake-on-LAN to power on, the backup box's own API and/or IPMI to shut down, tried in the order you set.
- **Scheduled scrubs.** On their own schedule (say monthly), all pools at once, sharing the power-on when a backup is due too.
- **Checks the copy really landed.** After each replication it looks for the newest snapshot of every source dataset on the backup box, so a task that "succeeded" without sending is caught and retried.
- **Disk and hardware health in every report.** Pool states, free space with a low-space warning, disk errors, SMART problems, and with IPMI the BMC's sensors and new hardware events.
- **Trends, not just a snapshot.** How much each pool grew since the last run, when it will be full at that rate (with an early warning), and a note when a run took far longer than usual.
- **Power-cut aware.** A run waits while the primary's UPS is on battery and tries again when the power is back.
- **Survives interruptions.** A run cut off by a reboot of the primary resumes when the container starts again.
- **Alerts on your phone.** A Home Assistant blueprint you import by URL pushes failures and warnings, and alerts you when no backup has succeeded for a number of days. Instead or as well, a bot posts each result to a room on your Matrix homeserver, laid out for Element X.
- **Commands from your phone.** In that Matrix room, `!status`, `!backup`, `!scrub`, `!wake 3` (power the backup box on for three hours) and `!shutdown`.
- **Dashboard sensors.** A Home Assistant package adds sensors for the last result, last success, run time, pool use and when the pools will be full.
- **Nothing leaves your network.** It only talks to your two TrueNAS boxes, the BMC, Home Assistant and your Matrix homeserver. No telemetry, ever.
- **Locked down.** Runs as an unprivileged user on a read-only filesystem with no Linux capabilities.

## What's in this repository

| Folder | What it is |
|--------|------------|
| `app/` | The container's Python code: scheduler, backup cycle, power control, TrueNAS API client, health report, notifications |
| `homeassistant/` | The Home Assistant blueprint for alerts, and a package of dashboard sensors |
| `docs/` | Every page of documentation |
| `tests/` | Unit tests and the release-script tests |
| `scripts/`, `tools/` | Image, release and check scripts shared by every workflow |
| `.gitea/`, `.github/` | CI and release workflows for Gitea (the main copy) and GitHub (the mirror) |
| `Dockerfile`, `docker-compose.yml` | The image, and an example compose file to run it |

## Get started

Step by step: [docs/Getting-Started.md](docs/Getting-Started.md).

1. **Prepare the backup box:** IPMI and/or Wake-on-LAN, and an API key on it for shutdown, scrubs and health.
2. **Prepare the primary:** stop the replication task's own schedule and create an API key.
3. **Settings in `.env`:** copy [`.env.example`](.env.example) to `.env` next to [`docker-compose.yml`](docker-compose.yml) and fill it in.
4. **Start it:** `docker compose up -d` on the primary, or paste the compose file into TrueNAS Apps (Install via YAML). It uses host networking, publishes no port, and pulls from `ghcr.io` (sign in first only if you use a private copy).
5. **Alerts:** import the blueprint into Home Assistant 2026.11 or later:

   [![Open your Home Assistant instance and show the blueprint import dialog with this blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fsoullink9%2FDocker-TrueNAS_Backup%2Fblob%2Fmain%2Fhomeassistant%2Ftruenas-backup.yaml)

Supported: TrueNAS SCALE 25.10 or later on both boxes, Home Assistant 2026.11 or later.

## Documentation

Start with [ARCHITECTURE.md](ARCHITECTURE.md) for how the parts fit together.

| Area | Pages |
|------|-------|
| Using it | [Getting Started](docs/Getting-Started.md), [Configuration](docs/Configuration.md), [Home Assistant](docs/Home-Assistant.md), [Matrix](docs/Matrix.md), [Wake-on-LAN on an ASRock Rack X570D4U-2L2T](docs/Wake-on-LAN-X570D4U-2L2T.md) |
| How it works | [Services](docs/Services.md), [Security and Privacy](docs/Security-and-Privacy.md) |
| The project | [Roadmap](docs/Roadmap.md), [Development](docs/Development.md), [Changelog](CHANGELOG.md), [Contributing](CONTRIBUTING.md) |

## Privacy

The container contacts only what you configure: the primary's TrueNAS API (normally on `127.0.0.1`), the backup box's API and SSH port, its BMC, your LAN's Wake-on-LAN broadcast, your Home Assistant webhook and your Matrix homeserver. API keys, the IPMI password and the Matrix token come from `.env` or `_FILE` secrets and stay in the container's process; they are never logged or stored. All it stores, in its `/data` volume, is the journal of the run in progress, a history of past runs (times, results, pool sizes) and when a Matrix `!wake` ends. There is no telemetry of any kind. Details: [Security and Privacy](docs/Security-and-Privacy.md).

## Contributing

Issues and suggestions are welcome. This is a personal project, so updates aren't guaranteed. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Credits

It talks to [TrueNAS SCALE](https://www.truenas.com/) (iXsystems), BMCs over [IPMI](https://github.com/ipmitool/ipmitool) [Home Assistant](https://www.home-assistant.io/) and [Matrix](https://matrix.org/), and isn't affiliated with any of them.

It is built on:

- [Python](https://www.python.org/) (PSF-2.0), in the official `python` Alpine image
- [websocket-client](https://github.com/websocket-client/websocket-client) (Apache-2.0)
- [ipmitool](https://github.com/ipmitool/ipmitool) (BSD-3-Clause) and [tzdata](https://www.iana.org/time-zones) (public domain), from [Alpine Linux](https://alpinelinux.org/)

The logo was made for this project. No code was copied from another project; everything was written for this one, with help from Claude, Anthropic's AI model.

## License

MIT: use, change and share it freely, keeping the copyright notice; it comes with no warranty. Third-party material keeps its own licence ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
