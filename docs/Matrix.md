# Matrix

The container can post the result of every run to a room on your own Matrix homeserver, alongside Home Assistant or instead of it. A bot account sends one message per run; you read it in Element X (or any Matrix client). Matrix is optional: it is used when all three `MATRIX_` settings are set.

## What a message looks like

Each message is laid out to read at a glance on a phone: a status line, which boxes it is about, then short lists.

```text
⚠️ TrueNAS backup needs a look
Backup box: backup-nas · Sent by: truenas

• Replication succeeded and was verified on 3 datasets.
• The backup box shut down.
• Took 1h 12m.

⚠️ Warnings
• Pool tank is 85% full (warning at 80%).

💽 Backup box health
• tank: ONLINE, 85% used, 3.1 TiB free, +112.4 GiB since the last run, full in about 28 weeks
• SMART: no problems reported
• BMC: 42 sensors read, none out of range, hottest CPU Temp 51 °C
```

In Element X the title and the labels (`Backup box:`, `tank:`, `SMART:`, `BMC:`) are bold. The status line is the first line, so it is also what the lock-screen notification shows.

| Status | Marker | Does your phone buzz? |
|--------|--------|-----------------------|
| Success | ✅ | No. It is sent as a *notice*, which Matrix's default push rules don't push. It still shows in the room. |
| Warning | ⚠️ | Yes |
| Failure | ❌ | Yes |
| Test (`--test-notify`) | 🔔 | Yes |

This matches the Home Assistant blueprint, which pushes everything except success. One thing only Home Assistant can do is notice a backup that **never ran** (the primary was off, say): the container can't send a message about a run that didn't happen. If you use Matrix alone, glance at the room now and then for the weekly ✅.

## Setting it up

The examples use `https://matrix.example.org` for your homeserver, `@you:example.org` for your own account and `truenas-backup` for the bot. Use yours.

### 1. Find the homeserver URL

`MATRIX_HOMESERVER_URL` is the address of the client API, the one Element X connects to. It can differ from the part after the `:` in user IDs when your server uses delegation. This should answer with a list of versions:

```sh
curl https://matrix.example.org/_matrix/client/versions
```

### 2. Create the bot account

A plain account, not an admin, made with your homeserver's usual tool. For example:

- **Synapse:** `register_new_matrix_user -c /data/homeserver.yaml -u truenas-backup --no-admin http://localhost:8008` (inside the Synapse container).
- **Synapse with Matrix Authentication Service (MAS):** `mas-cli manage register-user truenas-backup`.
- **Other servers:** their admin room or admin command for adding a user.

### 3. Get its access token

Sign in as the bot once and keep the token it returns:

```sh
curl -X POST https://matrix.example.org/_matrix/client/v3/login \
  -H 'Content-Type: application/json' \
  -d '{"type": "m.login.password",
       "identifier": {"type": "m.id.user", "user": "truenas-backup"},
       "password": "THE-BOT-PASSWORD",
       "initial_device_display_name": "TrueNAS Backup"}'
```

The answer's `access_token` is `MATRIX_ACCESS_TOKEN`. It doesn't expire, because the request doesn't ask for a refresh token. If your homeserver uses MAS without password sign-in, `mas-cli manage issue-compatibility-token truenas-backup` prints one instead. Never sign the bot's "TrueNAS Backup" session out: that cancels the token.

### 4. Make the room (unencrypted) and invite yourself

Let the bot create the room, so it is in it from the start and the room is not encrypted (see [Encryption](#encryption)):

```sh
curl -X POST https://matrix.example.org/_matrix/client/v3/createRoom \
  -H "Authorization: Bearer THE-ACCESS-TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "TrueNAS Backup", "preset": "private_chat", "invite": ["@you:example.org"]}'
```

The answer's `room_id` (it starts with `!`) is `MATRIX_ROOM_ID`. Accept the invite in Element X. Its room details should not show the room as encrypted; if they do, your homeserver encrypts new rooms by default (Synapse's `encryption_enabled_by_default_for_room_type`), so turn that off for this one room's creation or accept the limitation below.

To use a room you already have instead: invite the bot from Element X, then let it join with `curl -X POST -H "Authorization: Bearer THE-ACCESS-TOKEN" 'https://matrix.example.org/_matrix/client/v3/join/!ROOM-ID'`. In Element X a room's ID is under its settings. Rooms made in Element X are normally encrypted, which is why a room the bot makes is the better choice.

### 5. Add the settings

In `.env`:

```sh
MATRIX_HOMESERVER_URL=https://matrix.example.org
MATRIX_ACCESS_TOKEN=syt_...
MATRIX_ROOM_ID=!abcdefghijklmnop:example.org
```

`MATRIX_ACCESS_TOKEN_FILE` works too ([Configuration](Configuration.md#secrets-from-files-_file)). Then `docker compose up -d` and send a test:

```sh
docker exec truenas-backup backup --test-notify
```

A 🔔 message should arrive in the room. With both Home Assistant and Matrix set, the test goes to both and fails if either one fails.

## Commands

You can also talk to the container from the room. Set who may, in `.env`, with full Matrix IDs:

```sh
MATRIX_COMMAND_USERS=@you:example.org
```

then `docker compose up -d`. Anyone else's messages are ignored, so other people in the room can read results but not start anything. Type a command as a normal message:

| Command | What it does |
|---------|--------------|
| `!status` | The next backup and scrub, whether a run is in progress or queued, the last result, and whether the backup box is on |
| `!backup` | Runs a backup now, or right after the run in progress |
| `!scrub` | Scrubs the backup box's pools now (needs its API) |
| `!wake [hours]` | Powers the backup box on and keeps it on, 2 hours by default, up to 72 (`!wake 4` or `!wake 4h`). Then it is shut down. A backup that runs meanwhile finds the box on and leaves it on. |
| `!shutdown` (or `!sleep`) | Shuts the backup box down now, after the run in progress, and ends a `!wake` |
| `!help` | The list of commands |

Each command gets a short answer, sent as a quiet notice. A run started this way reports its result as usual. The end of a `!wake` is kept in `/data/wake.json`, so if the container restarts in the meantime the box is still shut down on time. Commands sent while the container was stopped are not carried out later.

The bot needs nothing more than for notifications: it reads the room with the same token. Commands go through the unencrypted room like the results, so anyone who can read your homeserver's database could see them; they only start the backup tool's own actions and carry no secrets.

## Encryption

The container sends ordinary, unencrypted messages. End-to-end encryption would need a Matrix crypto library in the image, keys for the bot's device kept in `/data`, and you verifying that device: a heavy dependency and new state for a few lines of text a week. What that means:

- Between the container and your homeserver, the message travels over HTTPS (with `MATRIX_VERIFY_TLS=true`, the default).
- On the homeserver, which you run, it is stored like any unencrypted room's messages.
- In an **encrypted** room the messages still arrive, but Element X marks each one as not encrypted. Use an unencrypted room, as in step 4.
- A message holds box, pool and replication task names and their state. No keys, passwords or tokens.

## When it doesn't arrive

The log (`docker logs truenas-backup`) says what the homeserver answered:

| In the log | Means |
|------------|-------|
| `Matrix refused the notification ... HTTP 401` | The token is wrong, or the bot's session was signed out. Get a new token (step 3). |
| `HTTP 403` | The bot is not in the room: it was not invited, or hasn't joined. |
| `HTTP 404` or `400` | `MATRIX_ROOM_ID` is wrong; it must be the `!` ID, not a `#` alias. |
| `HTTP 429` or `5xx` | The homeserver is busy; it is tried 3 times, 5 seconds apart. |
| `Matrix not reached` | The URL or the network. A self-signed certificate needs `MATRIX_VERIFY_TLS=false`. |
| It arrives but your phone stays quiet | Success is quiet on purpose. For the others, check the room's notification setting in Element X. |
| A command gets no answer | Your full ID must be in `MATRIX_COMMAND_USERS` (check the spelling, including the server part). At start the log says `Listening for commands in the Matrix room from ...`; a `Reading the Matrix room failed` line says why it can't. |
