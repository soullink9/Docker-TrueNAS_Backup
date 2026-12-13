# Getting Started

Everything runs on the **primary** TrueNAS. Supported: TrueNAS SCALE **25.10** or later on both boxes, and Home Assistant **2026.11** or later. Every setting is explained in [Configuration](Configuration.md).

## How the backup box is switched on and off

Every method is optional. Set up the ones your backup box has; the container uses whichever are configured, in the order you choose.

| Step | Methods | Default order | Needs |
|------|---------|---------------|-------|
| Power on | `ipmi`, `wol` | `POWER_ON_ORDER=ipmi,wol` | At least one |
| Shut down | `api`, `ipmi` | `POWER_OFF_ORDER=api,ipmi` | At least one |

- **`ipmi`**: the backup box's BMC. Powers on, and shuts down with a soft power-off (a power-button press, which TrueNAS answers with a clean shutdown). It is also the only method that can confirm the box is really powered off.
- **`wol`**: Wake-on-LAN. Power-on only.
- **`api`**: the backup box's **own** TrueNAS API (`system.shutdown`), with a separate API key created on the backup box. Shutdown only, and the cleanest one: it is a normal TrueNAS shutdown with the reason in its log.

If the first method fails, the next one is tried. To leave a configured method out, drop it from the order. Without IPMI, "off" means the box stopped answering on `CHECK_PORT`. A common setup without IPMI is Wake-on-LAN to power on and the backup box's API to shut down.

## 1. Prepare the backup box

### IPMI (optional)

1. **Give the BMC a fixed IP.** This is the IPMI address, not the TrueNAS address. Set it in the BMC web UI or the BIOS.
2. **Add a BMC user for the container**, such as `backupctl`, with **Operator** privilege (it can switch power but not change the BMC). Make sure "IPMI over LAN" is on.
3. **Test it from the primary** (System > Shell):

   ```sh
   ipmitool -I lanplus -H <BMC-IP> -U backupctl -P '<password>' chassis power status
   ```

   It should print `Chassis Power is off` or `on`. If it times out, check the BMC cable and that UDP port 623 is open between the boxes.

### Wake-on-LAN (optional)

4. Wake-on-LAN must be on in the BIOS. Linux can switch it off on the card, so on the backup box add System > Advanced Settings > Init/Shutdown Scripts: type Command, When Post Init, `ethtool -s <interface> wol g` (e.g. `eno1`). Note that port's MAC for `WOL_MAC`. Step by step for an ASRock Rack X570D4U-2L2T, including the BIOS settings and which port to use: [Wake-on-LAN on the X570D4U-2L2T](Wake-on-LAN-X570D4U-2L2T.md).

### Backup box API key (recommended: shutdown, scrubs and health)

5. In the **backup box's** web UI: user menu (top right) > **API Keys** > **Add**, for the admin user. Copy the key into `BACKUP_TRUENAS_API_KEY` and set `BACKUP_TRUENAS_URL` to `wss://<backup-box-IP>/api/current`. Keep it on `wss://`: TrueNAS revokes a key sent over plain `ws://`.

   Besides the `api` shutdown, this key lets the container scrub the backup box's pools and put their health in every report. Without it, neither happens.

### Scrubs and disk health

6. **Let the container scrub.** The box is only on while the container needs it, so a scrub task scheduled on the box itself would rarely find it on. Set `SCRUB_SCHEDULE` instead (e.g. `0 1 1 * *`, the 1st of every month at 1:00 AM): the container powers the box on, scrubs **all its pools at the same time**, reports what each found and powers it off again. If a backup is due at the same time, both happen in one power-on, backup first. If the box has its own scrub task under Data Protection, you can turn it off.
7. **Health in every report.** After each backup or scrub, the report lists each pool's state, used and free space, read/write/checksum errors on its disks, and SMART problems. TrueNAS 25.10 reads every disk's SMART data on its own and raises an alert when one looks bad; the report lists those alerts. An unhealthy pool, a pool fuller than `SPACE_WARN_PERCENT`, disk errors or a SMART alert make the result a **warning**. A scrub that found errors is a **failure**.

## 2. Change the replication task on the primary

The container starts the replication, so the task must stop running on its own schedule (it would fail whenever the backup box is off).

1. **Data Protection > Replication Tasks**, edit the task, switch to **Advanced**.
2. Under **Schedule**, clear **Run Automatically** and leave **Schedule** unchecked.
3. Turn on **Save Pending Snapshots**, so the primary keeps snapshots the backup box hasn't received yet.
4. Give the **periodic snapshot task** that feeds it a lifetime of at least **3 weeks**. If the newest snapshot on the backup box is gone from the primary, replication has to start over.
5. Note the task's exact **Name** for `REPLICATION_TASKS`.

## 3. Create an API key on the primary (required)

1. In the primary's web UI: user menu (top right) > **API Keys** > **Add**. Name it `truenas-backup`, pick the admin user (it needs to run replication tasks and read jobs), and copy the key: it is shown once.
2. Put it in `TRUENAS_API_KEY`.

Keep `TRUENAS_URL` on **`wss://`**: TrueNAS revokes an API key that is sent over plain `ws://`. With host networking the container reaches the primary at `wss://127.0.0.1/api/current`; if the web UI listens on another port, add it (`wss://127.0.0.1:8443/api/current`).

## 4. Fill in the settings

Copy [`.env.example`](../.env.example) to `.env` next to [`docker-compose.yml`](../docker-compose.yml), fill it in, and make it readable by root only (`chmod 600 .env`): it holds the API keys and the IPMI password. The schedules and time zone are in the compose file's `environment:`. Values with `$` or ` #` in them need single quotes, or a `_FILE`: see [Configuration](Configuration.md#special-characters-and-quoting).

## 5. Start it

```sh
docker compose up -d
docker logs -f truenas-backup
```

- **TrueNAS Apps screen** (Apps > Discover Apps > Custom App > Install via YAML): paste [`docker-compose.yml`](../docker-compose.yml). There is no project folder, so put `.env` on a pool dataset and set `env_file` to its absolute path (e.g. `/mnt/tank/apps/truenas-backup/.env`).
- **Dockge or Portainer**: create a stack from the same file; paste the settings into its environment editor or keep the `.env` beside it. Quotes these editors add are removed for you.
- **Host networking** (`network_mode: host`) is required: Wake-on-LAN broadcasts must reach the LAN, and the primary's API is reached at `127.0.0.1`. The container serves nothing, so it publishes no port.
- **Registry**: a public package on `ghcr.io` needs no sign-in. If you pull from a private copy (your own Gitea, or a private GitHub package), sign in first: `docker login <registry>` on the primary, or on TrueNAS add the registry under **Apps > Configuration > Manage Container Images / Docker Registries**. For ghcr.io use a **classic** token with only `read:packages`: fine-grained tokens say "Login Succeeded" and then every pull is refused.
- To pull from your own Gitea, set `TRUENAS_BACKUP_IMAGE` in `.env` (or edit the `image:` line on the TrueNAS Apps screen).

The log starts with the version and the next backup time. If a setting is missing or wrong, it lists every problem, schedules nothing, and the container shows as **unhealthy**: fix `.env` and run `docker compose up -d` (a plain restart keeps the old values).

## 6. Test before the first scheduled run

With the backup box off:

```sh
docker exec truenas-backup backup --test-notify    # a test alert (Home Assistant and/or Matrix)
docker exec truenas-backup backup --no-shutdown    # power on + replicate, box left on
docker exec truenas-backup backup                  # the full cycle, as the schedule runs it
docker exec truenas-backup backup --scrub-only     # power on, scrub, power off
docker exec truenas-backup backup --scrub          # backup, then scrub, in one power-on
```

Follow along with `docker logs -f truenas-backup` in a second shell. Then check that the replication task in Data Protection shows FINISHED with today's time, and that the backup box shut down cleanly. Only one run happens at a time: a manual run while a scheduled one is going (or the other way round) is skipped.

Alerts on your phone: [Home Assistant](Home-Assistant.md) and/or [Matrix](Matrix.md).

## Following `:latest` or pinning a version

`:latest` follows the newest code on `main`. For stability, pin a release instead: `ghcr.io/soullink9/docker-truenas_backup:2026.11.30` (the versions are release dates, listed in the [changelog](../CHANGELOG.md)). To update:

```sh
docker compose pull && docker compose up -d
```

On TrueNAS Apps, use the app's **Update** / **Pull image** action.

## Building from a clone

```sh
git clone https://github.com/soullink9/Docker-TrueNAS_Backup.git && cd Docker-TrueNAS_Backup
```

In `docker-compose.yml`, comment out `image:` and `pull_policy:` and uncomment `build: .`, then `docker compose up -d --build`.

## Something's not right?

| Alert says | What the container did | Check |
|------------|------------------------|-------|
| Could not power on (ipmi, wol failed) | Stopped; the box stays off | The methods it names: BMC IP, user and password (the `ipmitool` test in step 1), or the Wake-on-LAN MAC and broadcast |
| Did not come up on port 22 | Stopped; the box may be on | The BMC console: a stuck boot, a failed disk, a changed IP. Raise `BOOT_TIMEOUT` if it just boots slowly |
| Replication failed (FAILED: ...) | Retried, then left the box on | The error, and the task in Data Protection. Missing snapshots and SSH keys are the usual causes |
| login failed / cannot connect | Left the box on | `TRUENAS_API_KEY` (revoked if it was ever sent over `ws://`) and `TRUENAS_URL` |
| Still running after 12h | Left the box on and the replication running | Usually a large first sync. Power the box off after it finishes, or raise `REPLICATION_TIMEOUT` |
| No replication task named ... | Stopped | The name must match exactly |
| Box still on | Replication worked, but the box didn't shut down | The log says which methods were tried. Check `BACKUP_TRUENAS_API_KEY`, or whether TrueNAS ignores the power button. Shut it down from its UI |
| Scrub of ... found N errors | Left the box on (unless `SHUTDOWN_ON_FAILURE`) | `zpool status -v <pool>` on the backup box: which disk and which files. Then the disk's SMART data and cabling |
| Scrub of ... still running after 48h | Left the box on and the scrub running | Usually a large pool. Power the box off once it finishes, or raise `SCRUB_TIMEOUT` |
| Pool ... is N% full | Backup done; just a warning | Snapshot retention on the backup box, or more disks |
| SMART: ... / disk errors / pool DEGRADED | Backup done; just a warning | Storage > Disks on the backup box, and replace the disk it names |
| Health check failed | Backup done, but the box's API didn't answer | `BACKUP_TRUENAS_API_KEY` and `BACKUP_TRUENAS_URL` |
| TrueNAS backup missed (from Home Assistant) | No backup succeeded for the days you set | Whether the backup box powers on, whether the primary and the container were up, and `docker logs truenas-backup` |

The container itself unhealthy? `docker inspect --format '{{json .State.Health}}' truenas-backup` shows why; usually a setting problem listed at the top of `docker logs truenas-backup`. Still stuck: [report a problem](../CONTRIBUTING.md#reporting-a-problem).
