#!/usr/bin/env bash
# mailstack-reconcile.sh — safe watchman for the Authelia ingress stack.
#
# Rewritten 2026-12-14 after the 01:45 outage: the old version ran
#   docker compose up -d --remove-orphans
#   docker compose restart nginx   (whenever auth != 200)
# every 120 seconds. A normal Authelia 403 ("not logged in") was read as a stale
# upstream, so the front door was restarted on a client error and the stack was
# recreated under load. That is never allowed here.
#
# Rules of this script:
#   * Read-only unless a container is genuinely STOPPED (exited/created/dead).
#   * Never `docker compose up`, never `docker compose restart`, never `down`.
#   * Recovery is only `docker start <container>` (idempotent, no config change),
#     at most once per container per 10 minutes.
#   * HTTP 2xx/3xx/401/403 are HEALTHY: Authelia answers a login challenge, not
#     an error. Only a 5xx or no response at all is degraded.
#   * Degraded exits 2 so `systemctl --failed` / monitoring sees it. It does not
#     try to heal by restarting the ingress.
#
# Usage: mailstack-reconcile.sh [--dry-run]

set -uo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:$PATH

PROJECT=/home/ubuntu/Workspace/authelia
STATE=/var/lib/mailstack-reconcile
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

mkdir -p "$STATE" 2>/dev/null || true
TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
status=0

log() { logger -t mailstack "$*"; }

# --- 1. container state -------------------------------------------------------
check_container() {
  local name="$1" state last now prev
  state=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
  case "$state" in
    running) return 0 ;;
    exited|created|dead)
      last="$STATE/$name.last-start"
      now=$(date +%s)
      prev=0
      [ -f "$last" ] && prev=$(cat "$last" 2>/dev/null || echo 0)
      if [ $((now - prev)) -lt 600 ]; then
        log "container $name is $state; start already attempted recently - not retrying (escalate)"
        return 2
      fi
      if [ "$DRY_RUN" = "1" ]; then
        log "dry-run: would docker start $name (state=$state)"
        return 2
      fi
      log "container $name is $state - docker start $name (single container, no compose)"
      if docker start "$name" >/dev/null 2>&1; then
        echo "$now" > "$last"
        sleep 4
        state=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
        if [ "$state" = "running" ]; then
          log "container $name recovered (running)"
          return 0
        fi
      fi
      log "container $name did NOT recover (state=$state) - escalate, do not recreate"
      return 2
      ;;
    missing)
      log "container $name is missing - stack is not deployed; escalate, do not create"
      return 2
      ;;
    restarting)
      log "container $name is crash-looping - escalate with logs; do not restart the stack"
      return 2
      ;;
    *)
      log "container $name state=$state - escalate"
      return 2
      ;;
  esac
}

for c in authelia-redis authelia authelia-nginx; do
  check_container "$c" || status=2
done

# --- 2. Redis must be reachable from other containers (not loopback-only) -----
if docker inspect -f '{{.State.Status}}' authelia-redis 2>/dev/null | grep -qx running; then
  listen=$(docker exec authelia-redis netstat -tln 2>/dev/null | awk '$4 ~ /:6379$/ {print $4; exit}')
  case "$listen" in
    0.0.0.0:6379|*\[::\]:6379|:::6379) : ;;
    "")
      log "redis is running but not listening on 6379 - escalate (do not edit compose unattended)"
      status=2
      ;;
    *)
      log "redis listens only on $listen (loopback?) - SSO will fail; escalate"
      status=2
      ;;
  esac
fi

# --- 3. ingress HTTP probe ----------------------------------------------------
# 2xx/3xx/401/403 = serving. 5xx/000 = degraded.
code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 \
  --resolve auth.rohan.run.place:443:127.0.0.1 https://auth.rohan.run.place/ 2>/dev/null)
code=${code:-000}
case "$code" in
  2??|3??|401|403) : ;;
  000|5??)
    log "ingress DEGRADED (auth=$code) - NOT restarting nginx; inspect: docker logs --since 10m authelia-nginx; docker ps"
    status=2
    ;;
  *)
    log "ingress returned unexpected auth=$code - recording, not restarting"
    status=2
    ;;
esac

# --- 4. authelia <-> redis session-store health (from logs, read-only) --------
if docker inspect -f '{{.State.Status}}' authelia 2>/dev/null | grep -qx running; then
  errs=$(docker logs --since 5m authelia 2>&1 | grep -ciE 'ECONNREFUSED|connection refused' || true)
  if [ "${errs:-0}" -gt 0 ]; then
    log "authelia logged $errs redis connection error(s) in the last 5m - check bind/listen, do not restart"
    status=2
  fi
fi

# --- 5. verdict ---------------------------------------------------------------
if [ "$status" -eq 0 ]; then
  log "ok (auth=$code, containers running)"
else
  log "DEGRADED (auth=$code) - no automatic ingress restart performed"
fi
exit "$status"
