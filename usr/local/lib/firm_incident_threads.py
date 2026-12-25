#!/usr/bin/env python3
"""Thread and duplicate ledger for `firm-incident-mail`.

Problem this solves
-------------------
A single incident produces several mails (ETA, update, resolved) and, because
alerts re-fire, the *same* mail several times — e.g. ROH-111 was sent four
resolution mails, ROH-42 five, Cloud Browser three. Each one landed as a brand
new message in the humans' inbox with no `In-Reply-To`/`References`, so mail
clients could not group them.

Behaviour
---------
* One **thread per incident**: the first mail for an incident records its
  `Message-ID` as the thread root; every later mail is sent as a reply with
  `In-Reply-To` + `References` so Gmail/Outlook/SnappyMail group them.
* **Repeat suppression**: a second mail of the same kind for the same incident
  inside a cooldown window is dropped instead of sent (resolved: 6 h, eta:
  90 min, escalation: 60 min, update: 30 min). Identical content is dropped
  for 24 h regardless of kind.
* **Out-of-order guard**: no `eta`/`update` mail after a `resolved` mail for
  the same incident.
* `--force` bypasses suppression but still threads.

Storage: sqlite at `/var/lib/firm-incident-mail/threads.db` (override with
`FIRM_INCIDENT_THREAD_DB`). Only the sender account needs access.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from typing import Dict, List, Optional

DEFAULT_DB = "/var/lib/firm-incident-mail/threads.db"

# How long a second mail of the same kind is considered a duplicate.
COOLDOWN_MINUTES = {
    "eta": 90,
    "update": 30,
    "resolved": 360,
    "escalation": 60,
}
DEFAULT_COOLDOWN_MINUTES = 60

# Identical content is never re-sent inside this window.
IDENTICAL_WINDOW_MINUTES = 24 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS incident_thread (
    incident_key      TEXT PRIMARY KEY,
    root_message_id   TEXT NOT NULL,
    root_subject      TEXT NOT NULL DEFAULT '',
    recipients        TEXT DEFAULT '',
    message_ids       TEXT DEFAULT '',
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS incident_send (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_key  TEXT NOT NULL,
    kind          TEXT NOT NULL,
    status        TEXT DEFAULT '',
    severity      TEXT DEFAULT '',
    fingerprint   TEXT NOT NULL,
    message_id    TEXT DEFAULT '',
    subject       TEXT DEFAULT '',
    recipients    TEXT DEFAULT '',
    sent_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_alias (
    alias        TEXT PRIMARY KEY,
    incident_key TEXT NOT NULL,
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_send_key_kind ON incident_send(incident_key, kind, sent_at);
CREATE INDEX IF NOT EXISTS idx_send_key_fp ON incident_send(incident_key, fingerprint, sent_at);
"""


def db_path() -> str:
    return os.environ.get("FIRM_INCIDENT_THREAD_DB", DEFAULT_DB)


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    path = path or db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _slug(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:limit] or "incident"


def normalize_key(incident: str, title: str = "") -> str:
    """Stable per-incident key: the ticket ID when present, else a title slug."""
    ident = (incident or "").strip()
    if ident:
        return "ID:" + re.sub(r"\s+", "", ident).upper()
    return "TITLE:" + _slug(title)


def _as_key(value: str) -> str:
    """Accept either a raw ID/title or an already-normalised key."""
    v = (value or "").strip()
    if v.upper().startswith(("ID:", "TITLE:")):
        return v
    return normalize_key(v)


def fingerprint(
    kind: str,
    severity: str = "",
    status: str = "",
    title: str = "",
    summary: str = "",
    root_cause: str = "",
    eta: str = "",
    actions: Optional[List[str]] = None,
    evidence: Optional[List[str]] = None,
) -> str:
    """Content hash so an identical re-send is recognised even hours later."""
    parts = [
        kind, severity, status, (title or "").strip(), (summary or "").strip(),
        (root_cause or "").strip(), (eta or "").strip(),
        "|".join(actions or []), "|".join(evidence or []),
    ]
    blob = "\x1f".join(re.sub(r"\s+", " ", p) for p in parts)
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()[:32]


def resolve_key(conn: sqlite3.Connection, key: str) -> str:
    key = _as_key(key)
    seen = set()
    while key not in seen:
        seen.add(key)
        row = conn.execute(
            "SELECT incident_key FROM thread_alias WHERE alias=?", (key,)
        ).fetchone()
        if not row:
            break
        key = _as_key(row["incident_key"])
    return key


def add_alias(conn: sqlite3.Connection, alias: str, key: str) -> None:
    alias = (alias or "").strip()
    if not alias:
        return
    alias_key = _as_key(alias)
    key = _as_key(key)
    if alias_key == key:
        return
    conn.execute(
        "INSERT OR REPLACE INTO thread_alias (alias, incident_key, created_at) VALUES (?,?,?)",
        (alias_key, key, time.time()),
    )


INDEX_PATHS = ("/home/ubuntu/Memory/incidents.md",)


def counterpart_from_index(key: str, paths=INDEX_PATHS) -> str:
    """Find the linked ticket for an incident ID from the incidents index.

    The index has one row per incident with both IDs, e.g.
    ``| [INC-2026-12-14-13](...) | Authelia Redis ... | ROH-122 |`` — so a mail
    sent with either identifier can be joined to the same thread.
    """
    ident = key.split(":", 1)[1] if ":" in key else key
    ident = ident.strip().upper()
    if not ident:
        return ""
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) < 4:
                continue
            inc = re.search(r"INC-\d{4}-\d{2}-\d{2}-\d+", cells[0])
            # Exact ticket token: skips ranges like "ROH-45..105" but keeps
            # "ROH-133 (CLEAR: ROH-135)".
            ticket = re.search(r"(?<![A-Za-z0-9-])ROH-\d+(?![A-Za-z0-9.-])", cells[2])
            if not inc or not ticket:
                continue
            inc_id, ticket_id = inc.group(0).upper(), ticket.group(0).upper()
            if ident == inc_id:
                return ticket_id
            if ident == ticket_id:
                return inc_id
    return ""


def link(conn: sqlite3.Connection, key: str, other: str) -> str:
    """Join two identifiers onto one thread, preferring whichever already exists."""
    key = resolve_key(conn, _as_key(key))
    other = resolve_key(conn, _as_key(other))
    if not other or other == key:
        return key
    now = time.time()
    existing = conn.execute(
        "SELECT incident_key FROM incident_thread WHERE incident_key=?", (other,)
    ).fetchone()
    if existing:
        # The counterpart already owns a thread: point this identifier at it.
        conn.execute(
            "INSERT OR REPLACE INTO thread_alias (alias, incident_key, created_at) VALUES (?,?,?)",
            (key, other, now),
        )
        return other
    conn.execute(
        "INSERT OR REPLACE INTO thread_alias (alias, incident_key, created_at) VALUES (?,?,?)",
        (other, key, now),
    )
    return key


def _fmt_age(minutes: float) -> str:
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes:.0f} min ago"
    if minutes < 60 * 24:
        return f"{minutes / 60:.1f} h ago"
    return f"{minutes / 1440:.1f} d ago"


def plan(
    conn: sqlite3.Connection,
    key: str,
    kind: str,
    fp: str,
    cooldown_minutes: Optional[int] = None,
) -> Dict[str, object]:
    """Decide root | reply | suppress for this send.

    Returns a dict with keys: decision, reason, in_reply_to, references, key,
    thread_age_minutes, previous_kinds.
    """
    key = resolve_key(conn, key)
    thread = conn.execute(
        "SELECT * FROM incident_thread WHERE incident_key=?", (key,)
    ).fetchone()
    now = time.time()

    sends = conn.execute(
        "SELECT kind, sent_at, fingerprint, message_id FROM incident_send "
        "WHERE incident_key=? ORDER BY sent_at ASC",
        (key,),
    ).fetchall()
    previous_kinds = sorted({s["kind"] for s in sends})

    result: Dict[str, object] = {
        "key": key,
        "decision": "root",
        "reason": "first mail for this incident",
        "in_reply_to": "",
        "references": [],
        "previous_kinds": previous_kinds,
        "thread_age_minutes": 0.0,
    }
    if not thread:
        return result

    root_id = thread["root_message_id"]
    refs: List[str] = [
        m for m in (thread["message_ids"] or root_id).split() if m
    ]
    if root_id and root_id not in refs:
        refs.insert(0, root_id)

    result.update(
        decision="reply",
        reason=f"threading into existing incident thread ({len(sends)} prior mail(s))",
        in_reply_to=(sends[-1]["message_id"] if sends and sends[-1]["message_id"] else root_id),
        references=refs,
        thread_age_minutes=(now - float(thread["created_at"])) / 60.0,
        root_subject=thread["root_subject"] or "",
    )

    # 1. Identical content re-send.
    for s in sends:
        if s["fingerprint"] == fp:
            age = (now - float(s["sent_at"])) / 60.0
            if age < IDENTICAL_WINDOW_MINUTES:
                result.update(
                    decision="suppress",
                    reason=f"identical {s['kind']} mail already sent {_fmt_age(age)}",
                )
                return result

    # 2. Same kind inside its cooldown window.
    window = (COOLDOWN_MINUTES.get(kind, DEFAULT_COOLDOWN_MINUTES)
              if cooldown_minutes is None else int(cooldown_minutes))
    if window > 0:
        for s in reversed(sends):
            if s["kind"] != kind:
                continue
            age = (now - float(s["sent_at"])) / 60.0
            if age < window:
                result.update(
                    decision="suppress",
                    reason=(f"a {kind} mail for this incident was sent {_fmt_age(age)} "
                            f"(cooldown {window} min)"),
                )
                return result
            break

    # 3. Re-opening a closed incident with a non-resolved mail.
    if "resolved" in previous_kinds and kind in ("eta", "update"):
        last_resolved = max(
            (float(s["sent_at"]) for s in sends if s["kind"] == "resolved"),
            default=0.0,
        )
        age = (now - last_resolved) / 60.0
        if age < IDENTICAL_WINDOW_MINUTES:
            result.update(
                decision="suppress",
                reason=(f"incident already has a resolved mail {_fmt_age(age)}; "
                        "use --force if this is genuinely new"),
            )
            return result

    return result


def record(
    conn: sqlite3.Connection,
    key: str,
    kind: str,
    severity: str,
    status: str,
    fp: str,
    message_id: str,
    subject: str,
    recipients: str,
    used_reply: bool,
) -> None:
    key = resolve_key(conn, key)
    now = time.time()
    thread = conn.execute(
        "SELECT * FROM incident_thread WHERE incident_key=?", (key,)
    ).fetchone()
    if thread is None:
        conn.execute(
            "INSERT INTO incident_thread "
            "(incident_key, root_message_id, root_subject, recipients, message_ids, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (key, message_id, subject, recipients, message_id, now, now),
        )
    else:
        ids = [m for m in (thread["message_ids"] or "").split() if m]
        if message_id and message_id not in ids:
            ids.append(message_id)
        conn.execute(
            "UPDATE incident_thread SET message_ids=?, updated_at=? WHERE incident_key=?",
            (" ".join(ids), now, key),
        )
    conn.execute(
        "INSERT INTO incident_send "
        "(incident_key, kind, status, severity, fingerprint, message_id, subject, recipients, sent_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (key, kind, status, severity, fp, message_id, subject[:240], recipients, now),
    )
    conn.commit()


def describe(conn: sqlite3.Connection, key: str) -> str:
    key = resolve_key(conn, key)
    thread = conn.execute(
        "SELECT * FROM incident_thread WHERE incident_key=?", (key,)
    ).fetchone()
    if not thread:
        return f"{key}: no thread yet (next mail starts it)"
    sends = conn.execute(
        "SELECT kind, sent_at, message_id, subject FROM incident_send "
        "WHERE incident_key=? ORDER BY sent_at ASC",
        (key,),
    ).fetchall()
    now = time.time()
    lines = [
        f"{key}: thread opened {_fmt_age((now - float(thread['created_at'])) / 60.0)}",
        f"  root message-id : {thread['root_message_id']}",
        f"  root subject    : {thread['root_subject']}",
        f"  mails           : {len(sends)}",
    ]
    for s in sends:
        lines.append(
            f"    {_fmt_age((now - float(s['sent_at'])) / 60.0):>10}  {s['kind']:<10} "
            f"{s['message_id'] or '-'}  {s['subject']}"
        )
    return "\n".join(lines)


def recent(conn: sqlite3.Connection, limit: int = 20) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM incident_thread ORDER BY updated_at DESC LIMIT ?", (limit,)
    ).fetchall()
