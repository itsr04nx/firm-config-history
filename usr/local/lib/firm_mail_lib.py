# NOTE: secrets in this mirror are redacted by firm-config-snapshot
#!/usr/bin/env python3
"""Shared library for internal corporate @rohan.run.place email <-> Paperclip bridge."""

from __future__ import annotations

import email
import email.policy
import html as html_lib
import imaplib
import json
import mimetypes
import os
import re
import smtplib
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
import uuid
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, parseaddr
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_CONFIG_PATH = "/etc/firm-mail/config.json"

FALLBACK_ROLE_MAILBOXES = {
    "ceo": "ceo@rohan.run.place",
    "hr": "hr@rohan.run.place",
    "it": "it@rohan.run.place",
    "engineer": "george@rohan.run.place",
}


def load_config(path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def paperclip_headers(origin_user: str = "rohan") -> Dict[str, str]:
    return {
        "Host": "paperclip",
        "remote-user": origin_user,
        "remote-email": f"{origin_user}@rohan.run.place",
        "remote-name": origin_user,
        "remote-groups": "admins",
        "Origin": "https://paperclip.rohan.run.place",
        "Content-Type": "application/json",
    }


def paperclip_api(
    cfg: Dict[str, Any],
    method: str,
    path: str,
    body: Optional[dict] = None,
    origin_user: str = "rohan",
) -> Any:
    url = cfg["paperclip_url"].rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=paperclip_headers(origin_user), method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def list_company_agents(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    cid = cfg["company_id"]
    agents = paperclip_api(cfg, "GET", f"/api/companies/{cid}/agents")
    domain = cfg.get("domain", "rohan.run.place")
    out = []
    for a in agents:
        meta = a.get("metadata") or {}
        em = (meta.get("email") or "").strip().lower()
        if not em.endswith(f"@{domain}"):
            role = (a.get("role") or "").lower()
            ukey = (a.get("urlKey") or "").lower()
            em = FALLBACK_ROLE_MAILBOXES.get(role) or (f"{ukey}@{domain}" if ukey else "")
        a_copy = dict(a)
        a_copy["_mailbox"] = em
        out.append(a_copy)
    return out


def resolve_agent_identity(cfg: Dict[str, Any], hint: Optional[str] = None) -> Dict[str, Any]:
    """Resolve Paperclip agent dict from hint (id, urlKey, email, name) or PAPERCLIP_AGENT_ID."""
    target = (hint or os.environ.get("PAPERCLIP_AGENT_ID") or "").strip().lower()
    if not target:
        raise RuntimeError("Agent identity unknown: pass --as <email|slug|id> or run inside a Paperclip task.")
    agents = list_company_agents(cfg)
    for a in agents:
        candidates = {
            (a.get("id") or "").lower(),
            (a.get("urlKey") or "").lower(),
            (a.get("name") or "").lower(),
            (a.get("_mailbox") or "").lower(),
            ((a.get("_mailbox") or "").split("@", 1)[0]).lower(),
        }
        if target in candidates:
            return a
    raise RuntimeError(f"No Paperclip agent matches '{hint or target}'.")


def open_bridge_db(cfg: Dict[str, Any]) -> sqlite3.Connection:
    db_path = cfg["bridge_db"]
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS processed_messages (
            mailbox TEXT NOT NULL,
            message_id TEXT NOT NULL,
            uid TEXT DEFAULT '',
            issue_id TEXT DEFAULT '',
            issue_identifier TEXT DEFAULT '',
            direction TEXT DEFAULT 'inbound',
            subject TEXT DEFAULT '',
            created_at REAL NOT NULL,
            PRIMARY KEY (mailbox, message_id)
        );
        CREATE TABLE IF NOT EXISTS thread_map (
            message_id TEXT PRIMARY KEY,
            issue_id TEXT NOT NULL,
            issue_identifier TEXT DEFAULT '',
            agent_id TEXT DEFAULT '',
            mailbox TEXT DEFAULT '',
            subject TEXT DEFAULT '',
            agent_hops INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def imap_connect(cfg: Dict[str, Any], mailbox_email: str) -> imaplib.IMAP4_SSL:
    user = f"{mailbox_email}*{cfg['imap_master_user']}"
    client = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg.get("imap_port", 993)), ssl_context=_ssl_context())
    client.login(user, cfg["imap_master_pass"])
    return client


def _safe_filename(name: str, fallback_idx: int) -> str:
    cleaned = re.sub(r"[^\w.\-]+", "_", os.path.basename(name or f"attachment_{fallback_idx}.bin"))
    cleaned = cleaned.lstrip(".") or f"attachment_{fallback_idx}.bin"
    return cleaned[:160]


def _html_to_text(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", raw_html or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_email_message(raw_bytes: bytes, save_dir: Optional[str] = None) -> Dict[str, Any]:
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)
    from_raw = str(msg.get("From") or "")
    reply_to_raw = str(msg.get("Reply-To") or "")
    from_name, from_addr = parseaddr(from_raw)
    reply_name, reply_addr = parseaddr(reply_to_raw or from_raw)
    to_list = [addr for _, addr in getaddresses(msg.get_all("To", [])) if addr]
    cc_list = [addr for _, addr in getaddresses(msg.get_all("Cc", [])) if addr]
    subject = str(msg.get("Subject") or "(no subject)").strip()
    date_hdr = str(msg.get("Date") or "")
    msg_id = (str(msg.get("Message-ID") or "").strip())
    in_reply_to = (str(msg.get("In-Reply-To") or "").strip())
    refs_raw = str(msg.get("References") or "").strip()
    references = [tok for tok in refs_raw.split() if tok]

    plain_parts: List[str] = []
    html_parts: List[str] = []
    attachments: List[Dict[str, Any]] = []
    att_idx = 0

    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "application/octet-stream").lower()
        disp = (part.get_content_disposition() or "").lower()
        fname = part.get_filename()
        is_attachment = disp == "attachment" or bool(fname) or (ctype not in ("text/plain", "text/html"))
        payload = part.get_payload(decode=True) or b""
        if is_attachment:
            att_idx += 1
            safe_name = _safe_filename(fname or "", att_idx)
            saved_path = ""
            if save_dir:
                os.makedirs(save_dir, exist_ok=True)
                target = os.path.join(save_dir, safe_name)
                if os.path.exists(target):
                    stem, ext = os.path.splitext(safe_name)
                    target = os.path.join(save_dir, f"{stem}_{att_idx}{ext}")
                with open(target, "wb") as out_f:
                    out_f.write(payload)
                os.chmod(target, 0o644)
                saved_path = target
            attachments.append(
                {
                    "filename": safe_name,
                    "content_type": ctype,
                    "size": len(payload),
                    "path": saved_path,
                }
            )
        elif ctype == "text/plain":
            charset = part.get_content_charset() or "utf-8"
            plain_parts.append(payload.decode(charset, errors="replace").strip())
        elif ctype == "text/html":
            charset = part.get_content_charset() or "utf-8"
            html_parts.append(payload.decode(charset, errors="replace"))

    body_text = "\n\n".join(p for p in plain_parts if p).strip()
    if not body_text and html_parts:
        body_text = _html_to_text("\n\n".join(html_parts))

    return {
        "from_raw": from_raw,
        "from_name": from_name,
        "from_addr": from_addr.lower(),
        "reply_to": (reply_addr or from_addr).lower(),
        "to": [x.lower() for x in to_list],
        "cc": [x.lower() for x in cc_list],
        "subject": subject,
        "date": date_hdr,
        "message_id": msg_id,
        "in_reply_to": in_reply_to,
        "references": references,
        "auto_submitted": str(msg.get("Auto-Submitted") or "").lower(),
        "x_firm_agent_mail": str(msg.get("X-Firm-Agent-Mail") or ""),
        "importance": str(msg.get("Importance") or msg.get("X-Priority") or "").lower(),
        "body": body_text,
        "attachments": attachments,
    }


def _ensure_sent_folder(imap: imaplib.IMAP4_SSL) -> str:
    typ, boxes = imap.list()
    if typ == "OK" and boxes:
        for b in boxes:
            dec = b.decode("utf-8", errors="ignore")
            if '"Sent"' in dec or " Sent" in dec or dec.endswith("INBOX.Sent"):
                parts = dec.split(' "/" ')
                if len(parts) == 2:
                    return parts[1].strip().strip('"')
    imap.create("Sent")
    return "Sent"



def _safe_email_url(url: str) -> str:
    u = (url or "").strip()
    if re.match(r"^(https?://|mailto:|cid:)", u, re.I):
        return u
    return ""


def _parse_md_table_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _is_md_table_sep(line: str) -> bool:
    s = line.strip()
    if "|" not in s:
        return False
    cells = _parse_md_table_row(s)
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells)


def _table_col_align(sep_cell: str) -> str:
    c = sep_cell.strip().replace(" ", "")
    if c.startswith(":") and c.endswith(":"):
        return "center"
    if c.endswith(":"):
        return "right"
    return "left"


def format_markdown_email_html(
    body: str,
    sender_name: str,
    sender_role: str,
    sender_email: str,
    subject: str = "",
    issue_ref: str = "",
    cid_map: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """Normalize plain/markdown text into polished corporate plain-text + email-safe multipart HTML.

    Supports headings, bold/italic/strikethrough, inline code, fenced code blocks,
    tables with column alignment, blockquotes & GitHub-style callouts, nested lists,
    task checkboxes, links, horizontal rules, and remote/CID inline images.
    """
    raw = (body or "").replace("\r\n", "\n").strip()
    cid_lookup = {k.strip(): v for k, v in (cid_map or {}).items() if k and v}
    has_signoff = bool(re.search(r"(?im)^(best regards|kind regards|regards|sincerely|warm regards|thank you|thanks|best),?\s*$|^--\s*$", raw))
    plain = raw
    if not has_signoff:
        sig_lines = [sender_name]
        if sender_role:
            sig_lines.append(sender_role)
        sig_lines.append(sender_email)
        plain = f"{raw}\n\nBest regards,\n" + "\n".join(sig_lines) if raw else "\n".join(sig_lines)

    def inline_fmt(txt: str) -> str:
        tokens:<REDACTED>

        def stash(html_frag: str) -> str:
            idx = len(tokens)
            tokens.append(html_frag)
            return f"\x00TOK{idx}\x00"

        # 1. Inline code first so markdown inside code is never altered
        def _code_sub(m: re.Match) -> str:
            code_txt = html_lib.escape(m.group(1))
            return stash(
                f'<code style="background:#f1f5f9;border:1px solid #e2e8f0;padding:1px 5px;'
                f'border-radius:4px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;'
                f'font-size:12.5px;color:#0f172a;">{code_txt}</code>'
            )

        s = re.sub(r"`([^`]+)`", _code_sub, txt)

        # 2. Inline images ![alt](src)
        def _img_sub(m: re.Match) -> str:
            alt = html_lib.escape(m.group(1) or "image")
            src_raw = (m.group(2) or "").strip()
            mapped = cid_lookup.get(src_raw) or (f"cid:{cid_lookup[os.path.basename(src_raw)]}" if os.path.basename(src_raw) in cid_lookup else "")
            if mapped and not mapped.startswith("cid:"):
                mapped = "cid:" + mapped
            final_src = mapped or _safe_email_url(src_raw)
            if not final_src:
                return stash(f'<span style="color:#64748b;font-size:12px;">[Image: {alt}]</span>')
            return stash(
                f'<img src="{html_lib.escape(final_src, quote=True)}" alt="{alt}" '
                f'style="max-width:100%;height:auto;border-radius:8px;border:1px solid #e2e8f0;'
                f'margin:8px 0;display:block;">'
            )

        s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", _img_sub, s)

        # 3. Links [label](url)
        def _link_sub(m: re.Match) -> str:
            lbl = html_lib.escape(m.group(1))
            href = _safe_email_url(m.group(2))
            if not href:
                return lbl
            return stash(
                f'<a href="{html_lib.escape(href, quote=True)}" '
                f'style="color:#2563eb;text-decoration:none;border-bottom:1px solid #93c5fd;">{lbl}</a>'
            )

        s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link_sub, s)

        # 4. Escape remaining text, then apply emphasis/strikethrough/autolinks
        s = html_lib.escape(s)
        s = re.sub(r"\*\*\*([^*]+)\*\*\*", r'<strong style="color:#0f172a;"><em>\1</em></strong>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r'<strong style="color:#0f172a;">\1</strong>', s)
        s = re.sub(r"__([^_]+)__", r'<strong style="color:#0f172a;">\1</strong>', s)
        s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", s)
        s = re.sub(r"~~([^~]+)~~", r'<span style="text-decoration:line-through;color:#64748b;">\1</span>', s)
        s = re.sub(
            r"(?<!href=&quot;)(https?://[^\s<>&]+)",
            r'<a href="\1" style="color:#2563eb;text-decoration:none;">\1</a>',
            s,
        )

        # 5. Restore stashed HTML tokens
        for idx, frag in enumerate(tokens):
            s = s.replace(f"\x00TOK{idx}\x00", frag)
        return s

    callout_styles = {
        "NOTE": ("#eff6ff", "#2563eb", "#1e3a8a", "Note"),
        "TIP": ("#f0fdf4", "#16a34a", "#14532d", "Tip"),
        "IMPORTANT": ("#f5f3ff", "#7c3aed", "#4c1d95", "Important"),
        "WARNING": ("#fffbeb", "#d97706", "#78350f", "Warning"),
        "CAUTION": ("#fef2f2", "#dc2626", "#7f1d1d", "Caution"),
    }

    lines = raw.split("\n")
    blocks: List[str] = []
    i = 0
    n_lines = len(lines)

    while i < n_lines:
        line = lines[i]
        st = line.strip()

        if not st:
            i += 1
            continue

        # Fenced code block
        if st.startswith("```"):
            lang = html_lib.escape(st[3:].strip())
            code_lines: List[str] = []
            i += 1
            while i < n_lines and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n_lines:
                i += 1
            lang_hdr = f'<div style="font-size:10.5px;font-weight:700;text-transform:uppercase;color:#64748b;margin-bottom:5px;letter-spacing:.04em;">{lang}</div>' if lang else ""
            blocks.append(
                '<pre style="background:#0f172a;color:#e2e8f0;border-radius:8px;padding:12px 14px;'
                'margin:10px 0 12px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;'
                'font-size:12px;line-height:1.5;overflow-x:auto;white-space:pre-wrap;">'
                + lang_hdr + html_lib.escape("\n".join(code_lines)) + "</pre>"
            )
            continue

        # Horizontal rule
        if re.match(r"^(?:---|\*\*\*|___)\s*$", st):
            blocks.append('<hr style="border:none;border-top:1px solid #e2e8f0;margin:16px 0;">')
            i += 1
            continue

        # Headings (# .. ####)
        mh = re.match(r"^(#{1,4})\s+(.*)$", st)
        if mh:
            lvl = len(mh.group(1))
            htext = mh.group(2).strip()
            h_styles = {
                1: "margin:18px 0 8px;font-size:18px;font-weight:700;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;line-height:1.3;",
                2: "margin:16px 0 7px;font-size:16px;font-weight:700;color:#0f172a;border-bottom:1px solid #f1f5f9;padding-bottom:4px;line-height:1.35;",
                3: "margin:14px 0 6px;font-size:14.5px;font-weight:700;color:#0f172a;line-height:1.35;",
                4: "margin:12px 0 4px;font-size:13.5px;font-weight:700;color:#334155;line-height:1.35;",
            }
            blocks.append(f'<h{lvl} style="{h_styles[lvl]}">{inline_fmt(htext)}</h{lvl}>')
            i += 1
            continue

        # Markdown table (header row + |---|---| separator + body rows)
        if "|" in st and (i + 1) < n_lines and _is_md_table_sep(lines[i + 1]):
            headers = _parse_md_table_row(st)
            sep_cells = _parse_md_table_row(lines[i + 1])
            aligns = [_table_col_align(c) for c in sep_cells]
            i += 2
            body_rows: List[List[str]] = []
            while i < n_lines and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_parse_md_table_row(lines[i]))
                i += 1
            th_html = "".join(
                f'<th align="{aligns[c_i] if c_i < len(aligns) else "left"}" '
                f'style="padding:8px 10px;border:1px solid #cbd5e1;background:#f1f5f9;'
                f'color:#0f172a;font-size:12.5px;font-weight:700;text-align:{aligns[c_i] if c_i < len(aligns) else "left"};">'
                f'{inline_fmt(h)}</th>'
                for c_i, h in enumerate(headers)
            )
            tr_html_parts = []
            for r_i, row in enumerate(body_rows):
                bg = "#ffffff" if r_i % 2 == 0 else "#f8fafc"
                tds = "".join(
                    f'<td align="{aligns[c_i] if c_i < len(aligns) else "left"}" '
                    f'style="padding:7px 10px;border:1px solid #e2e8f0;background:{bg};'
                    f'color:#1e293b;font-size:13px;line-height:1.45;vertical-align:top;'
                    f'text-align:{aligns[c_i] if c_i < len(aligns) else "left"};">'
                    f'{inline_fmt(row[c_i] if c_i < len(row) else "")}</td>'
                    for c_i in range(max(len(headers), len(row)))
                )
                tr_html_parts.append(f"<tr>{tds}</tr>")
            blocks.append(
                '<div style="overflow-x:auto;margin:10px 0 14px;">'
                '<table cellpadding="0" cellspacing="0" border="0" '
                'style="width:100%;border-collapse:collapse;border:1px solid #cbd5e1;font-size:13px;">'
                f'<thead><tr>{th_html}</tr></thead>'
                f'<tbody>{"".join(tr_html_parts)}</tbody>'
                '</table></div>'
            )
            continue

        # Blockquote / GitHub Callout (> ...)
        if st.startswith(">"):
            q_lines: List[str] = []
            while i < n_lines and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            callout_key = ""
            if q_lines:
                mc = re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", q_lines[0].strip(), re.I)
                if mc:
                    callout_key = mc.group(1).upper()
                    q_lines = q_lines[1:]
            if callout_key in callout_styles:
                bg, border_c, title_c, label = callout_styles[callout_key]
                inner = "<br>".join(inline_fmt(x) for x in q_lines if x.strip() != "")
                blocks.append(
                    f'<div style="margin:10px 0 12px;padding:10px 14px;background:{bg};'
                    f'border-left:4px solid {border_c};border-radius:0 6px 6px 0;color:#1e293b;font-size:13px;line-height:1.5;">'
                    f'<div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:{title_c};margin-bottom:3px;">{label}</div>'
                    f'{inner}</div>'
                )
            else:
                inner = "<br>".join(inline_fmt(x) for x in q_lines)
                blocks.append(
                    '<blockquote style="margin:10px 0 12px;padding:8px 14px;background:#f8fafc;'
                    'border-left:3px solid #cbd5e1;color:#475569;font-size:13.5px;line-height:1.55;">'
                    f'{inner}</blockquote>'
                )
            continue

        # Bullet / task list
        if re.match(r"^[-*+]\s+", st):
            li_parts: List[str] = []
            while i < n_lines:
                cur = lines[i].strip()
                m_b = re.match(r"^[-*+]\s+(.*)$", cur)
                if not m_b:
                    break
                item_txt = m_b.group(1).strip()
                m_chk = re.match(r"^\[( |x|X)\]\s+(.*)$", item_txt)
                if m_chk:
                    checked = m_chk.group(1).lower() == "x"
                    mark = '<span style="color:#16a34a;font-weight:700;margin-right:6px;">&#9745;</span>' if checked else '<span style="color:#94a3b8;margin-right:6px;">&#9744;</span>'
                    li_parts.append(f'<li style="list-style:none;margin:4px 0 4px -16px;line-height:1.55;">{mark}{inline_fmt(m_chk.group(2))}</li>')
                else:
                    li_parts.append(f'<li style="margin:4px 0;line-height:1.55;">{inline_fmt(item_txt)}</li>')
                i += 1
            blocks.append(f'<ul style="margin:6px 0 12px 20px;padding:0;color:#1e293b;">{"".join(li_parts)}</ul>')
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", st):
            li_parts = []
            while i < n_lines:
                cur = lines[i].strip()
                m_o = re.match(r"^\d+\.\s+(.*)$", cur)
                if not m_o:
                    break
                li_parts.append(f'<li style="margin:4px 0;line-height:1.55;">{inline_fmt(m_o.group(1).strip())}</li>')
                i += 1
            blocks.append(f'<ol style="margin:6px 0 12px 20px;padding:0;color:#1e293b;">{"".join(li_parts)}</ol>')
            continue

        # Standalone image line
        if re.match(r"^!\[[^\]]*\]\([^)\s]+\)\s*$", st):
            blocks.append(f'<div style="margin:10px 0;">{inline_fmt(st)}</div>')
            i += 1
            continue

        # Paragraph (collect consecutive plain lines)
        p_lines: List[str] = []
        while i < n_lines:
            cur = lines[i].strip()
            if (
                not cur
                or cur.startswith(("```", ">", "#"))
                or re.match(r"^(?:---|\*\*\*|___)\s*$", cur)
                or re.match(r"^[-*+]\s+", cur)
                or re.match(r"^\d+\.\s+", cur)
                or ("|" in cur and (i + 1) < n_lines and _is_md_table_sep(lines[i + 1]))
            ):
                break
            p_lines.append(inline_fmt(cur))
            i += 1
        if p_lines:
            blocks.append(f'<p style="margin:0 0 10px;line-height:1.6;color:#1e293b;">{"<br>".join(p_lines)}</p>')

    role_line = f' &middot; {html_lib.escape(sender_role)}' if sender_role else ''
    ticket_badge = f'<span style="display:inline-block;background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;border-radius:999px;padding:2px 8px;font-size:11px;font-weight:600;margin-left:8px;">{html_lib.escape(issue_ref)}</span>' if issue_ref else ''
    sig_html = "" if has_signoff else f"""
      <div style="margin-top:18px;padding-top:12px;border-top:1px solid #e2e8f0;font-size:13px;color:#475569;">
        <div style="margin-bottom:4px;">Best regards,</div>
        <div style="font-weight:700;color:#0f172a;">{html_lib.escape(sender_name)}</div>
        <div style="font-size:12px;color:#64748b;">{html_lib.escape(sender_role or 'AI Operations')}{f' &middot; ' if sender_role else ''}<a href="mailto:{html_lib.escape(sender_email)}" style="color:#2563eb;text-decoration:none;">{html_lib.escape(sender_email)}</a></div>
      </div>"""

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:16px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:14px;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:680px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;border-collapse:separate;overflow:hidden;">
    <tr><td style="height:4px;background:#2563eb;font-size:0;line-height:0;">&nbsp;</td></tr>
    <tr><td style="padding:14px 20px;border-bottom:1px solid #f1f5f9;background:#fcfcfd;">
      <div style="font-size:11px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:#64748b;">Rohan Run Place &middot; Internal Operations{ticket_badge}</div>
      <div style="font-size:13px;font-weight:600;color:#0f172a;margin-top:3px;">{html_lib.escape(sender_name)}<span style="font-weight:400;color:#64748b;">{role_line}</span></div>
    </td></tr>
    <tr><td style="padding:18px 20px;color:#1e293b;">
      {"".join(blocks)}
      {sig_html}
    </td></tr>
  </table>
</body></html>"""
    return plain, html_doc


def _extract_local_md_images(body: str, search_roots: Optional[List[str]] = None) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Find local image files referenced as ![alt](path) in Markdown and prepare CID parts."""
    cid_map: Dict[str, str] = {}
    parts: List[Dict[str, Any]] = []
    seen = set()
    img_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    roots = [os.path.realpath(r) for r in (search_roots or []) if r and os.path.isdir(r)]
    for m in re.finditer(r"!\[([^\]]*)\]\(([^)\s]+)\)", body or ""):
        src = (m.group(2) or "").strip()
        if not src or re.match(r"^(https?://|mailto:|cid:|data:)", src, re.I):
            continue
        if src in seen:
            continue
        cand_path = ""
        if src.startswith("/config/") and roots:
            rel = src[len("/config/"):].lstrip("/")
            if ".." not in rel.split("/"):
                for r in roots:
                    p = os.path.realpath(os.path.join(r, rel))
                    if p.startswith(r + os.sep) and os.path.isfile(p):
                        cand_path = p
                        break
        elif os.path.isabs(src) and os.path.isfile(src):
            real_s = os.path.realpath(src)
            if not roots or any(real_s.startswith(r + os.sep) for r in roots):
                cand_path = real_s
        elif roots:
            if ".." not in src.split("/"):
                for r in roots:
                    p = os.path.realpath(os.path.join(r, src.lstrip("/")))
                    if p.startswith(r + os.sep) and os.path.isfile(p):
                        cand_path = p
                        break
        if not cand_path or os.path.splitext(cand_path)[1].lower() not in img_exts:
            continue
        try:
            if os.path.getsize(cand_path) > 10 * 1024 * 1024:
                continue
            with open(cand_path, "rb") as fh:
                data = fh.read()
        except Exception:
            continue
        ctype, _ = mimetypes.guess_type(cand_path)
        maintype, subtype = (ctype.split("/", 1) if ctype and "/" in ctype else ("image", "png"))
        cid = f"inline_{uuid.uuid4().hex[:12]}@rohan.run.place"
        cid_map[src] = cid
        seen.add(src)
        parts.append({"cid": cid, "data": data, "maintype": maintype, "subtype": subtype, "filename": os.path.basename(cand_path)})
    return cid_map, parts


def send_and_record_email(
    cfg: Dict[str, Any],
    agent: Dict[str, Any],
    to_addrs: List[str],
    subject: str,
    body: str,
    cc_addrs: Optional[List[str]] = None,
    attach_paths: Optional[List[str]] = None,
    in_reply_to: Optional[str] = None,
    references: Optional[List[str]] = None,
    is_html: bool = False,
    issue_id: Optional[str] = None,
    issue_identifier: Optional[str] = None,
    plain_text: Optional[str] = None,
) -> Dict[str, Any]:
    from_addr = agent["_mailbox"]
    from_name = agent.get("name") or from_addr.split("@", 1)[0]
    if not from_addr:
        raise RuntimeError(f"Agent {agent.get('name')} has no @rohan.run.place mailbox configured.")

    msg = EmailMessage()
    msg_id = f"<{uuid.uuid4().hex}@rohan.run.place>"
    msg["From"] = f'"{from_name}" <{from_addr}>'
    msg["To"] = ", ".join(to_addrs)
    if cc_addrs:
        msg["Cc"] = ", ".join(cc_addrs)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = msg_id
    msg["X-Firm-Agent-Mail"] = "1"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        refs = list(references or [])
        if in_reply_to not in refs:
            refs.append(in_reply_to)
        if refs:
            msg["References"] = " ".join(refs)

    if is_html:
        msg.set_content(plain_text or _html_to_text(body) or "HTML Email")
        msg.add_alternative(body, subtype="html")
    else:
        cid_map, inline_imgs = _extract_local_md_images(body)
        plain_body, html_body = format_markdown_email_html(
            body,
            sender_name=from_name,
            sender_role=agent.get("title") or agent.get("role") or "",
            sender_email=from_addr,
            subject=subject,
            issue_ref=issue_identifier or "",
            cid_map=cid_map,
        )
        msg.set_content(plain_body)
        msg.add_alternative(html_body, subtype="html")
        if inline_imgs:
            html_part = msg.get_payload(1)
            for im in inline_imgs:
                html_part.add_related(
                    im["data"],
                    maintype=im["maintype"],
                    subtype=im["subtype"],
                    cid=f"<{im['cid']}>",
                    filename=im["filename"],
                )

    attached_names = []
    for path in attach_paths or []:
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Attachment not found: {path}")
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype.split("/", 1) if ctype and "/" in ctype else ("application", "octet-stream"))
        with open(path, "rb") as af:
            data = af.read()
        fname = os.path.basename(path)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=fname)
        attached_names.append(fname)

    all_rcpts = [addr for addr in (to_addrs + (cc_addrs or [])) if addr]
    with smtplib.SMTP_SSL(cfg["smtp_host"], int(cfg.get("smtp_port", 465)), context=_ssl_context(), timeout=30) as srv:
        srv.login(cfg["smtp_user"], cfg["smtp_pass"])
        srv.sendmail(from_addr, all_rcpts, msg.as_bytes())

    # Mirror outbound message to IMAP Sent folder so SnappyMail displays sent history
    try:
        imap = imap_connect(cfg, from_addr)
        sent_box = _ensure_sent_folder(imap)
        imap.append(sent_box, r"(\Seen)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        imap.logout()
    except Exception:
        pass

    if issue_id:
        conn = open_bridge_db(cfg)
        now = time.time()
        conn.execute(
            """
            INSERT OR REPLACE INTO thread_map
            (message_id, issue_id, issue_identifier, agent_id, mailbox, subject, agent_hops, updated_at)
            VALUES (?,?,?,?,?,?,0,?)
            """,
            (msg_id, issue_id, issue_identifier or "", agent["id"], from_addr, subject[:240], now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO processed_messages
            (mailbox, message_id, uid, issue_id, issue_identifier, direction, subject, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (from_addr, msg_id, "", issue_id, issue_identifier or "", "outbound", subject[:240], now),
        )
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "from": from_addr,
        "to": to_addrs,
        "cc": cc_addrs or [],
        "subject": subject,
        "message_id": msg_id,
        "attachments": attached_names,
    }
