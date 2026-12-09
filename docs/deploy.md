# Deploying Panoptibot 2.0 (spec 1: Foundation)

Status: this runbook is written but has not been run. Nothing is deployed yet and the failure drill (section 8)
has not been performed.

Bot host: `<bot-host>`. Training and monitoring host: `<gpu-host>`. Both are on Tailscale. `<user>` is the login
that runs the bot and the timers.

Where things live: on the bot host the checkout is `/opt/panoptibot` (the backup unit hard-codes
`/opt/panoptibot/deploy/backup.sh`). On the GPU host the checkout is `~/panoptibot` (the watchdog unit uses
`%h/panoptibot` as its working directory and `%h/.local/bin/uv`).

## 1. Retire the v1 deployment (bot host)

```bash
sudo systemctl disable --now panoptibot.service || true
sudo rm -f /etc/systemd/system/panoptibot.service /etc/systemd/system/panoptibot-cleanup.*
sudo systemctl daemon-reload
sudo systemctl disable --now neo4j || true        # v1 graph DB; data left in /var/lib/neo4j
sudo mv /opt/panoptibot /opt/panoptibot-v1        # keep until spec 1 is verified
sudo git clone -b panoptibot-2/foundation <path-to-your-checkout> /opt/panoptibot
sudo chown -R <user>: /opt/panoptibot
```

## 2. Configure

```bash
cd /opt/panoptibot
cp .env.example .env            # fill DISCORD_TOKEN, ADMIN_CHANNEL_ID, GUILD_ID, passwords (openssl rand -hex 24)
[ -f scope.local.toml ] || cp scope.toml scope.local.toml   # only if you have none yet
$EDITOR scope.local.toml        # guild_id, announce_channel_id, channels.include, notice_days
echo SCOPE_FILE=./scope.local.toml >> .env
```

`scope.local.toml` is the real scope. It is gitignored and never committed (the repository is public). The
deployed one was prepared and approved by both admins on 2026-12-09 with `notice_days = 0` and
`announce_channel_id` set to the admin channel; if you already have it, copy it into place and do not overwrite it.
For a fresh scope, leave `approved = false` until the admins agree (section 9).

Discord, before the first start:

- In the Developer Portal enable the Message Content and Server Members intents. Presence is not needed.
- In the admin channel the bot needs View Channel and Send Messages, because it posts the privacy notice there.
  Without that permission the gate step logs `gate_failed` every 30 minutes while history ingestion keeps
  running. Grant it before opening the gate.

## 3. Start storage, migrate, check, start the bot

```bash
docker compose up -d postgres qdrant
docker compose run --rm panoptibot uv run --frozen panoptibot-init-db    # expect ml_role=ok
docker compose run --rm panoptibot uv run --frozen panoptibot-doctor     # all ok
docker compose up -d --build panoptibot
docker compose logs -f panoptibot
```

In Discord, run `/health` in the admin channel. Expect `postgres: ok` and `qdrant: ok`, a gate state that matches
the scope (`wait_approval` if not approved), and channels starting to backfill, each shown as backfilling or done.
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

`BACKUP_REMOTE` in `.env` must be `host:path`, with an absolute or home-relative path and no `~`
(for example `<gpu-host>:panoptibot-backups/`).

```bash
ssh-copy-id <gpu-host> && ssh <gpu-host> mkdir -p panoptibot-backups
/opt/panoptibot/deploy/backup.sh
mkdir -p ~/.config/systemd/user
cp /opt/panoptibot/deploy/systemd/panoptibot-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-backup.timer
sudo loginctl enable-linger <user>
```

## 7. Hand-check before the drill

Confirm `/health` is healthy, `tailscale serve status` lists both ports, the watchdog printed `failing=[]`, and a
manual `backup.sh` run ended with `backup ok`.

## 8. Failure drill (required before sign-off, not yet run)

1. Run `docker compose stop postgres`. The bot stays connected and `/health` shows `postgres: DOWN`.
2. Within about 20 minutes, the webhook posts an alert for `database`, or for `bot` (stale).
3. Post 3 test messages in an in-scope channel.
4. Run `docker compose start postgres`. Within a few minutes the 3 messages appear
   (`select count(*) from messages where created_at > now() - interval '30 minutes'`), and the webhook posts a
   recovery message.
5. Run `docker compose restart panoptibot`. `/health` is healthy again with no duplicate rows.

## 9. Opening the content gate

1. Both admins agree on `scope.local.toml` and set `approved = true` (not committed), then run
   `docker compose restart panoptibot`.
2. Within 30 minutes the policy is posted to `announce_channel_id` and `/health` shows `gate: wait_notice`.
3. After `notice_days` (0 in the deployed scope, so on the next tick), the bot opens the gate on its own
   (`gate: open`) and runs a verify pass that fills in message content.
4. To change scope later, edit the file, bump `version`, and repeat. Removing a channel purges its data right away.

## Spec 1 is done when

- The full history is backfilled for all in-scope channels (`/health` shows done everywhere).
- The failure drill passed.
- The gate is open under the approved `scope.local.toml`.
- 7 days of live running pass with no unexplained watchdog alerts.
