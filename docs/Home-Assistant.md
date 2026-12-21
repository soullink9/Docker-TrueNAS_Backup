# Home Assistant

The alerts are one automation, shipped as a blueprint: [`homeassistant/truenas-backup.yaml`](../homeassistant/truenas-backup.yaml). It needs Home Assistant **2026.11** or later and the Companion app on your phone.

It does four things:

- **Failures, warnings and tests** from the container are pushed to the phone you pick, as time-sensitive notifications. Failures are a failed replication or a scrub that found errors; warnings are the backup box's health (a nearly full pool, a SMART problem, disk errors) or a box that didn't shut down. Every report ends with each pool's state and used space, and the SMART status.
- **Completed backups** are recorded in a helper (even when the run also has a warning), and successes are pushed too if you turn that on.
- **Missed backups**: every day at the time you choose, it alerts you if no backup has succeeded for the number of days you set (8 by default, for a weekly backup). That catches what the container can't report itself: the backup box never powering on, the primary down, the app stopped, the container crashed. It repeats daily until a backup succeeds.
- **Passes every result on** as a `truenas_backup_result` event, which the optional [dashboard sensors](#dashboard-sensors) read.

## Set it up

1. **Import the blueprint.** The quickest way is this button, which opens your Home Assistant with the GitHub copy filled in:

   [![Open your Home Assistant instance and show the blueprint import dialog with this blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fsoullink9%2FDocker-TrueNAS_Backup%2Fblob%2Fmain%2Fhomeassistant%2Ftruenas-backup.yaml)

   Or go to Settings > Automations & scenes > Blueprints > **Import blueprint** and paste a URL. From GitHub (the default):

   ```
   https://github.com/soullink9/Docker-TrueNAS_Backup/blob/main/homeassistant/truenas-backup.yaml
   ```

   Or from your Gitea, if Home Assistant can read it without logging in:

   ```
   https://<your-gitea-host>/soullink9/Docker-TrueNAS_Backup/raw/branch/main/homeassistant/truenas-backup.yaml
   ```

   Neither reachable? Copy the file to `/config/blueprints/automation/truenas-backup/truenas-backup.yaml` and reload blueprints.
2. **Create the helper** (for the missed-run check): Settings > Devices & services > Helpers > Create helper > Date and/or time > **Date and time**, named `TrueNAS backup last success`.
3. **Create the automation** from the blueprint (Blueprints > TrueNAS backup alerts > Create automation) and fill in:

   | Field | What to put |
   |-------|-------------|
   | Webhook ID | A long random ID, e.g. `truenas-backup-` plus 20 random characters. Treat it like a password. |
   | Phone to notify | Your phone (any Companion app device) |
   | Also notify on success | Off for failures only, on for every run |
   | Last success helper | The helper from step 2. Empty turns the missed-run check off. |
   | Alert after | Days without a successful backup before it alerts. Default 8 (weekly backup plus a day). |
   | Check daily at | When the daily check runs. Default 9:00 AM. |

4. **Point the container at it**: set `HA_WEBHOOK_URL` in `.env` to `http://<home-assistant-ip>:8123/api/webhook/<your-webhook-id>`, recreate the container, and run:

   ```
   docker exec truenas-backup backup --test-notify
   ```

   A "TrueNAS backup test" notification should arrive.

The webhook only accepts requests from your local network (`local_only`); the primary is on the same network.

## Dashboard sensors

[`homeassistant/truenas-backup-sensors.yaml`](../homeassistant/truenas-backup-sensors.yaml) is a Home Assistant *package*: a few template sensors that fill in from each result, for a dashboard card or your own automations.

| Sensor | Shows |
|--------|-------|
| `sensor.truenas_backup_last_result` | `success`, `warning` or `failure`, with the title, the full message, what ran and when as attributes |
| `sensor.truenas_backup_last_success` | When a backup last completed (every replication finished) |
| `sensor.truenas_backup_run_time` | How long the last run took, in minutes |
| `sensor.truenas_backup_verified_datasets` | How many datasets the last backup [verified](Services.md#checking-that-the-copy-landed) on the backup box |
| `sensor.truenas_backup_pool_used` | The fullest pool on the backup box, in percent; every pool's figures in the `pools` attribute |
| `sensor.truenas_backup_pool_full_in` | Days until the first pool is full at its recent growth; unknown until there are three runs over two weeks, or while nothing grows |

To add them:

1. Use the blueprint v2026.12.20 or later (it sends the event the sensors read; re-import it if yours is older, see [Updating the blueprint](#updating-the-blueprint)).
2. If `configuration.yaml` doesn't load packages yet, add:

   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```

3. Save the file as `/config/packages/truenas_backup.yaml` and restart Home Assistant.

The sensors are empty until the next run reports. Nothing in the package talks to the container; it only listens for the blueprint's event. Test messages (`--test-notify`) don't change them.

## Updating the blueprint

The blueprint's version is in its name, e.g. **TrueNAS backup alerts v0.4.0** in Settings > Automations & scenes > Blueprints. It is the release in which the blueprint last changed, so it only goes up when there is something new to import. Releases are dated from 2026.11.30 on, so the next change to the blueprint names it after its release date (e.g. v2026.12.5). Compare it with the name at the top of [`homeassistant/truenas-backup.yaml`](../homeassistant/truenas-backup.yaml) on GitHub.

Home Assistant remembers the URL it was imported from (the file itself also names the GitHub copy as its source). After a new release, open Settings > Automations & scenes > Blueprints, use the blueprint's menu > **Re-import blueprint**, and the automation picks up the change. Your field values stay as they are, except fields a release replaces.

**From v0.4.0 to v2026.12.20:** nothing to change in the automation; the blueprint now also passes each result on as an event for the [dashboard sensors](#dashboard-sensors).

**From v0.3.0 to v0.4.0:** the missed-run check now runs daily and counts days instead of hours. After re-importing, open the automation and check **Alert after** and **Check daily at** (the old "Check on" and "Counts as missed after" fields are gone). Update the container to 0.4.0 at the same time: the blueprint records a backup when the container sends `backed_up`, which older containers don't.

## What the container sends

```json
{"status": "warning", "title": "TrueNAS backup needs a look", "message": "Replication succeeded and was verified on 3 datasets. ...\nWarning: Pool tank is 91% full (warning at 80%).\ntank: ONLINE, 91% used, 9.0 TiB free, +120.4 GiB since the last run, full in about 9 weeks\nSMART: no problems reported", "backed_up": true, "source": "<container host>", "target": "backup TrueNAS",
 "details": {"jobs": ["backup"], "duration_seconds": 4310, "verified_datasets": 3, "postponed": false,
             "pools": [{"name": "tank", "used_percent": 91, "free_bytes": 9895604649984, "full_in_weeks": 9.3}]}}
```

`status` is `success`, `failure` (a replication failed or didn't land, or a scrub found errors), `warning` (the box's health needs a look, it didn't shut down, or the run was postponed because the primary is on battery) or `test`. `backed_up` is `true` when every replication finished; the missed-backup check counts those. The title says what ran: backup, scrub, or backup and scrub. `details` carries the figures for the [dashboard sensors](#dashboard-sensors); a postponed run only has `jobs` and `postponed`, a test none. `full_in_weeks` is `null` until there is enough history.
