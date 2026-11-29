# Setup

Everything runs on the **primary** TrueNAS. Supported: TrueNAS SCALE **25.10** or later on both boxes, and Home Assistant **2026.11** or later.

## How the backup box is switched on and off

Every method is optional. Set up the ones your backup box has; the container uses whichever are configured, in the order you choose.

| Step | Methods | Default order | Needs |
|------|---------|---------------|-------|
| Power on | `ipmi`, `wol` | `POWER_ON_ORDER=ipmi,wol` | At least one |
| Shut down | `api`, `ipmi` | `POWER_OFF_ORDER=api,ipmi` | At least one |

- **`ipmi`**: the backup box's BMC. Powers on, and shuts down with a soft power-off (a power-button press, which TrueNAS answers with a clean shutdown). It is also the only method that can confirm the box is really powered off.
- **`wol`**: Wake-on-LAN. Power-on only.
- **`api`**: the backup box's **own** TrueNAS API (`system.shutdown`), with a separate API key created on the backup box. Shutdown only, and the cleanest one: it is a normal TrueNAS shutdown with the reason in its log.

If the first method fails, the next one is tried. To leave a configured method out, drop it from the order. Without IPMI, "off" means the box stopped answering on `CHECK_PORT`.

A common setup without IPMI is Wake-on-LAN to power on and the backup box's API to shut down.

## 1. Prepare the backup box

### IPMI (optional)

1. **Give the BMC a fixed IP.** This is the IPMI address, not the TrueNAS address. Set it in the BMC web UI or the BIOS.
2. **Add a BMC user for the container**, such as `backupctl`, with **Operator** privilege (it can switch power but not change the BMC). Make sure "IPMI over LAN" is on.
3. **Test it from the primary** (System > Shell):

   ```
   ipmitool -I lanplus -H <BMC-IP> -U backupctl -P '<password>' chassis power status
   ```

   It should print `Chassis Power is off` or `on`. If it times out, check the BMC cable and that UDP port 623 is open between the boxes.

### Wake-on-LAN (optional)

4. WOL must be on in the BIOS. Linux can switch it off on the card, so on the backup box add System > Advanced Settings > Init/Shutdown Scripts: type Command, When Post Init, `ethtool -s <interface> wol g` (e.g. `eno1`). Note that port's MAC for `WOL_MAC`. Step-by-step for an ASRock Rack X570D4U-2L2T, including the BIOS settings and which port to use: [Wake-on-LAN on the X570D4U-2L2T](wake-on-lan-x570d4u-2l2t.md).

### Backup box API key (recommended: shutdown, scrubs and health)

5. In the **backup box's** web UI: user menu (top right) > **API Keys** > **Add**, for the admin user. Copy the key into `BACKUP_TRUENAS_API_KEY` and set `BACKUP_TRUENAS_URL` to `wss://<backup-box-IP>/api/current`. As with the primary, keep it on `wss://`: TrueNAS revokes a key sent over plain `ws://`.

   Besides the `api` shutdown, this key lets the container scrub the backup box's pools and put their health in every report (below). Without it, neither happens.

### Scrubs and disk health

6. **Let the container scrub.** The box is only on while the container needs it, so a scrub task scheduled on the box itself would rarely find it on. Set `SCRUB_SCHEDULE` instead (e.g. `0 1 1 * *`, the 1st of every month at 1:00 AM): the container powers the box on, scrubs **all its pools at the same time** (so the run takes about as long as the biggest pool), reports what each found and powers it off again. If a backup is due at the same time, both happen in one power-on, backup first. A scrub that comes due while a backup is running waits for it to finish. If the box has its own scrub task under Data Protection, you can turn it off. A scrub already running when the container looks (for example one ZFS resumed at boot) is followed, never started over. Interruptions are covered below.
7. **Health in every report.** After each backup or scrub, the report lists each pool's state, used space and free space, any read/write/checksum errors on its disks, and SMART problems. TrueNAS 25.10 reads every disk's SMART data on its own and raises an alert when one looks bad (a failed self-test, uncorrectable errors); the report lists those alerts. A pool that is not healthy, is fuller than `SPACE_WARN_PERCENT` or has disk errors, or any SMART alert, turns the result into a **warning**. A scrub that found errors is a **failure**.

## 2. Change the replication task on the primary

The container starts the replication, so the task must stop running on its own schedule (it would fail whenever the backup box is off).

1. **Data Protection > Replication Tasks**, edit the task, switch to **Advanced**.
2. Under **Schedule**, clear **Run Automatically** and leave **Schedule** unchecked.
3. Turn on **Save Pending Snapshots**, so the primary keeps snapshots the backup box hasn't received yet.
4. Give the **periodic snapshot task** that feeds it a lifetime of at least **3 weeks**. If the newest snapshot on the backup box is gone from the primary, replication has to start over.
5. Note the task's exact **Name** for `REPLICATION_TASKS`.

## 3. Create an API key on the primary (required)

The container uses the primary's own API to start the replication and follow its job.

1. In the primary's web UI: user menu (top right) > **API Keys** > **Add**. Name it `truenas-backup`, pick the admin user (it needs to run replication tasks and read jobs), and copy the key: it is shown once.
2. Put it in `TRUENAS_API_KEY`.

Keep `TRUENAS_URL` on **`wss://`**. TrueNAS revokes an API key that is sent over plain `ws://`. Its certificate is self-signed by default, which is why `TRUENAS_VERIFY_TLS` defaults to `false`; set it to `true` if the primary has a trusted certificate for the name in the URL. With host networking (below) the container reaches the primary at `wss://127.0.0.1/api/current`; if the web UI listens on another port, add it (`wss://127.0.0.1:8443/api/current`).

## 4. Add the app

On TrueNAS: **Apps > Discover Apps > Custom App > Install via YAML** (or any compose project). Full example: [`compose.example.yaml`](../compose.example.yaml).

```yaml
services:
  truenas-backup:
    image: ${TRUENAS_BACKUP_IMAGE:-ghcr.io/soullink9/docker-truenas_backup:latest}
    container_name: truenas-backup
    restart: unless-stopped
    network_mode: host
    env_file: .env
    volumes:
      - state:/var/lib/truenas-backup   # the run in progress, to resume after a restart
    environment:
      TZ: America/New_York
      BACKUP_SCHEDULE: "0 1 * * mon"
      SCRUB_SCHEDULE: "0 1 1 * *"     # optional; needs the backup box's API

volumes:
  state:
```

- **One `.env` file**: copy [`.env.example`](../.env.example) to `.env` next to the compose file, fill it in, and make it readable by root only (`chmod 600`): it holds the API keys and the IPMI password. Compose reads it for the image name, and `env_file` passes it to the container as its settings.
- **Image**: by default it pulls `ghcr.io/soullink9/docker-truenas_backup` from GitHub. To pull from your own Gitea, uncomment `TRUENAS_BACKUP_IMAGE` at the top of `.env`.
- **TrueNAS Apps screen** (Install via YAML): there is no project folder, so put `.env` on a pool dataset, set `env_file` to its absolute path (e.g. `/mnt/tank/apps/truenas-backup/.env`), and for Gitea edit the `image:` line directly.
- **`network_mode: host`** is needed: Wake-on-LAN broadcasts must reach the LAN, and the API is reached at `127.0.0.1`.
- **Private registry**: if the Gitea (or GitHub) package is private, add the registry with a token that has `read:package` under **Apps > Configuration > Manage Container Images / Docker Registries**, or run `docker login <your-gitea-host>` on the primary.

## 5. Settings

| Variable | Default | Notes |
|----------|---------|-------|
| `TZ` | UTC | Your time zone, e.g. `America/New_York`. The schedule uses it. |
| `BACKUP_SCHEDULE` | `0 1 * * mon` | When to run, cron syntax: minute hour day month weekday. `0 2 * * sat` = Saturdays at 2:00 AM; `0 1 * * mon,thu` = twice a week. |
| `SCRUB_SCHEDULE` | empty (off) | When to scrub the backup box's pools, cron syntax, on its own schedule. `0 1 1 * *` = the 1st of every month at 1:00 AM. Needs the backup box's API. |
| `RUN_ON_START` | `false` | `true` also runs a backup right after the container starts. |
| `BACKUP_HOST` | (required) | The backup box's TrueNAS IP, the one the replication's SSH connection uses. |
| `BACKUP_NAME` | `BACKUP_HOST` | Friendly name in notifications. |
| `CHECK_PORT` | `22` | The port that answers once the box has booted. |
| `POWER_ON_ORDER` | `ipmi,wol` | Power-on methods to try, in order. Unconfigured ones are skipped. |
| `POWER_OFF_ORDER` | `api,ipmi` | Shutdown methods to try, in order. Unconfigured ones are skipped. |
| `IPMI_HOST`, `IPMI_USER`, `IPMI_PASSWORD` | empty | Optional. The BMC's IP and the Operator user; all three or none. |
| `WOL_MAC`, `WOL_BROADCAST` | empty, `255.255.255.255` | Optional Wake-on-LAN. Use your LAN's broadcast, e.g. `192.168.1.255`. |
| `BACKUP_TRUENAS_URL`, `BACKUP_TRUENAS_API_KEY` | empty | Optional. The backup box's own API, for `api` shutdown: `wss://<backup-box-IP>/api/current` and a key made on the backup box. Both or neither. |
| `BACKUP_TRUENAS_VERIFY_TLS` | `false` | `true` only if the backup box has a trusted certificate. |
| `TRUENAS_URL` | (required) | The primary's API, e.g. `wss://127.0.0.1/api/current`. |
| `TRUENAS_API_KEY` | (required) | From step 3. |
| `TRUENAS_VERIFY_TLS` | `false` | `true` only with a trusted certificate. |
| `REPLICATION_TASKS` | (required) | Task names, exactly as shown in TrueNAS, comma-separated. Run in order. |
| `REPLICATION_RETRIES` | `1` | Retries for a failed task. |
| `RETRY_WAIT` | `300` | Seconds between tries. |
| `REPLICATION_TIMEOUT` | `43200` | Seconds (12 h) before a task still running counts as failed. It is never stopped, and the box is never powered off under it. |
| `SCRUB_TIMEOUT` | `172800` | Seconds (48 h) before a scrub still running counts as failed. All pools scrub at once, so it is about the biggest pool. As with replication, the box is left on under it. |
| `BACKUP_POOLS` | empty (all) | Pools on the backup box to scrub and report on, comma-separated. Empty means every pool. |
| `SPACE_WARN_PERCENT` | `80` | Warn when a backup-box pool is at least this full. `0` turns it off. |
| `BOOT_TIMEOUT` | `900` | Seconds to wait for the box to answer after power-on. |
| `SETTLE_SECONDS` | `120` | Extra wait after it answers, so every TrueNAS service is up. |
| `SHUTDOWN_TIMEOUT` | `900` | Seconds to wait for the box to be off (IPMI power status, else no longer answering). |
| `SHUTDOWN_ON_FAILURE` | `false` | `true` powers the box off even after a failed replication. `false` leaves it on so you can look. |
| `SHUTDOWN_IF_ALREADY_ON` | `false` | `true` powers the box off at the end even if it was already on when the run started (someone may be using it). |
| `HA_WEBHOOK_URL` | empty | The Home Assistant webhook. See [Home Assistant](home-assistant.md). |
| `HA_VERIFY_TLS` | `true` | `false` only for HTTPS with a self-signed certificate. |
| `LOG_LEVEL` | `INFO` | `DEBUG` for more detail. |

If a setting is missing or wrong, the log lists every problem at start, no backup is scheduled, and the container shows as **unhealthy**. Fix `.env` and recreate the container.

## 6. Test before the first scheduled run

With the backup box off:

```
docker exec truenas-backup backup --test-notify    # a test alert on your phone
docker exec truenas-backup backup --no-shutdown    # power on + replicate, box left on
docker logs -f truenas-backup                      # follow it (second shell)
docker exec truenas-backup backup                  # the full cycle, as the schedule runs it
docker exec truenas-backup backup --scrub-only     # power on, scrub, power off
docker exec truenas-backup backup --scrub          # backup, then scrub, in one power-on
```

Then check that the replication task in Data Protection shows FINISHED with today's time, and that the backup box shut down cleanly. To test an alert, set `REPLICATION_TASKS` to a name that doesn't exist, recreate the container, run `backup`, and put the real name back.

Only one run happens at a time: a manual run while a scheduled one is going (or the other way round) is skipped.

## Interruptions

A scrub of a 20 TB pool runs for many hours, so a restart in the middle is likely sooner or later. Each case is handled:

| What happens mid-run | What the container does |
|----------------------|-------------------------|
| **The primary reboots** (or the container restarts, or is updated) | The run is written down in a journal on the `state` volume. At start-up the container finds it and resumes the run: replication runs again (it only sends what is missing), a scrub still going on the backup box is followed, a scrub that finished meanwhile is reported, and the box is powered off as the original run would have (left on if it was already on before). The report starts with "Resumed the run started ...". The scrub itself never stopped: it runs on the backup box. |
| **The backup box reboots** | ZFS carries the scrub on at boot. The container waits up to `BOOT_TIMEOUT` (at least 5 minutes) for the box's API to answer again, then keeps following the scrub. |
| **The backup box loses power** | The API stays silent past `BOOT_TIMEOUT`: the run fails with "lost contact", the box is left as it is, and you get an alert. The scrub resumes when the box is next powered on, and the next scheduled scrub follows it. |
| **The primary is off when a run is due** | That run is missed (it is not made up later). The missed-backup alert in Home Assistant catches a missed backup; the next scrub runs on its next date. |

If a resumed run is cut off again three times in a row, it is dropped and you get a "TrueNAS backup interrupted" alert, so a fault can't loop forever.

Keep the `state` volume from [`compose.example.yaml`](../compose.example.yaml). Without it, the journal still survives a reboot of the primary, but not an update that recreates the container.

## Health and status

The container is **healthy** when the scheduler is running and the settings are valid. A failed backup does not make it unhealthy: that is what the Home Assistant alert is for. The next backup and scrub times and the last result:

```
docker exec truenas-backup python /opt/truenas-backup/healthcheck.py --status
```

## When something goes wrong

| Alert says | What the container did | Check |
|------------|------------------------|-------|
| Could not power on (ipmi, wol failed) | Stopped; the box stays off | The methods it names: BMC IP, user and password (the `ipmitool` test in step 1), or the WOL MAC and broadcast |
| Did not come up on port 22 | Stopped; the box may be on | The BMC console: a stuck boot, a failed disk, a changed IP. Raise `BOOT_TIMEOUT` if it just boots slowly |
| Replication failed (FAILED: ...) | Retried, then left the box on | The error, and the task in Data Protection. Missing snapshots and SSH keys are the usual causes |
| login failed / cannot connect | Left the box on | `TRUENAS_API_KEY` (revoked if it was ever sent over `ws://`) and `TRUENAS_URL` |
| Still running after 12h | Left the box on and the replication running | Usually a large first sync. Power the box off after it finishes, or raise `REPLICATION_TIMEOUT` |
| No replication task named ... | Stopped | The name must match exactly |
| Box still on | Replication worked, but the box didn't shut down | The log says which methods were tried. Check `BACKUP_TRUENAS_API_KEY` (and that it was never sent over `ws://`), or whether TrueNAS ignores the power button. Shut it down from its UI |
| Scrub of ... found N errors | Left the box on (unless `SHUTDOWN_ON_FAILURE`) | `zpool status -v <pool>` on the backup box: which disk and which files. Then the disk's SMART data and cabling |
| Scrub of ... still running after 48h | Left the box on and the scrub running | Usually a large pool. Power the box off once it finishes, or raise `SCRUB_TIMEOUT` |
| Pool ... is N% full | Backup done; just a warning | Snapshot retention on the backup box, or more disks. ZFS slows down well before 100% |
| SMART: ... / disk errors / pool DEGRADED | Backup done; just a warning | Storage > Disks on the backup box, and replace the disk it names |
| Health check failed | Backup done, but the box's API didn't answer | `BACKUP_TRUENAS_API_KEY` and `BACKUP_TRUENAS_URL` |
| TrueNAS backup missed (from Home Assistant) | No backup succeeded for the days you set | Whether the backup box powers on, whether the primary and the container were up, and `docker logs truenas-backup` |

## Updating

```
docker compose pull truenas-backup && docker compose up -d truenas-backup
```

On TrueNAS Apps, use the app's **Update** / **Pull image** action. To stay on one version, use a version tag (e.g. `:0.1.0`) instead of `:latest`. Each release lists its tag.
