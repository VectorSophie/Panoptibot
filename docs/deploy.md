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
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-init-db    # expect ml_role=ok
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-doctor     # all ok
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
uv run --frozen --no-dev panoptibot-watchdog          # prints failing=[]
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
docker compose run --rm panoptibot uv run --frozen --no-dev panoptibot-init-db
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

## Analysis store (spec 2, stage 1; run 2026-12-17)

Before migrating, take a dump outside the nightly rotation and prove that it restores. The rehearsal on a restored
copy of production (405k messages) measured:

- the migration in 22 ms;
- the trigger overhead on a 205k-row bulk update at about 15%;
- the rollback below, which leaves observations unchanged.

```bash
cd /opt/panoptibot && umask 077
docker compose exec -T postgres pg_dump -Fc -U panoptibot_app panoptibot > backups/panoptibot-$(date +%F)-predeploy.dump
# restore it into a scratch postgres:17 (not this one), compare table counts, then mirror: rsync -a backups/ <remote>
```

On the bot host, add `ANALYSIS_DB_PASSWORD` to `.env` (generated, never printed), check out the release, build,
migrate, and only then restart the bot. The old bot keeps running during the migration. `lock_timeout` makes the
migration give up rather than queue message writes behind it if a long transaction holds `messages`. The migration
is one transaction, so a failure leaves nothing behind.

```bash
docker compose build panoptibot
docker compose run --rm -e PGOPTIONS='-c lock_timeout=5s' panoptibot uv run --frozen --no-dev panoptibot-init-db
#   applied_migrations=['003_analysis.sql'] ml_role=ok analysis_role=ok
docker compose up -d panoptibot
```

On the GPU host, in the checkout the watchdog uses, write `.env.analysis` (mode 600, gitignored), check, and install
the nightly timer. In stage 1 the nightly run records an empty run, which beats the `analysis` heartbeat. Once that
heartbeat has been seen, the watchdog alerts if it goes more than 26 hours without a new one.

```bash
cat > .env.analysis <<'ENVFILE'
ANALYSIS_DATABASE_URL=postgresql://panoptibot_analysis:<ANALYSIS_DB_PASSWORD>@<bot-host>:5432/panoptibot
QDRANT_URL=http://<bot-host>:6333
QDRANT_API_KEY=<QDRANT_API_KEY>
ENVFILE
chmod 600 .env.analysis
uv run --frozen --no-dev panoptibot-analysis check      # every line ok
cp deploy/systemd/panoptibot-analysis.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-analysis.timer
systemctl --user start panoptibot-analysis.service   # first run now; /health shows the analysis heartbeat
```

Rollback, which removes all analysis state and leaves observations untouched:

```sql
BEGIN;
DROP SCHEMA analysis CASCADE;  -- also drops the triggers on public.messages, which depend on its functions
DELETE FROM schema_migrations WHERE name = '003_analysis.sql';
DELETE FROM heartbeat WHERE service = 'analysis';
COMMIT;
DROP OWNED BY panoptibot_analysis; DROP ROLE panoptibot_analysis;
```

Then disable `panoptibot-analysis.timer` on the GPU host and redeploy the previous release of the bot.

## Analysis pipeline (spec 2, stage 2; migration run 2026-12-17)

Migration 004 adds the backfill seam and phase B cursor to `analysis.containers`. Deploy it like 003: dump, build,
`init-db` with `lock_timeout`, restart. It added three columns to an empty table.

On the GPU host, install the analysis extra (torch, transformers, igraph, leidenalg) and add the pipeline settings
to `.env.analysis`. `GPU_RUN` makes the embedding and graph steps a separate gpuq job on one GPU; the LLM is reached
through llama-swap, which reserves its own GPU.

```bash
git pull && uv sync --frozen --no-dev --extra analysis
cat >> .env.analysis <<'ENVFILE'
LLM_ENDPOINT=http://<llama-swap>/v1
LLM_MODEL=Qwen4-35B-A3B
LLM_CONCURRENCY=4
CONTAINER_CONCURRENCY=4
GPU_RUN=gpuq -L pb-derive -G 1
HF_HOME=<shared Hugging Face cache>
HF_HUB_OFFLINE=1
ENVFILE
cp deploy/systemd/panoptibot-analysis.service ~/.config/systemd/user/ && systemctl --user daemon-reload
uv run --frozen --no-dev --extra analysis panoptibot-analysis check   # now also checks the LLM endpoint
```

The nightly run assigns nothing until a backfill starts a container, so the timer is safe to leave on. Validate in
this order, reading `panoptibot-analysis stats` (counts only) after each step:

1. `experiments/disentangle/prod_check.py irc` (gate: pooled exact-match F1 of at least 55.6) and
   `prod_check.py discord-sample1` to `sample3` (diagnostics), in the lab.
2. One bounded live window: `panoptibot-analysis backfill --container <id> --phase-a-days 1 --phases a --budget 2`.
3. Only then the full backfill, in nightly budgets: `panoptibot-analysis backfill --budget <hours>`. As decided
   2026-12-17, the nightly unit instead runs `nightly --budget 3 --backfill a`: every channel's last 30 days, the
   older archive (phase B) not yet.

Rollback of the pipeline's data, keeping the schema: stop the timer, then
`TRUNCATE analysis.runs, analysis.containers, analysis.conversations CASCADE` as the owner, and delete the
`pb_messages` collection in Qdrant. Rollback of migration 004: drop its three columns and its `schema_migrations` row.

## Corrections, audit and `/recall` (spec 2, stages 3 and 4; deployed 2026-12-17)

Migration 005 retypes relations (judged `continues`, `references`, `recurring_topic`, `similar`; unjudged
`candidate`), drops the old rule's run relations and marks active conversations stale, so the next run recomputes
them. Migration 006 adds `analysis.apply_correction` and `analysis.reapply_corrections` and the audit columns. Deploy
both like 003: dump, build, `init-db` with `lock_timeout`, restart. The bot gains `/corrections` and `/recall`.

GPU host: add to `.env.analysis`, install the units, start the embedding service:

```bash
cat >> .env.analysis <<'ENVFILE'
EMBED_BIND=127.0.0.1
EMBED_PORT=8460
EMBED_TOKEN=<random, shared with the bot>
AUDIT_MODEL=GLM-5.3-Flash
AUDIT_GPU_RUN=gpuq -L pb-audit -G 2
ENVFILE
cp deploy/systemd/panoptibot-{embed.service,audit.service,audit.timer} ~/.config/systemd/user/
cp deploy/systemd/panoptibot-analysis.service ~/.config/systemd/user/   # now: nightly --budget 3 --backfill a
systemctl --user daemon-reload && systemctl --user enable --now panoptibot-embed.service panoptibot-audit.timer
```

The embedding service runs on the CPU (it loads Qwen3-Embedding-4B on the first query and unloads it after 20 idle
minutes), so it never holds a GPU outside gpuq. It listens on loopback only: the tailnet allows only SSH from the
bot host to the GPU host, and the bot host's firewall drops container-to-host traffic, so the bot reaches it through
the `embed-tunnel` compose service (alpine with openssh-client, profile `recall`). Bot host `.env`:

```bash
COMPOSE_PROFILES=recall
GPU_SSH=<user>@<gpu-host tailscale address>
EMBED_URL=http://embed-tunnel:8460
EMBED_TOKEN=<the same token>
```

Check from the bot container that a synthetic query returns a 2560-dimension vector and a wrong token gets 401.
The audit runs inside a two-GPU gpuq job and loads GLM-5.3 through llama-swap; it writes proposals only, which
admins review with `/corrections list`.

Rollback: `docker compose --profile recall stop embed-tunnel`, disable `panoptibot-embed.service` and
`panoptibot-audit.timer`, and redeploy the previous bot release; migrations 005 and 006 can stay (their functions
are idle without accepted corrections).

## Weekly Observer and the analytical reports (private drafts, 2026-12-27)

Migration 007 adds the `v_channels` view. Deploy it like 003: dump, build, `init-db` with `lock_timeout`, restart.
On the GPU host, add `OBSERVER_DIR=<private directory>` and `SERVER_TZ=<the server's time zone>` to
`.env.analysis` and run `uv sync --frozen --no-dev --extra analysis`, which adds matplotlib and wordfreq.

```bash
panoptibot-analysis observer build --week 2026-W52          # or several --week, oldest first; loads Qwen4 once
panoptibot-analysis observer drop --week 2026-W52 --item KEY --note "why"
panoptibot-analysis observer regenerate --week 2026-W52 --item KEY --note "what to change"
panoptibot-analysis observer edit --week 2026-W52 --item KEY --text-file section.txt
panoptibot-analysis observer approve --week 2026-W52 --who <admin>   # records approval; posts nothing
panoptibot-analysis lore | chronicle | atlas                 # private reports, no model, about 30 s each
```

Open `OBSERVER_DIR/index.html` through an SSH tunnel or copy the HTML pages to a private machine (they are
self-contained; the JSON files need not move):

```bash
umask 077; rsync -a --chmod=D700,F600 --include='*/' --include='*.html' --exclude='*' --exclude='chronicle/' \
  <user>@<gpu-host>:<lab>/private/observer <user>@<gpu-host>:<lab>/private/audit_probe ~/panoptibot-private/
```

They contain message text. Review marks made on a page are saved as a file and stored with
`observer notes --week W --file F --who NAME` on the GPU host. `lore --classify` asks the local model, once per
expression, whether it is known outside the server (only the expression is sent) and caches the answers in
`OBSERVER_DIR/lore_known.json`. No timer is installed, and building issues stays manual until the admins have
reviewed drafts.

## Audit in context, stage 0, review notes (2026-12-28)

- The 142 audit split proposals were set to `obsolete` as the owner, with `args.obsoleted` holding the previous
  status, time and reason; their audit rows are untouched. The ids are in `backups/` as a CSV. To undo:
  `UPDATE analysis.corrections SET status = 'proposed', decided_at = NULL, args = args - 'obsoleted'
  WHERE args ? 'obsoleted'`.
- The GPU-host checkout runs the coherence audit in context from the next weekly run (no migration).
- Migration 008 (`analysis.obsolete_proposals`) deployed 2026-12-28 like 007, after a dump that was restored into a
  throwaway `postgres:17` with identical table counts. Rollback: `DROP FUNCTION analysis.obsolete_proposals(bigint[])`
  and delete its `schema_migrations` row (nothing else depends on it), and `docker tag` the `rollback-b52cf81` image.
- Expansion stages run from the nightly unit: `deploy/analysis-night.sh` runs the nightly run, then
  `backfill --phases ab --from $STAGE_FROM` with what is left of the 3-hour budget. `STAGE_FROM` is set only in the
  drop-in `~/.config/systemd/user/panoptibot-analysis.service.d/stage.conf` on the GPU host (stage 1:
  `2026-10-01T00:00:00+09:00`). To suspend: `touch ~/.panoptibot-stage-paused`; to end: remove the drop-in and
  `systemctl --user daemon-reload`.
- The offline review document: `observer bundle` writes `OBSERVER_DIR/review-bundle.html`; copy that one file to a
  private machine.
- Review notes: save a page's marks as a file, copy it to the GPU host, and run `panoptibot-analysis notes --file F
  --who NAME`. `observer second-opinion --week W ...` loads Qwen4 (one GPU) for about 550 thinking calls over the
  five drafts; run it when a GPU is free.

## `/recall` narrowing and the container start (deployed 2026-12-28)

No migration. The bot image was rebuilt from b52cf81 (the recall hints of 5c8062c, and a container that starts
with `uv run --frozen --no-dev`, so it no longer downloads the dev dependency group at every start). Verified in
the running container by driving the registered command with fake interactions: refused for a non-admin and
outside the admin channel, four cards for a plain query, narrowed for a query naming an active member and a
date, and the unnarrowed results for a name that matches nothing. Rollback: the previous images are tagged
`panoptibot-prod-panoptibot:rollback-32bd91c` and `:3a23e31`; `docker tag` one back to `:latest` and
`docker compose up -d panoptibot`.

## Spec 1 is done when

- The full history is backfilled for all in-scope channels (the `/health` line `backfill: X/Y channels done` reads Y/Y).
- The failure drill passed.
- The gate is open under the approved `scope.local.toml`.
- 7 days of live running pass with no unexplained watchdog alerts.
