#!/bin/bash
# firm-offsite-backup.sh — nightly encrypted restic backup to Backblaze B2.
# Installed 2026-12-31 by Muse (Firm Phase 1 item 6 preparation).
# Cap-aware revision 2026-12-31 by Muse: B2 free-tier daily caps
# (2,500 Class B + 1 GB downloads/day, reset 00:00 GMT) return 403
# "cap exceeded"; restic otherwise retries every blob for hours and the
# daily unit then sits failed (jobs /api/health 503) until the next run.
# Now: the first cap error stops restic promptly and the script exits 75,
# which the unit declares SuccessExitStatus=75 — systemd/jobs show the run
# as degraded, not failed, the next timer run is unaffected, and no
# Healthchecks success ping is sent (drop-in requires EXIT_STATUS=0), so a
# persistently capped backup still dead-man alerts. Real errors (auth,
# corruption, local staging) still exit non-zero and fail the unit.
# B2 transaction diet: local restic cache always on (HOME/XDG), no
# snapshots probe/listing, one `cat config` preflight, larger packs, and
# `restic check` weekly (marker-based, staggered per host) instead of
# daily — check bypasses the cache and re-downloads index/trees.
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

ENV_FILE="${FIRM_OFFSITE_ENV_FILE:-/root/firm-offsite-backup.env}"
STATE_DIR="${FIRM_OFFSITE_STATE_DIR:-/var/lib/firm-offsite-backup}"
STAGE="$STATE_DIR/staging"
RESTIC_BIN="${RESTIC_BIN:-restic}"
CAP_EXIT=75
CHECK_INTERVAL_SEC=$((7 * 24 * 3600))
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
# Restic cache (index/trees) must persist across runs: without HOME set,
# systemd runs had no cache and every invocation re-downloaded index and
# parent-snapshot trees from B2, burning the daily Class B/download caps.
export HOME=/root XDG_CACHE_HOME=/root/.cache
# Fewer, larger packs = fewer B2 objects to list/download on check/prune.
export RESTIC_PACK_SIZE="${RESTIC_PACK_SIZE:-16}"
PROFILE="${FIRM_PROFILE:-a1}"
INCLUDE_WORKSPACES="${INCLUDE_WORKSPACES:-0}"
mkdir -p "$STATE_DIR" /root/.cache
chmod 700 "$STATE_DIR"

# Run restic, streaming output to the journal. On the first B2 cap error,
# terminate restic immediately (its internal per-blob retries would
# otherwise hammer a hard daily cap for hours) and return CAP_EXIT.
# FIRM_RESTIC_QUIET=1 suppresses stdout (preflight config dump).
run_restic() {
  FIRM_RESTIC_QUIET="${FIRM_RESTIC_QUIET:-0}" python3 - "$RESTIC_BIN" "$@" <<'PYEOF'
import os, signal, subprocess, sys
quiet = os.environ.get("FIRM_RESTIC_QUIET") == "1"
proc = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, start_new_session=True)
cap = False
tail = b""
buffered = b""
while True:
    chunk = os.read(proc.stdout.fileno(), 65536)
    if not chunk:
        break
    if quiet:
        buffered = (buffered + chunk)[-65536:]
    else:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    window = (tail + chunk).lower()
    tail = window[-64:]
    # Cap errors arrive in two shapes: Load retries carry the full
    # "...cap exceeded" text, but Stat/Delete strip it to a bare
    # "b2_download_file_by_name: 403:" (seen on cat config preflight).
    # A genuine permission 403 would also defer — still visible as
    # degraded + no success ping, never silently masked.
    if (b"cap exceeded" in window
            or b"b2_download_file_by_name: 403" in window
            or b"download bandwidth or transaction" in window):
        cap = True
        break
if cap:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()
    print("[firm-offsite-backup] WARNING: Backblaze B2 daily cap exceeded; "
          "deferring to the next scheduled run (caps reset 00:00 GMT). "
          "Backup NOT completed, no success ping.", flush=True)
    sys.exit(75)
rc = proc.wait()
if quiet and rc != 0 and buffered:
    # Surface the error detail that quiet mode suppressed on success.
    sys.stdout.buffer.write(buffered)
    sys.stdout.buffer.flush()
sys.exit(rc)
PYEOF
}

# Restic call that must succeed: cap -> mark deferred, exit CAP_EXIT
# (degraded, not failed); any other error propagates and fails the unit.
must_restic() {
  local rc=0
  run_restic "$@" || rc=$?
  if [ "$rc" -eq "$CAP_EXIT" ]; then
    date +%s > "$STATE_DIR/cap-deferred"
    exit "$CAP_EXIT"
  fi
  return "$rc"
}

# --- Preflight: one cheap config download before staging anything. ---
# Distinguishes "repo exists" from first-run init without a snapshots
# listing, and fails fast (deferred) on a capped day. A non-cap failure
# on an already-initialised repo is a real error: never try to re-init.
preflight_rc=0
FIRM_RESTIC_QUIET=1 run_restic cat config || preflight_rc=$?
if [ "$preflight_rc" -eq "$CAP_EXIT" ]; then
  date +%s > "$STATE_DIR/cap-deferred"
  exit "$CAP_EXIT"
elif [ "$preflight_rc" -ne 0 ]; then
  if [ -e "$STATE_DIR/repo-initialised" ]; then
    log "ERROR: restic cat config failed (rc=$preflight_rc) on an initialised repo; not re-initialising"
    exit "$preflight_rc"
  fi
  log "initialising restic repo $RESTIC_REPOSITORY"
  must_restic init
fi
touch "$STATE_DIR/repo-initialised"

# A previous cap-killed run may have left a lock it could not remove
# (lock removal itself is a capped B2 download). Clear stale locks only
# (restic unlock without --remove-all) on the recovery run.
if [ -e "$STATE_DIR/cap-deferred" ]; then
  log "previous run was cap-deferred; clearing any stale restic locks"
  unlock_rc=0
  run_restic unlock || unlock_rc=$?
  if [ "$unlock_rc" -eq "$CAP_EXIT" ]; then
    date +%s > "$STATE_DIR/cap-deferred"
    exit "$CAP_EXIT"
  elif [ "$unlock_rc" -ne 0 ]; then
    log "WARNING: restic unlock rc=$unlock_rc; continuing, backup will fail loudly if still locked"
  fi
  rm -f "$STATE_DIR/cap-deferred"
fi

# --- Staging + path selection (after preflight, so capped days are cheap) ---
rm -rf "$STAGE"; mkdir -p "$STAGE/db" "$STAGE/paperclip"
chmod 700 "$STATE_DIR" "$STAGE"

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
    # SnappyMail relocated to micro-2 2027-01-02; covered by micro2 profile
    # (/opt/snappymail), not the stale a1 copy under authelia/data/snappymail.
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
elif [ "$PROFILE" = "micro2" ]; then
  # SnappyMail data + compose (relocated from a1 2027-01-02).
  PATHS+=("$STAGE" /opt/snappymail /etc/systemd/system)
else
  log "unknown FIRM_PROFILE=$PROFILE"; exit 1
fi

log "backing up profile=$PROFILE paths=${#PATHS[@]} workspace_tarballs=${#WS_PATHS[@]}"
must_restic backup --compression auto --tag firm-offsite --tag "$PROFILE" \
  "${EXCLUDES[@]}" "${PATHS[@]}"
if [ "${#WS_PATHS[@]}" -gt 0 ]; then
  # Separate snapshot/retention: tarballs are ~2GiB/day of churn; keep-last 3
  # bounds B2 use (~6GiB) inside the 10GB free tier.
  must_restic backup --compression auto --tag firm-workspaces --tag "$PROFILE" \
    "${WS_PATHS[@]}"
  must_restic forget --tag firm-workspaces --keep-last 3 --prune
fi
must_restic forget --tag firm-offsite --keep-daily 7 --keep-weekly 4 \
  --keep-monthly 3 --prune

# Integrity check weekly, not daily: `restic check` bypasses the local
# cache and re-downloads index/trees, a large share of the daily caps.
# Marker-based so a cap-deferred check retries the next day, and the two
# hosts' markers are seeded days apart so checks do not share a cap day.
now=$(date +%s)
last_check=0
[ -r "$STATE_DIR/last-check" ] && last_check=$(cat "$STATE_DIR/last-check" 2>/dev/null || echo 0)
case "$last_check" in (*[!0-9]*|'') last_check=0;; esac
if [ $((now - last_check)) -ge "$CHECK_INTERVAL_SEC" ]; then
  log "running weekly restic check"
  check_rc=0
  run_restic check || check_rc=$?
  if [ "$check_rc" -eq "$CAP_EXIT" ]; then
    # Snapshot + retention already succeeded; check stays due tomorrow.
    log "WARNING: weekly check cap-deferred; will retry next run"
  elif [ "$check_rc" -ne 0 ]; then
    log "ERROR: restic check failed rc=$check_rc"
    exit "$check_rc"
  else
    date +%s > "$STATE_DIR/last-check"
  fi
else
  log "skipping restic check (last clean check $(( (now - last_check) / 86400 ))d ago, weekly)"
fi

date +%s > "$STATE_DIR/last-success"
log "done profile=$PROFILE"
