#!/usr/bin/env bash
# Nightly Postgres dump, keep 14, mirror to the GPU host. Qdrant is rebuildable and not backed up.
umask 077
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; [[ -f .env ]] && source .env; set +a
dest="${BACKUP_DIR:-$PWD/backups}"
mkdir -p "$dest"
file="$dest/panoptibot-$(date +%F).dump"
trap 'rm -f "$file.tmp"' EXIT
docker compose exec -T postgres pg_dump -Fc -U panoptibot_app panoptibot > "$file.tmp"
[[ -s "$file.tmp" ]] || { echo "backup failed: empty dump" >&2; exit 1; }
mv "$file.tmp" "$file"
ls -1t "$dest"/panoptibot-*.dump | tail -n +15 | xargs -r rm --
if [[ -n "${BACKUP_REMOTE:-}" ]]; then
  # No --delete: an emptied local directory must not wipe the only off-host copy.
  rsync -a "$dest"/ "$BACKUP_REMOTE"
  # Prune remote copies older than 15 days instead. BACKUP_REMOTE is host:path.
  ssh "${BACKUP_REMOTE%%:*}" find "'${BACKUP_REMOTE#*:}'" -name "'panoptibot-*.dump'" -mtime +15 -delete
fi
echo "backup ok: $file"
