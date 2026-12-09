#!/usr/bin/env bash
# Nightly Postgres dump, keep 14, mirror to the GPU host. Qdrant is rebuildable and not backed up.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; [[ -f .env ]] && source .env; set +a
dest="${BACKUP_DIR:-$PWD/backups}"
mkdir -p "$dest"
file="$dest/panoptibot-$(date +%F).dump"
docker compose exec -T postgres pg_dump -Fc -U panoptibot_app panoptibot > "$file.tmp"
mv "$file.tmp" "$file"
ls -1t "$dest"/panoptibot-*.dump | tail -n +15 | xargs -r rm --
if [[ -n "${BACKUP_REMOTE:-}" ]]; then
  rsync -a --delete "$dest"/ "$BACKUP_REMOTE"
fi
echo "backup ok: $file"
