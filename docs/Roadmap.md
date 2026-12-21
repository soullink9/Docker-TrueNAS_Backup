# Roadmap

## Done

| Version | What |
|---------|------|
| 0.1.0 | Scheduled power-on (IPMI or Wake-on-LAN), replication through the TrueNAS API, IPMI shutdown, Home Assistant webhook |
| 0.2.0 | Power methods in any order; shutdown through the backup box's API; the Home Assistant blueprint; GitHub mirror and ghcr.io |
| 0.3.x | Blueprint version in its name; changelog as release notes; Wake-on-LAN guide for the ASRock Rack X570D4U-2L2T |
| 0.4.0 | Scheduled scrubs; pool and SMART health in every report; daily missed-backup check |
| 0.5.0 | All pools scrub at once; interrupted runs resume after a restart |
| 2026.11.30 | Date versions; hardened image (unprivileged, read-only, no capabilities); `_FILE` secrets; pinned builds; shared CI scripts and release checks |
| 2026.12.13 | Matrix notifications, laid out for Element X |
| 2026.12.20 | Replication verified from the snapshots; run history with growth and fill forecast; BMC sensors and event log; UPS-aware postponing; Matrix commands; Home Assistant dashboard sensors |

## Planned

Nothing is scheduled. Ideas are welcome as issues.

## Not planned

- **A web interface.** The container is meant to be quiet; Home Assistant is the interface.
- **Support for TrueNAS CORE, SCALE before 25.10, or Home Assistant before 2026.11.**
- **Running the replication itself** (zfs send/receive from the container). TrueNAS's own replication tasks already do this well.
