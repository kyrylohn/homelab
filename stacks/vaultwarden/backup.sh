#!/usr/bin/env bash
# Daily Vaultwarden backup: consistent SQLite snapshot + keys/attachments -> ~/Backups/vaultwarden
set -euo pipefail
export PATH=/opt/homebrew/bin:$PATH
DEST=$HOME/Backups/vaultwarden
KEEP_DAYS=30
mkdir -p "$DEST" && chmod 700 "$DEST"
STAMP=$(date +%Y%m%d_%H%M%S)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

docker exec vaultwarden sh -c 'rm -f /data/db_*.sqlite3 && /vaultwarden backup >/dev/null'
SNAP=$(docker exec vaultwarden sh -c 'ls /data/db_*.sqlite3' | head -1)
mkdir "$TMP/vw"
docker cp "vaultwarden:$SNAP" "$TMP/vw/db.sqlite3"
for p in rsa_key.pem config.json attachments sends; do
  if docker exec vaultwarden test -e "/data/$p"; then
    docker cp "vaultwarden:/data/$p" "$TMP/vw/"
  fi
done
docker exec vaultwarden rm -f "$SNAP"

umask 077
tar -czf "$DEST/vaultwarden_$STAMP.tar.gz" -C "$TMP" vw
find "$DEST" -name 'vaultwarden_*.tar.gz' -mtime +"$KEEP_DAYS" -delete
echo "$(date -Iseconds) ok $DEST/vaultwarden_$STAMP.tar.gz"
