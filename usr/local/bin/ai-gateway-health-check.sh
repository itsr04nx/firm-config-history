# NOTE: secrets in this mirror are redacted by firm-config-snapshot
#!/usr/bin/env bash
# Project QuietOps (QUIETOPS-2026-12): direct AI Gateway health check (systemd timer)
set -uo pipefail
HEALTH_URL="http://100.100.224.19:4000/health"
LOG_FILE="/var/log/homelab-jobs/myai-health.log"
STATE_DIR="/var/lib/myai-health-check"
FAIL_FILE="$STATE_DIR/failures.count"
ALERT_FILE="$STATE_DIR/alerting"
TOKEN_FILE=<redacted>
HOOK_URL="http://172.30.0.1:17175/hooks/kuma"
THRESHOLD=3
mkdir -p "$STATE_DIR" "$(dirname "$LOG_FILE")"
log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*" >> "$LOG_FILE"; }
if [ -f "$LOG_FILE" ] && [ "$(stat -c%s "$LOG_FILE")" -gt 10485760 ]; then
  mv "$LOG_FILE" "${LOG_FILE}.old"; log "Log rotated"
fi
post_kuma() {
  local st="$1" msg="$2" tok=""
  [ -r "$TOKEN_FILE" ] && tok=$(cat "$TOKEN_FILE")
  local body
  body=$(python3 -c 'import json,sys;print(json.dumps({"heartbeat":{"monitorID":999,"status":int(sys.argv[1]),"msg":sys.argv[2]},"monitor":{"id":999,"name":"AI Gateway Direct Health","url":sys.argv[3],"type":"http"},"msg":sys.argv[2]}))' "$st" "$msg" "$HEALTH_URL")
  curl -fsS --max-time 8 -X POST "$HOOK_URL" -H "Content-Type: application/json" -H "X-Alert-Token: $tok" -d "$body" >/dev/null || true
}
RAW=$(curl -fsS --max-time 8 "$HEALTH_URL" 2>/dev/null)
RC=$?
ST=$(echo "$RAW" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("status",""))' 2>/dev/null || echo "")
if [ "$RC" -eq 0 ] && [ "$ST" = "ok" ]; then
  log "OK: $RAW"
  echo 0 > "$FAIL_FILE"
  if [ -f "$ALERT_FILE" ]; then
    post_kuma 1 "AI Gateway direct health recovered"
    rm -f "$ALERT_FILE"
  fi
  exit 0
fi
N=0; [ -f "$FAIL_FILE" ] && N=$(cat "$FAIL_FILE" 2>/dev/null || echo 0)
N=$((N + 1)); echo "$N" > "$FAIL_FILE"
log "FAIL ($N/$THRESHOLD): rc=$RC status=$ST"
if [ "$N" -ge "$THRESHOLD" ] && [ ! -f "$ALERT_FILE" ]; then
  post_kuma 0 "AI Gateway direct health failed $N times (rc=$RC status=$ST)"
  touch "$ALERT_FILE"
fi
exit 1
