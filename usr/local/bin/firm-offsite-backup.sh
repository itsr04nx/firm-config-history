#!/bin/bash
# firm-offsite-backup.sh — nightly encrypted restic backup to Backblaze B2.
# Installed 2026-12-31 by Muse (Firm Phase 1 item 6 preparation).
# Credentials come ONLY from /root/firm-offsite-backup.env (root-only, 600):
#   B2_ACCOUNT_ID     Backblaze B2 keyID
#   B2_ACCOUNT_KEY    Backblaze B2 applicationKey
#   RESTIC_REPOSITORY b2:<bucket>:a1   (or b2:<bucket>:micro1 on micro-1)
#   RESTIC_PASSWORD   restic repo encryption password (store a copy offline!)
#   FIRM_PROFILE      a1 | micro1
#   INCLUDE_WORKSPACES 0 (default) | 1 = also back up *_latest workspace tarballs
# The script refuses to run while any value is still a CHANGE_ME placeholder,
# so the timer can be enabled only after real credentials are in place.
set -euo pipefail

ENV_FILE=/root/firm-offsite-backup.env
STAGE=/var/lib/firm-offsite-backup/staging
log() { echo "[firm-offsite-backup] $*"; }

[ -r "$ENV_FILE" ] || { log "missing $ENV_FILE"; exit 1; }
# shellcheck disable=SC1090
set -a; . "$ENV_FILE"; set +a
for v in B2_ACCOUNT_ID B2_ACCOUNT_KEY RESTIC_REPOSITORY RESTIC_PASSWORD; do
  val="${!v:-}"
  if [ -z "$val" ] || [ "$val" != "${val#CHANGE_ME}" ]; then
    log "$v is unset or still a placeholder in $ENV_FILE; refusing to run"
    exit 1
  fi
done
export B2_ACCOUNT_ID B2_ACCOUNT_KEY RESTIC_REPOSITORY RESTIC_PASSWORD
export HOME=/root  # restic cache under /root/.cache, speeds repeat runs
PROFILE="${FIRM_PROFILE:-a1}"
INCLUDE_WORKSPACES="${INCLUDE_WORKSPACES:-0}"

rm -rf "$STAGE"; mkdir -p "$STAGE/db" "$STAGE/paperclip"
chmod 700 /var/lib/firm-offsite-backup "$STAGE"

sqlite_backup() { # src dest-name — consistent online backup, no WAL sidecars
  [ -f "$1" ] || { log "skip missing $1"; return 0; }
  sqlite3 "file:$1?mode=ro" ".backup $STAGE/db/$2"
  log "sqlite backup $2 ($(du -h "$STAGE/db/$2" | cut -f1))"
}

PATHS=()
WS_PATHS=()
EXCLUDES=(--exclude '*.bak*' --exclude '*_backup*' --exclude '.cache'
          --exclude '*/run-logs' --exclude '*/mail-logs' --exclude '*.db-wal'
          --exclude '*.db-shm' --exclude '*/locks')

if [ "$PROFILE" = "a1" ]; then
  WS=/home/ubuntu/Workspace
  sqlite_backup "$WS/authelia/data/lldap/users.db" lldap-users.db
  sqlite_backup "$WS/authelia/config/authelia.db" authelia.db
  sqlite_backup "$WS/uptime-kuma/data/kuma.db" kuma.db
  # Paperclip: newest hourly SQL dump (live embedded-PG dir is excluded)
  latest_dump=$(ls -t "$WS"/paperclip/data/.paperclip/instances/default/data/backups/paperclip-*.sql.* 2>/dev/null | grep -v sha256 | head -1 || true)
  [ -n "$latest_dump" ] && cp -a "$latest_dump" "$latest_dump.sha256" "$STAGE/paperclip/" 2>/dev/null || cp -a "$latest_dump" "$STAGE/paperclip/"
  log "paperclip dump: $(basename "${latest_dump:-none}")"
  PATHS+=(
    "$STAGE"
    "$WS/paperclip/data/instances/default/config.json"
    "$WS/paperclip/data/instances/default/secrets"
    "$WS/paperclip/data/instances/default/companies"
    "$WS/paperclip/data/instances/default/projects"
    "$WS/paperclip/data/instances/default/skills"
    "$WS/paperclip/data/instances/default/workspaces"
    "$WS/paperclip/data/instances/default/data/storage"
    "$WS/authelia/config"
    "$WS/authelia/data/lldap/lldap_config.toml"
    "$WS/authelia/data/dms/mail-data"
    "$WS/authelia/data/dms/mail-state"
    "$WS/authelia/data/dms/config"
    "$WS/authelia/data/snappymail"
    "$WS/authelia/nginx/default.conf"
    "$WS/authelia/nginx/snippets"
    "$WS/authelia/nginx/ssl"
    "$WS/authelia/nginx/portal"
    "$WS/authelia/nginx/avatars"
    "$WS/portainer/data"
    /home/ubuntu/Memory
    /var/lib/firm-config-history
    /etc/systemd/system
  )
  EXCLUDES+=(--exclude "$WS/authelia/config/authelia.db")
  if [ "$INCLUDE_WORKSPACES" = "1" ]; then
    # Resolve *_latest symlinks: restic would otherwise store only the links.
    for f in /home/ubuntu/Backups/user-workspaces/*_latest.tar.zst; do
      [ -e "$f" ] && WS_PATHS+=("$(readlink -f "$f")")
    done
  fi
elif [ "$PROFILE" = "micro1" ]; then
  sqlite_backup /home/ubuntu/ai-gateway/data/gateway.db gateway.db
  sqlite_backup /home/ubuntu/mailpit/data/mailpit.db mailpit.db
  PATHS+=("$STAGE" /home/ubuntu/ai-gateway/data/rf_router.json
          /home/ubuntu/ai-gateway/docker-compose.yml /etc/systemd/system)
else
  log "unknown FIRM_PROFILE=$PROFILE"; exit 1
fi

# Initialise the encrypted repo on first real run.
if ! restic snapshots >/dev/null 2>&1; then
  log "initialising restic repo $RESTIC_REPOSITORY"
  restic init
fi

log "backing up profile=$PROFILE paths=${#PATHS[@]} workspace_tarballs=${#WS_PATHS[@]}"
restic backup --compression auto --tag firm-offsite --tag "$PROFILE" \
  "${EXCLUDES[@]}" "${PATHS[@]}"
if [ "${#WS_PATHS[@]}" -gt 0 ]; then
  # Separate snapshot/retention: tarballs are ~2GiB/day of churn; keep-last 3
  # bounds B2 use (~6GiB) inside the 10GB free tier.
  restic backup --compression auto --tag firm-workspaces --tag "$PROFILE" \
    "${WS_PATHS[@]}"
  restic forget --tag firm-workspaces --keep-last 3 --prune
fi
restic forget --tag firm-offsite --keep-daily 7 --keep-weekly 4 \
  --keep-monthly 3 --prune
restic check
log "done; latest snapshots:"
restic snapshots --latest 3
