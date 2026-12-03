#!/usr/bin/env bash
# Backrest pre-backup hook: consistent dumps of data that lives in Colima named volumes
# (invisible to restic on the Mac) -> ~/Backups/docker. Files are overwritten each run;
# history is kept by restic. A non-zero exit cancels the snapshot.
# Vaultwarden and Paperless have their own scripts (../vaultwarden/backup.sh, ../paperless/backup.sh).
set -euo pipefail
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
DEST=$HOME/Backups/docker
mkdir -p "$DEST" && chmod 700 "$DEST"
umask 077
# temp dir must be under $HOME: only the home dir is shared with the Colima VM
mkdir -p "$HOME/Backups"
TMP=$(mktemp -d "$HOME/Backups/.backrest-tmp.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
SQLITE=homelab-sqlite:local   # alpine + sqlite, built from Dockerfile.sqlite
log() { echo "$(date '+%F %T') $*"; }

# SQLite dumps to integrity-check at the end
DBS=()

# Obsidian LiveSync (CouchDB): .couch files are append-only, a hot copy is safe
docker run --rm -v obsidian_data:/v:ro -v "$TMP:/out" "$SQLITE" tar -czf /out/couchdb.tar.gz -C /v .
mv "$TMP/couchdb.tar.gz" "$DEST/obsidian-couchdb.tar.gz"
log "couchdb ok"

# wg-easy: SQLite config DB (clients, keys, settings) + generated wg0.conf
docker run --rm -v wg-easy_wg-data:/v -v "$TMP:/out" "$SQLITE" sh -c \
  'sqlite3 /v/wg-easy.db ".backup /out/wg-easy.db" && sqlite3 /out/wg-easy.db "pragma journal_mode=delete" >/dev/null && cp /v/wg0.conf /out/'
mkdir -p "$DEST/wg-easy" && mv "$TMP/wg-easy.db" "$TMP/wg0.conf" "$DEST/wg-easy/"
DBS+=("$DEST/wg-easy/wg-easy.db")
log "wg-easy ok"

# Pi-hole: Teleporter export (settings, lists, clients, local DNS); restore via web UI
docker exec pihole sh -c 'rm -f /tmp/pi-hole_*teleporter*.zip; cd /tmp && pihole-FTL --teleporter >/dev/null'
Z=$(docker exec pihole sh -c 'ls /tmp/pi-hole_*teleporter*.zip' | head -1)
docker cp "pihole:$Z" "$DEST/pihole-teleporter.zip" && docker exec pihole rm -f "$Z"
log "pihole ok"

# Caddy: ACME account + wildcard cert (re-issuable, but saves rate limits)
docker run --rm -v caddy_caddy-data:/v:ro -v "$TMP:/out" "$SQLITE" tar -czf /out/caddy.tar.gz -C /v .
mv "$TMP/caddy.tar.gz" "$DEST/caddy-data.tar.gz"
log "caddy ok"

# Uptime Kuma: native on the Mac, so no container is needed for the dump
mkdir -p "$DEST/uptime-kuma"
sqlite3 "$HOME/uptime-kuma/data/kuma.db" ".backup $DEST/uptime-kuma/kuma.db"
sqlite3 "$DEST/uptime-kuma/kuma.db" "pragma journal_mode=delete" >/dev/null
DBS+=("$DEST/uptime-kuma/kuma.db")
log "uptime-kuma ok"

# Generic online SQLite backup for additional apps: "name:docker-volume:db-file".
# An entry is skipped while its volume does not exist.
SQLITE_APPS=(
  "example-app:example-app_data:app.sqlite"
)
for entry in "${SQLITE_APPS[@]}"; do
  IFS=: read -r name vol file <<<"$entry"
  docker volume inspect "$vol" >/dev/null 2>&1 || { log "$name skipped (no volume $vol)"; continue; }
  docker run --rm -v "$vol:/v" -v "$TMP:/out" "$SQLITE" sh -c \
    "sqlite3 /v/$file \".backup /out/$file\" && sqlite3 /out/$file \"pragma journal_mode=delete\" >/dev/null"
  mkdir -p "$DEST/$name" && mv "$TMP/$file" "$DEST/$name/"
  DBS+=("$DEST/$name/$file")
  log "$name ok"
done

# Integrity check of the SQLite dumps
for db in "${DBS[@]}"; do
  [ "$(sqlite3 "$db" 'pragma integrity_check')" = ok ] || { log "integrity FAILED: $db"; exit 1; }
  [ "$(sqlite3 "$db" 'select count(*) from sqlite_master')" -gt 0 ] || { log "empty dump: $db"; exit 1; }
done
# files created inside containers ignore our umask
chmod -R go-rwx "$DEST"
log "all dumps ok"
