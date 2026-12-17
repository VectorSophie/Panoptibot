# Deploying Panoptibot 2.0 (spec 1: Foundation)

Status: run in full on 2026-12-10, including the failure drill (section 8). The scratch restore check has not
been run yet.

Bot host: `<bot-host>`. Training and monitoring host: `<gpu-host>`. Both are on Tailscale. `<user>` is the login
that runs the bot and the timers.

Where things live: on the bot host the checkout is `/opt/panoptibot` (the backup unit hard-codes
`/opt/panoptibot/deploy/backup.sh`). On the GPU host the checkout is `~/panoptibot` (the watchdog unit uses
`%h/panoptibot` as its working directory and `%h/.local/bin/uv`).

## 1. Retire the v1 deployment (bot host)

If this host also runs a dev stack (a compose project named after the dev checkout directory, `panoptibot` by
default), stop it first with `docker compose down` in the dev checkout. Its volumes are kept unless you remove them
on purpose. Production gets its own volumes through `COMPOSE_PROJECT_NAME=panoptibot-prod` (section 2), and it needs
port 5432 free on 127.0.0.1. Never run the test suite against the production database: it creates and drops
databases and roles on whatever server `TEST_DATABASE_URL` points at.

First check that the v1 checkout exists with `ls -d /opt/panoptibot`. If it does not, skip the move below and the
unit-file copy.

```bash
sudo systemctl disable --now panoptibot.service || true
sudo mkdir -p /opt/panoptibot/v1-units
sudo cp -a /etc/systemd/system/panoptibot.service /etc/systemd/system/panoptibot-cleanup.* /opt/panoptibot/v1-units/
sudo rm -f /etc/systemd/system/panoptibot.service /etc/systemd/system/panoptibot-cleanup.*
sudo systemctl daemon-reload
sudo systemctl disable --now neo4j || true        # v1 graph DB; data left in /var/lib/neo4j
sudo mv /opt/panoptibot /opt/panoptibot-v1   # keep until spec 1 is verified
sudo git clone <repo-url> /opt/panoptibot             # master
sudo chown -R <user>: /opt/panoptibot
```

## 2. Configure

```bash
cd /opt/panoptibot
cp .env.example .env            # fill DISCORD_TOKEN, ADMIN_CHANNEL_ID, passwords (openssl rand -hex 24)
echo COMPOSE_PROJECT_NAME=panoptibot-prod >> .env
[ -f scope.local.toml ] || cp scope.toml scope.local.toml   # only if you have none yet
$EDITOR scope.local.toml        # guild_id, announce_channel_id, channels.include, notice_days
echo SCOPE_FILE=./scope.local.toml >> .env
```

The guild the commands are registered in comes from `guild_id` in the scope. `COMPOSE_PROJECT_NAME` keeps this
stack's volumes apart from any dev stack on the host.

`scope.local.toml` is the real scope. It is gitignored and never committed (the repository is public). The
admins agree on its contents (channels, `notice_days`, `announce_channel_id`) and only then set `approved = true`
(section 9). If a `scope.local.toml` already exists on the host, keep it and do not overwrite it. For a fresh
scope, leave `approved = false` until the admins agree.

Discord, before the first start:

- In the Developer Portal enable the Message Content and Server Members intents. Presence is not needed.
- In the admin channel the bot needs View Channel and Send Messages, because it posts the privacy notice there.
  Without that permission the gate step logs `gate_failed` every 30 minutes while history ingestion keeps
  running. Grant it before opening the gate.

## 3. Start storage, migrate, check, start the bot

```bash
docker compose up -d --wait postgres qdrant
docker compose run --rm panoptibot uv run --frozen panoptibot-init-db    # expect ml_role=ok
docker compose run --rm panoptibot uv run --frozen panoptibot-doctor     # all ok
docker compose up -d --build panoptibot
docker compose logs -f panoptibot
```

The image runs as uid 10001. A fresh `panoptibot-data` volume is writable by it; a volume created by an earlier
root-run image must be re-owned once (`chown -R 10001:10001` on the volume mount) or the doctor reports
`logs_dir: FAILED`.

In Discord, run `/health` in the admin channel. Expect `postgres: ok` and `qdrant: ok`, a gate state that matches
the scope (`wait_approval` if not approved), and channels starting to backfill. The line `backfill: X/Y channels done` is the summary; the per-channel list below
it is cut off at about 1900 characters on a large scope.
Until the gate opens, content stays pending and only metadata is stored.

## 4. Expose Postgres and Qdrant to the tailnet only

```bash
sudo tailscale serve --bg --tcp 5432 tcp://localhost:5432
sudo tailscale serve --bg --tcp 6333 tcp://localhost:6333
tailscale serve status
```

From the GPU host:

```bash
psql "postgresql://panoptibot_ml:<ML_DB_PASSWORD>@<bot-host>:5432/panoptibot" -c 'select service, beat_at from heartbeat'
```

## 5. Watchdog on the GPU host

1. In the admin channel, open Edit Channel, Integrations, Webhooks, New Webhook, and copy the URL.
2. On the GPU host, create the environment file in the checkout (the unit's working directory):

```bash
git clone <repo> ~/panoptibot && cd ~/panoptibot && uv sync --frozen
cat > .env.watchdog <<'ENVFILE'
WATCHDOG_DATABASE_URL=postgresql://panoptibot_ml:<ML_DB_PASSWORD>@<bot-host>:5432/panoptibot
WATCHDOG_WEBHOOK_URL=<webhook url>
ENVFILE
chmod 600 .env.watchdog
uv run --frozen panoptibot-watchdog          # prints failing=[]
mkdir -p ~/.config/systemd/user
cp deploy/systemd/panoptibot-watchdog.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-watchdog.timer
sudo loginctl enable-linger <user>
```

Variables read from `.env.watchdog` (the file name can be changed with `WATCHDOG_ENV_FILE`):

- `WATCHDOG_DATABASE_URL`: required, the read-only `panoptibot_ml` connection string.
- `WATCHDOG_WEBHOOK_URL`: required, the admin channel webhook.
- `WATCHDOG_STATE_PATH`: optional, where alert state is kept (default `~/.local/state/panoptibot-watchdog.json`).

User timers only run while nobody is logged in if lingering is enabled, hence `loginctl enable-linger`.

## 6. Backups (bot host)

The user that runs the backup timer needs docker access (membership of the `docker` group), because the script
runs `docker compose`. `BACKUP_REMOTE` in `.env` (uncomment it from the example) must be `host:path`, with an absolute or home-relative path and no `~`
(for example `<gpu-host>:panoptibot-backups/`).

```bash
ssh-copy-id <gpu-host> && ssh <gpu-host> mkdir -p panoptibot-backups
/opt/panoptibot/deploy/backup.sh
mkdir -p ~/.config/systemd/user
cp /opt/panoptibot/deploy/systemd/panoptibot-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-backup.timer
sudo loginctl enable-linger <user>
```

## Restore

Restoring replaces the database contents. With the bot stopped, load the dump into the database, then recreate the
ML role, because roles live in the cluster and are not in the dump:

```bash
docker compose stop panoptibot
docker compose exec -T postgres pg_restore --clean --if-exists -U panoptibot_app -d panoptibot < <dump-file>
docker compose run --rm panoptibot uv run --frozen panoptibot-init-db
docker compose start panoptibot
```

## 7. Hand-check before the drill

Confirm `/health` is healthy, `tailscale serve status` lists both ports, the watchdog printed `failing=[]`, and a
manual `backup.sh` run ended with `backup ok`.

## 8. Failure drill (required before sign-off, not yet run)

1. Run `docker compose stop postgres`. The bot stays connected and `/health` shows `postgres: DOWN`.
2. Within about 20 minutes, the webhook posts an alert for `database`, or for `bot` (stale).
3. Record per-channel counts for later, and post 3 test messages in an in-scope channel:
   `select channel_id, count(*) from messages group by channel_id order by channel_id` (run it before stopping
   Postgres, and again at the end).
4. Run `docker compose start postgres`. When the heartbeat loop sees the database again (at most one heartbeat,
   60 seconds), it wakes the reconciler, which repairs the gap right away, so the 3 messages should appear soon
   after that (`select count(*) from messages where created_at > now() - interval '30 minutes'`). If the wake is
   missed, the next reconcile pass runs within 30 minutes (`RECONCILE_SECONDS`). The webhook then posts a
   recovery message.
5. Run `docker compose restart panoptibot`. `/health` is healthy again. Check for duplicates with
   `select id, count(*) from messages group by id having count(*) > 1;`, which must return no rows. `id` is the
   primary key, so this is only a sanity check. The better check is that the per-channel counts from step 3 are
   unchanged, apart from the 3 new messages.

Optional restore check: restore the latest dump into a scratch database (`createdb panoptibot_scratch`, then
`pg_restore -d panoptibot_scratch <dump-file>`) and compare `select count(*) from messages` with production. Drop
the scratch database afterwards.

The other alerts are not triggered by this drill:

- Reconciler stale over 2 hours: stopping the bot for that long raises the `bot` alert first. To check the
  reconciler on its own, read the beat ages in `/health` or `select service, beat_at from heartbeat`; the
  reconciler beat should be recent (within 30 minutes plus the length of a pass). The 2 hour threshold itself is
  covered by the watchdog unit tests.
- More than 20 errors in an hour: the bot reports `errors_1h` in its heartbeat (visible in `/health` and in
  `select details from heartbeat where service = 'bot'`). It is not practical to provoke on purpose, so the
  threshold is covered by the watchdog unit tests (`tests/test_watchdog.py`).

## 9. Opening the content gate

1. Both admins agree on `scope.local.toml` and set `approved = true` (not committed), then run
   `docker compose restart panoptibot`.
2. Within 30 minutes the policy is posted to `announce_channel_id` and `/health` shows `gate: wait_notice`.
3. After `notice_days` days (with 0 the gate opens in the same pass that posts the notice), the bot opens the gate on its own
   (`gate: open`) and runs a verify pass that fills in message content.
4. To change scope later, edit the file, bump `version`, and repeat. Removing a channel purges its data right away.

## Analysis store (spec 2, stage 1; written, not yet run)

On the bot host, add `ANALYSIS_DB_PASSWORD` to `.env`, then migrate and restart the bot:

```bash
docker compose run --rm panoptibot panoptibot-init-db      # prints analysis_role=ok
docker compose up -d --build panoptibot
```

On the GPU host, in the checkout used by the watchdog:

```bash
cat > .env.analysis <<'ENVFILE'
ANALYSIS_DATABASE_URL=postgresql://panoptibot_analysis:<ANALYSIS_DB_PASSWORD>@<bot-host>:5432/panoptibot
QDRANT_URL=http://<bot-host>:6333
QDRANT_API_KEY=<QDRANT_API_KEY>
ENVFILE
chmod 600 .env.analysis
uv run --frozen panoptibot-analysis check      # every line ok
uv run --frozen panoptibot-analysis nightly    # records an empty run; /health shows the analysis heartbeat
```

After the first run the watchdog also alerts when the analysis heartbeat is older than 26 hours. The nightly timer
is added with the pipeline in stage 2.

## Spec 1 is done when

- The full history is backfilled for all in-scope channels (the `/health` line `backfill: X/Y channels done` reads Y/Y).
- The failure drill passed.
- The gate is open under the approved `scope.local.toml`.
- 7 days of live running pass with no unexplained watchdog alerts.
