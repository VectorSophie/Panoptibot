# Operations

Placeholders: `<bot-host>`, `<gpu-host>`, `<user>`. Both hosts are on Tailscale. On the bot host the checkout is
`/opt/panoptibot`; on the GPU host it is `~/panoptibot`, with user systemd units (`loginctl enable-linger <user>`
so timers run while nobody is logged in).

Never point `TEST_DATABASE_URL` at production: the tests create and drop databases and roles.

## Bot host

### Configure and start

```bash
cd /opt/panoptibot
cp .env.example .env            # DISCORD_TOKEN, ADMIN_CHANNEL_ID, passwords (openssl rand -hex 24)
echo COMPOSE_PROJECT_NAME=panoptibot-prod >> .env
[ -f scope.local.toml ] || cp scope.toml scope.local.toml
$EDITOR scope.local.toml        # guild_id, announce_channel_id, channels.include, notice_days
echo SCOPE_FILE=./scope.local.toml >> .env

docker compose up -d --wait postgres qdrant
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-init-db    # migrations and roles
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-doctor     # all ok
docker compose up -d --build panoptibot
```

`scope.local.toml` is the real scope and is never committed. In the Developer Portal, enable the Message Content and
Server Members intents. The bot needs View Channel and Send Messages in the admin channel. The image runs as uid
10001; a volume created by an older root image needs `chown -R 10001:10001` once.

Run `/health` in the admin channel: databases ok, the gate state, backfill progress.

### Opening the content gate

1. Both admins agree on `scope.local.toml` and set `approved = true`, then `docker compose restart panoptibot`.
2. Within 30 minutes the policy is posted to `announce_channel_id` (`/health`: `gate: wait_notice`).
3. After `notice_days`, the gate opens by itself and a verify pass fills in message text.

To change the scope, edit it, bump `version` and repeat. A removed channel is purged at once.

### The tailnet, backups and restore

```bash
sudo tailscale serve --bg --tcp 5432 tcp://localhost:5432     # Postgres and Qdrant on the tailnet only
sudo tailscale serve --bg --tcp 6333 tcp://localhost:6333

ssh-copy-id <gpu-host> && ssh <gpu-host> mkdir -p panoptibot-backups
/opt/panoptibot/deploy/backup.sh                              # BACKUP_REMOTE=host:path in .env, no ~
cp deploy/systemd/panoptibot-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-backup.timer
```

Restore, with the bot stopped (roles live in the cluster, so `init-db` recreates them):

```bash
docker compose stop panoptibot
docker compose exec -T postgres pg_restore --clean --if-exists -U panoptibot_app -d panoptibot < <dump-file>
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-init-db
docker compose start panoptibot
```

### Migrations

Every migration goes the same way: take a dump outside the nightly rotation and restore it into a scratch
`postgres:17` to prove it, build, migrate with a lock timeout (so it gives up instead of queueing message writes),
then restart the bot. Each migration is one transaction.

```bash
docker compose exec -T postgres pg_dump -Fc -U panoptibot_app panoptibot > backups/panoptibot-$(date +%F)-predeploy.dump
docker compose build panoptibot
docker compose run --rm -e PGOPTIONS='-c lock_timeout=5s' panoptibot uv run --frozen --no-dev panoptibot-init-db
docker compose up -d panoptibot
```

Before rebuilding, tag the running image (`docker tag panoptibot-prod-panoptibot:latest
panoptibot-prod-panoptibot:rollback-<sha>`); to roll back the bot, tag it back to `latest` and `up -d`. To remove
all analysis state and keep the observations: `DROP SCHEMA analysis CASCADE`, delete its `schema_migrations` rows
and the `analysis` heartbeat, and drop the `panoptibot_analysis` role.

## GPU host

### Watchdog

Create a webhook in the admin channel, then:

```bash
git clone <repo> ~/panoptibot && cd ~/panoptibot && uv sync --frozen
cat > .env.watchdog <<'EOF'
WATCHDOG_DATABASE_URL=postgresql://panoptibot_ml:<ML_DB_PASSWORD>@<bot-host>:5432/panoptibot
WATCHDOG_WEBHOOK_URL=<webhook url>
EOF
chmod 600 .env.watchdog
uv run --frozen --no-dev panoptibot-watchdog          # failing=[]
cp deploy/systemd/panoptibot-watchdog.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-watchdog.timer
```

### Analysis

```bash
uv sync --frozen --no-dev --extra analysis
cat > .env.analysis <<'EOF'
ANALYSIS_DATABASE_URL=postgresql://panoptibot_analysis:<ANALYSIS_DB_PASSWORD>@<bot-host>:5432/panoptibot
QDRANT_URL=http://<bot-host>:6333
QDRANT_API_KEY=<key>
LLM_ENDPOINT=http://<llama-swap>/v1
LLM_MODEL=Qwen4-35B-A3B
GPU_RUN=gpuq -L pb-derive -G 1
AUDIT_MODEL=GLM-5.3-Flash
AUDIT_GPU_RUN=gpuq -L pb-audit -G 2
EMBED_BIND=127.0.0.1
EMBED_PORT=8460
EMBED_TOKEN=<random, shared with the bot>
OBSERVER_DIR=<private directory>
SERVER_TZ=<the server's time zone>
HF_HUB_OFFLINE=1
EOF
chmod 600 .env.analysis
uv run --frozen --no-dev --extra analysis panoptibot-analysis check     # every line ok
cp deploy/systemd/panoptibot-{analysis,embed,audit}.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now panoptibot-analysis.timer panoptibot-embed.service panoptibot-audit.timer
```

- The nightly unit runs `deploy/analysis-night.sh`: the nightly run, then the approved history stage with what is
  left of the 3-hour budget. The stage start is set only in the drop-in
  `~/.config/systemd/user/panoptibot-analysis.service.d/stage.conf` (`STAGE_FROM`). Pause with
  `touch ~/.panoptibot-stage-paused`; end by removing the drop-in.
- The embedding service runs on the CPU, loads its model on the first query and unloads it after 20 idle minutes.
  It listens on loopback; the bot reaches it through the `embed-tunnel` compose service (profile `recall`, with
  `GPU_SSH`, `EMBED_URL` and `EMBED_TOKEN` in the bot's `.env`).
- `/recall` reranking is set in drop-ins for `panoptibot-embed.service`: `rerank.conf` (`RERANK_SERVE=1`,
  `RERANK_METRICS_URL`) lets the local model mark candidates when it is free, and `gte.conf`
  (`RERANK_GTE_DIR=<weights of Alibaba-NLP/gte-multilingual-reranker-base at revision 9ba3cad>`) adds the small
  reranker, on the CPU, which loads on the first query and unloads with the embedder. The bot needs
  `RECALL_RERANK=1`. To remove gte alone, delete `gte.conf`, `daemon-reload` and restart the service; the service
  and the bot must run the same version of the reply (`order` since 2026-12-31), so a code rollback moves both.
- The weekly audit needs both GPUs inside gpuq and only writes proposals; admins review them with
  `/corrections list`.
- `panoptibot-analysis stats` prints counts only.

### The Observer and reports

```bash
panoptibot-analysis observer build --week 2026-W52       # private draft; loads Qwen4 once, unloads if it loaded it
panoptibot-analysis observer drop|regenerate|edit|approve --week W --item KEY ...   # approve posts nothing
panoptibot-analysis lore [--classify] | chronicle | atlas
panoptibot-analysis observer bundle                      # OBSERVER_DIR/review-bundle.html, one offline file
panoptibot-analysis notes --file review-notes-X.json --who NAME   # marks saved from any review page
```

Copy the bundle to a private machine (`umask 077`); it contains message text.

### Wrapped

```bash
ANALYSIS_ENV_FILE=.env.analysis WRAPPED_DIR=<private dir> .venv/bin/python experiments/wrapped_2026/build.py
python experiments/wrapped_2026/post.py <edition dir> [--dry-run]    # bot host: admin channel only, pings off
```

Before the year's cutoff the edition says it is provisional; running the build again after it (from 00:10 in the
server's time zone) makes the final edition, reusing cached screens. Details in
[the experiment](../experiments/wrapped_2026/README.md).

## Failure drill

1. `docker compose stop postgres`: `/health` shows it down, and within about 20 minutes the webhook alerts.
2. Post a few test messages in an in-scope channel.
3. `docker compose start postgres`: the bot sees the database within a minute, the reconciler repairs the gap and
   the test messages appear; the webhook posts a recovery.
4. `docker compose restart panoptibot`: `/health` is healthy and per-channel counts match, plus the test messages.

The drill passed on 2026-12-10. The reconciler's 2-hour and the error-rate alerts are covered by
`tests/test_watchdog.py`.
