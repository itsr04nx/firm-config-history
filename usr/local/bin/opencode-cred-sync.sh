# NOTE: secrets in this mirror are redacted by firm-config-snapshot
#!/usr/bin/env bash
# Keep both the Paperclip container's OpenCode v2 store and the host `paperclip`
# user's OpenCode store in sync with the host `ubuntu` OpenCode console login.
set -euo pipefail

SRC="/home/ubuntu/.local/share/opencode/opencode.db"
SNAP="/var/tmp/opencode-host-snapshot.db"
TARGETS=(
  "/home/ubuntu/Workspace/paperclip/data/.local/share/opencode-v2/opencode/opencode.db|1000:1000"
  "/home/paperclip/.local/share/opencode/opencode.db|paperclip:paperclip"
)

[ -f "$SRC" ] || { echo "source db missing: $SRC" >&2; exit 1; }

rm -f "$SNAP"
python3 - "$SRC" "$SNAP" "${TARGETS[@]}" <<'PY'
import sqlite3
import sys

src, snap, *targets = sys.argv[1:]

s = sqlite3.connect(src, timeout=15)
s.execute("VACUUM INTO '%s'" % snap.replace("'", "''"))
s.close()

snap_db = sqlite3.connect(snap, timeout=15)
creds = snap_db.execute(
    "select id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated from credential"
).fetchall()
kv = snap_db.execute(
    "select key, value, time_created, time_updated from kv"
).fetchall()
snap_db.close()

for spec in targets:
    dst, _owner = spec.split("|", 1)
    try:
        d = sqlite3.connect(dst, timeout=20)
        d.execute("pragma busy_timeout = 20000")
        d.executemany(
            "insert or replace into credential "
            "(id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated) "
            "values (?,?,?,?,?,?,?,?,?)",
            creds,
        )
        d.executemany(
            "insert or replace into kv (key, value, time_created, time_updated) values (?,?,?,?)",
            kv,
        )
        d.commit()
        d.close()
        print("synced %s: %d credential(s), %d catalog row(s)" % (dst, len(creds), len(kv)))
    except Exception as e:
        print("skip %s: %s" % (dst, e), file=sys.stderr)
PY

for spec in "${TARGETS[@]}"; do
  dst="${spec%%|*}"
  owner="${spec#*|}"
  chown "$owner" "$dst" "$dst-wal" "$dst-shm" 2>/dev/null || true
done

# Also sync fresh OpenCode Console OAuth access token + orgID to Firm AI Gateway on micro-1
if [ -r /etc/opencode-gateway-sync.secret ]; then
  GW_SECRET=<redacted>
  python3 - "$SRC" "$GW_SECRET" <<'PY2' || true
import json, sqlite3, sys, urllib.request
src, sec = sys.argv[1], sys.argv[2]
c = sqlite3.connect(src, timeout=10)
row = c.execute("select value from credential where integration_id='opencode' and active=1 order by time_updated desc limit 1").fetchone()
c.close()
if row:
    cred = json.loads(row[0])
    meta = cred.get("metadata") or {}
    org_id = meta.get("orgID") or meta.get("orgId") or meta.get("organizationID") or ""
    payload = json.dumps({
        "console_access": cred.get("access", ""),
        "console_org_id": org_id,
        "console_expires": cred.get("expires", 0),
    }).encode()
    req = urllib.request.Request(
        "http://100.100.224.19:4000/internal/sync-auth",
        data=payload,
        headers={"Content-Type": "application/json", "X-Sync-Secret": sec},
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        print("ai-gateway auth sync:", r.status)
PY2
fi
/usr/local/bin/ai-gateway-sync.sh || true
