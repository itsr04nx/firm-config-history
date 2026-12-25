#!/usr/bin/env python3
"""Corporate HTML email templates for homelab incident / ETA / resolution mail.

Used by `firm-incident-mail` and by the IT Admin Agent when it notifies human
administrators. Table-based layout with inline styles so it renders correctly in
Gmail, Outlook (desktop + web), Apple Mail, Thunderbird and SnappyMail.

Typography
----------
Primary fonts are IBM Plex Sans / IBM Plex Mono (loaded via Google Fonts where
the client allows it), falling back to Arial / Helvetica / Consolas stacks that
every mail client already has. IBM Plex Mono is used for identifiers, times,
ETAs and section numbers; IBM Plex Sans is used for body copy.
"""

from __future__ import annotations

import html as html_lib
import re
import textwrap
from typing import Iterable, List, Optional, Tuple

# Brand / palette (RunUI light theme) --------------------------------------- #
INK = "#0f172a"           # rui-text
NAVY = "#0f172a"          # rui-bg, rui-surface
SLATE = "#334155"         # rui-border-hover
MUTED = "#64748b"         # rui-muted
LINE = "#e2e8f0"          # rui-border
LINE_SOFT = "#f1f5f9"     # rui-border-hover
SOFT = "#f8fafc"          # slate-50 tint on rui-surface
BRAND = "#2563eb"         # rui-primary (blue-600)
BRAND_DARK = "#1d4ed8"    # blue-700
BRAND_TINT = "#eff6ff"    # blue-50
GREEN = "#16a34a"         # rui-success

FONT_SANS = "'IBM Plex Sans','Segoe UI',Arial,Helvetica,sans-serif"
FONT_MONO = "'IBM Plex Mono','IBM Plex Sans',Consolas,'Lucida Console',Monaco,monospace"

SEVERITY_STYLE = {
    "SEV-1": ("#dc2626", "#fef2f2", "#fecaca", "Critical"),   # rui-danger
    "SEV-2": ("#ea580c", "#fff7ed", "#fed7aa", "Major"),      # orange-600
    "SEV-3": ("#ca8a04", "#fefce8", "#fef08a", "Minor"),      # yellow-600
    "SEV-4": ("#475569", "#f8fafc", "#e2e8f0", "Low"),       # rui-muted
}

# No emojis: Outlook renders them monochrome/inconsistently. A coloured dot is
# used instead, which survives every client.
STATUS_STYLE = {
    "investigating": ("#2563eb", "#eff6ff", "#bfdbfe", "Investigating"),       # rui-primary
    "identified": ("#ea580c", "#fff7ed", "#fed7aa", "Root cause identified"), # orange-600
    "monitoring": ("#7c3aed", "#f5f3ff", "#ddd6fe", "Monitoring"),           # violet-600
    "mitigated": ("#0f766e", "#f0fdfa", "#99f6e4", "Mitigated"),             # teal-600
    "resolved": ("#16a34a", "#f0fdf4", "#bbf7d0", "Resolved"),               # rui-success
    "escalated": ("#dc2626", "#fef2f2", "#fecaca", "Escalated — human action required"), # rui-danger
}

KIND_META = {
    "eta": ("Incident acknowledged — ETA inside", "eta"),
    "update": ("Incident update", "update"),
    "resolved": ("Incident resolved", "resolved"),
    "escalation": ("Escalation — human action required", "escalated"),
}

GOOGLE_FONTS_URL = (
    "https://fonts.googleapis.com/css2?"
    "family=IBM+Plex+Mono:wght@400;500;600;700&"
    "family=IBM+Plex+Sans:wght@400;500;600;700&display=swap"
)

# Plain (non-f-string) CSS so braces don't need escaping.
HEAD_CSS = """
html,body{margin:0!important;padding:0!important;height:100%!important;width:100%!important}
*{-ms-text-size-adjust:100%;-webkit-text-size-adjust:100%}
table,td{mso-table-lspace:0pt!important;mso-table-rspace:0pt!important;border-collapse:collapse}
img{-ms-interpolation-mode:bicubic;border:0;height:auto;line-height:100%;outline:none;text-decoration:none}
a{text-decoration:none}
@media only screen and (max-width:640px){
  .rr-card{width:100%!important;max-width:100%!important}
  .rr-pad{padding-left:18px!important;padding-right:18px!important}
  .rr-title{font-size:19px!important;line-height:1.35!important}
  .rr-fact-label{width:116px!important}
  .rr-time{width:78px!important;font-size:11px!important}
  .rr-outer{padding:14px 8px 16px!important}
}
"""

MSO_CSS = (
    "<!--[if mso]><style>"
    "*{font-family:Arial,Helvetica,sans-serif!important}"
    "table,td{mso-table-lspace:0pt!important;mso-table-rspace:0pt!important;border-collapse:collapse!important}"
    "</style><![endif]-->"
)


def _esc(value: object) -> str:
    return html_lib.escape(str(value if value is not None else ""))


CODE_STYLE = (
    "background:#f1f5f9;padding:1px 6px;border-radius:3px;"
    f"font-family:{FONT_MONO};font-size:12.5px;color:{INK};"
)
LINK_STYLE = f"color:{BRAND};text-decoration:none;font-weight:600;"


def _inline(value: str) -> str:
    """Minimal, escape-first inline markdown: **bold**, *italic*, `code`, [text](url)."""
    s = _esc(value)
    s = re.sub(r"`([^`]+)`", lambda m: f'<code style="{CODE_STYLE}">{m.group(1)}</code>', s)
    s = re.sub(r"\*\*([^*]+)\*\*", lambda m: f'<strong style="font-weight:700;color:{INK};">{m.group(1)}</strong>', s)
    s = re.sub(r"\*([^*]+)\*", lambda m: f'<em style="font-style:italic;">{m.group(1)}</em>', s)
    s = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        lambda m: f'<a href="{m.group(2)}" style="{LINK_STYLE}">{m.group(1)}</a>',
        s,
    )
    return s


def _clean_list(items: Optional[Iterable[str]]) -> List[str]:
    out: List[str] = []
    for item in items or []:
        text = (item or "").strip()
        if text:
            out.append(text)
    return out


def _initials(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name or "")
    if not words:
        return "RR"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _section(number: int, title: str, body_html: str, subtitle: str = "") -> str:
    if not body_html.strip():
        return ""
    sub = (
        f'<div class="rr-muted" style="font-family:{FONT_SANS};font-size:12px;line-height:1.5;color:{MUTED};margin-top:2px;">{_esc(subtitle)}</div>'
        if subtitle
        else ""
    )
    return f"""
    <tr><td class="rr-pad" style="padding:22px 24px 0;">
      <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;">
        <tr>
          <td valign="top" width="36" style="width:36px;padding-right:10px;">
            <span style="display:inline-block;width:26px;height:26px;line-height:26px;text-align:center;background:{BRAND_TINT};border:1px solid #bfdbfe;border-radius:4px;font-family:{FONT_MONO};font-size:11px;font-weight:700;color:{BRAND_DARK};">{number:02d}</span>
          </td>
          <td valign="top" style="padding-top:4px;">
            <div class="rr-sec-title" style="font-family:{FONT_MONO};font-size:11.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:{INK};">{_inline(title)}</div>
            {sub}
          </td>
        </tr>
      </table>
      <div style="margin-top:10px;">{body_html}</div>
    </td></tr>"""


def _bullets(items: List[str], marker: str = "•", marker_color: str = BRAND) -> str:
    if not items:
        return ""
    rows = []
    for item in items:
        if marker == "✓":
            glyph = (
                f'<span style="display:inline-block;width:18px;height:18px;border-radius:9px;'
                f'background:{GREEN};color:#ffffff;font-family:{FONT_SANS};font-size:11px;'
                f'font-weight:700;line-height:18px;text-align:center;">✓</span>'
            )
        elif marker == "→":
            glyph = f'<span style="font-family:{FONT_MONO};font-size:13px;font-weight:700;color:{marker_color};">→</span>'
        elif marker == "•":
            glyph = f'<span style="font-family:{FONT_SANS};font-size:14px;font-weight:700;color:{marker_color};">•</span>'
        else:  # square bullet, crisp at small sizes
            glyph = (
                f'<span style="display:inline-block;width:7px;height:7px;background:{marker_color};'
                f'border-radius:1px;font-size:0;line-height:0;">&nbsp;</span>'
            )
        rows.append(
            f'<tr>'
            f'<td valign="top" width="26" align="center" style="width:26px;padding:5px 0 3px;">{glyph}</td>'
            f'<td valign="top" style="padding:3px 0 4px;font-family:{FONT_SANS};font-size:13.5px;line-height:1.55;color:{SLATE};" class="rr-body-text">{_inline(item)}</td>'
            f"</tr>"
        )
    return f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;">{"".join(rows)}</table>'


_TIME_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}[ T]\d{1,2}:\d{2}(?::\d{2})?\s*(?:UTC)?"
    r"|\d{1,2}:\d{2}(?::\d{2})?\s*(?:UTC)?)"
    r"\s*(?:—|–|-|:)\s+(.*)$",
    re.S,
)


def _timeline(items: List[str], final_color: str = BRAND) -> str:
    """Actions table: numbered dot | mono timestamp (parsed) | description."""
    if not items:
        return ""
    rows = []
    total = len(items)
    for idx, item in enumerate(items, start=1):
        is_last = idx == total
        dot_color = final_color if is_last else BRAND
        match = _TIME_RE.match(item)
        when = match.group(1).strip() if match else ""
        text = match.group(2).strip() if match else item
        border = "" if is_last else f"border-bottom:1px dotted {LINE};"
        when_html = (
            f'<span style="font-family:{FONT_MONO};font-size:11.5px;font-weight:600;color:{BRAND_DARK};white-space:nowrap;">{_esc(when)}</span>'
            if when
            else f'<span style="font-family:{FONT_MONO};font-size:11.5px;color:{MUTED};">—</span>'
        )
        rows.append(
            f'<tr>'
            f'<td valign="top" width="30" align="center" style="width:30px;padding:7px 0;{border}">'
            f'<span style="display:inline-block;width:20px;height:20px;border-radius:10px;background:{dot_color};color:#ffffff;'
            f'font-family:{FONT_MONO};font-size:10.5px;font-weight:700;text-align:center;line-height:20px;">{idx}</span></td>'
            f'<td valign="top" class="rr-time" width="104" style="width:104px;padding:8px 10px 7px 2px;{border}">{when_html}</td>'
            f'<td valign="top" class="rr-body-text" style="padding:7px 0;font-family:{FONT_SANS};font-size:13.5px;line-height:1.55;color:{INK};{border}">{_inline(text)}</td>'
            f"</tr>"
        )
    return (
        f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        f'style="border-collapse:collapse;border:1px solid {LINE_SOFT};border-radius:4px;background:#ffffff;">'
        f'{"".join(rows)}</table>'
    )


def _facts_table(rows: List[Tuple[str, str, bool]]) -> str:
    """Proper bordered key/value table. rows = (label, value_html, mono_value)."""
    if not rows:
        return ""
    body_rows = []
    for idx, (label, value_html, mono) in enumerate(rows):
        zebra = SOFT if idx % 2 else "#ffffff"
        val_font = FONT_MONO if mono else FONT_SANS
        val_weight = "600" if mono else "600"
        body_rows.append(
            f'<tr class="rr-fact{" rr-fact-alt" if idx % 2 else ""}">'
            f'<td valign="top" class="rr-fact-label" width="176" style="width:176px;padding:9px 12px;background:{zebra};border-bottom:1px solid {LINE_SOFT};'
            f'font-family:{FONT_MONO};font-size:10.5px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;line-height:1.5;color:{MUTED};">{_esc(label)}</td>'
            f'<td valign="top" class="rr-fact-val" style="padding:8px 12px;background:{zebra};border-bottom:1px solid {LINE_SOFT};'
            f'font-family:{val_font};font-size:13px;font-weight:{val_weight};line-height:1.5;color:{INK};">{value_html}</td>'
            f"</tr>"
        )
    return f"""
    <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;border:1px solid {LINE};border-radius:4px;overflow:hidden;">
      <tr>
        <td class="rr-fact-head" style="padding:10px 12px;background:#f1f5f9;border-bottom:2px solid {BRAND};">
          <span style="font-family:{FONT_MONO};font-size:11px;font-weight:700;letter-spacing:.10em;text-transform:uppercase;color:{INK};">Incident details</span>
        </td>
        <td align="right" class="rr-fact-head" style="padding:10px 12px;background:#f1f5f9;border-bottom:2px solid {BRAND};">
          <span style="font-family:{FONT_MONO};font-size:10px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:{MUTED};">Rohan Run Place</span>
        </td>
      </tr>
      {''.join(body_rows)}
    </table>"""


def _eta_callout(eta: str, label: str = "Next update / ETA") -> str:
    if not (eta or "").strip():
        return ""
    return f"""
    <tr><td class="rr-pad" style="padding:16px 24px 0;">
      <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;border:1px solid #bfdbfe;border-left:4px solid {BRAND};border-radius:4px;background:{BRAND_TINT};">
        <tr>
          <td valign="top" width="52" align="center" style="width:52px;padding:12px 0 12px 6px;">
            <span style="display:inline-block;width:34px;height:34px;border-radius:17px;background:{BRAND};color:#ffffff;font-family:{FONT_MONO};font-size:16px;font-weight:600;line-height:34px;text-align:center;">◷</span>
          </td>
          <td valign="middle" style="padding:10px 14px 10px 4px;">
            <div style="font-family:{FONT_MONO};font-size:10.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:{BRAND_DARK};">{_esc(label)}</div>
            <div class="rr-fact-val" style="font-family:{FONT_MONO};font-size:15px;font-weight:700;line-height:1.45;color:{INK};margin-top:3px;">{_inline(eta)}</div>
          </td>
        </tr>
      </table>
    </td></tr>"""


def _button(label: str, url: str, color: str = BRAND) -> str:
    """Bulletproof CTA: VML roundrect for Outlook desktop, anchor elsewhere."""
    if not url:
        return ""
    safe_url = _esc(url)
    safe_label = _esc(label)
    m = re.sub(r"https?://", "", url)
    return f"""
    <!--[if mso]>
    <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{safe_url}"
      style="width:264px;height:46px;v-text-anchor:middle;" arcsize="10%"
      fillcolor="{color}" strokecolor="{color}">
      <v:textbox inset="0,0,0,0">
        <center style="font-family:Arial,sans-serif;font-size:14px;font-weight:bold;color:#ffffff;">{safe_label} &nbsp;→</center>
      </v:textbox>
    </v:roundrect>
    <![endif]-->
    <!--[if !mso]><!-->
    <a href="{safe_url}" target="_blank"
       style="display:inline-block;padding:13px 24px;border-radius:4px;background:{color};
              font-family:{FONT_SANS};font-size:14px;font-weight:700;color:#ffffff;text-decoration:none;">
      {safe_label} &nbsp;→
    </a>
    <!--<![endif]-->
    <div style="margin-top:9px;font-family:{FONT_MONO};font-size:11px;line-height:1.5;color:{MUTED};word-break:break-all;">
      Direct link: <a href="{safe_url}" style="color:{BRAND_DARK};text-decoration:none;">{_esc(m)}</a>
    </div>"""


def render(
    *,
    kind: str = "update",
    incident_id: str,
    title: str,
    severity: str = "SEV-2",
    status: str = "investigating",
    detected: str = "",
    acknowledged: str = "",
    eta: str = "",
    summary: str = "",
    impact: Optional[Iterable[str]] = None,
    actions: Optional[Iterable[str]] = None,
    root_cause: str = "",
    evidence: Optional[Iterable[str]] = None,
    next_steps: Optional[Iterable[str]] = None,
    issue_url: str = "",
    recipients: str = "",
    agent_name: str = "IT Admin Agent",
    agent_role: str = "IT Administration & Incident Response",
    agent_email: str = "it-admin-agent@rohan.run.place",
    environment: str = "",
    source: str = "",
) -> Tuple[str, str]:
    """Return (plain_text, html) for an incident email."""

    severity = (severity or "SEV-2").upper()
    status_key = (status or "investigating").lower()
    sev_fg, sev_bg, sev_border, sev_label = SEVERITY_STYLE.get(severity, SEVERITY_STYLE["SEV-2"])
    st_fg, st_bg, st_border, st_label = STATUS_STYLE.get(status_key, STATUS_STYLE["investigating"])
    kind_label, kind_key = KIND_META.get(kind, KIND_META["update"])
    accent = st_fg if kind_key in ("resolved", "escalated") else BRAND_DARK

    impact = _clean_list(impact)
    actions = _clean_list(actions)
    evidence = _clean_list(evidence)
    next_steps = _clean_list(next_steps)

    # ---- key facts table rows: (label, value_html, mono?) ---------------- #
    fact_rows: List[Tuple[str, str, bool]] = []
    if incident_id:
        fact_rows.append(("Incident", _inline(incident_id), True))
    fact_rows.append(
        (
            "Severity",
            f'<span style="color:{sev_fg};">{_esc(severity)} · {_esc(sev_label)}</span>',
            False,
        )
    )
    fact_rows.append(
        (
            "Status",
            f'<span style="color:{st_fg};font-size:15px;line-height:1;">●</span>&nbsp; {_esc(st_label)}',
            False,
        )
    )
    if detected:
        fact_rows.append(("Detected", _inline(detected), True))
    if acknowledged:
        fact_rows.append(("Acknowledged", _inline(acknowledged), True))
    if eta:
        fact_rows.append(("Next update / ETA", _inline(eta), True))
    if environment:
        fact_rows.append(("Environment", _inline(environment), False))
    if source:
        fact_rows.append(("Detected by", _inline(source), False))

    # ---- numbered body sections ------------------------------------------ #
    sections: List[str] = []
    n = 0

    def add_section(title: str, body: str, subtitle: str = "") -> None:
        nonlocal n
        if body.strip():
            n += 1
            sections.append(_section(n, title, body, subtitle))

    if summary:
        add_section(
            "Summary",
            f'<div class="rr-body-text" style="font-family:{FONT_SANS};font-size:14.5px;line-height:1.65;color:{SLATE};">{_inline(summary)}</div>',
        )
    if impact:
        add_section("Impact", _bullets(impact, marker="▪", marker_color=sev_fg))
    if actions:
        add_section(
            "Actions taken",
            _timeline(actions, final_color=GREEN if status_key == "resolved" else accent),
            subtitle="All times UTC" if any(_TIME_RE.match(a) for a in actions) else "",
        )
    if root_cause:
        add_section(
            "Root cause",
            f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;">'
            f'<tr><td class="rr-body-text" style="padding:12px 14px;background:{SOFT};border-left:4px solid {accent};border-radius:0 4px 4px 0;'
            f'font-family:{FONT_SANS};font-size:13.5px;line-height:1.65;color:{SLATE};">{_inline(root_cause)}</td></tr></table>',
        )
    if evidence:
        add_section("Verification evidence", _bullets(evidence, marker="✓", marker_color=GREEN))
    if next_steps:
        add_section("Next steps", _bullets(next_steps, marker="→", marker_color=accent))

    cta = _button("Open incident in Paperclip", issue_url, accent)
    initials = _initials(agent_name)

    preheader = re.sub(r"\s+", " ", f"{kind_label} — {title}" + (f" ({incident_id})" if incident_id else ""))[:120]

    html_doc = f"""<!DOCTYPE html>
<html lang="en" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<link href="{GOOGLE_FONTS_URL}" rel="stylesheet">
<style>@import url('{GOOGLE_FONTS_URL}');{HEAD_CSS}</style>
{MSO_CSS}
<title>{_esc(incident_id)} · {_esc(title)}</title>
</head>
<body style="margin:0;padding:0;background:#ffffff;font-family:{FONT_SANS};">
<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all;">{_esc(preheader)}</div>
<table role="presentation" class="rr-page" cellpadding="0" cellspacing="0" width="100%" bgcolor="#ffffff" style="border-collapse:collapse;background:#ffffff;">
  <tr><td align="center" class="rr-outer" style="padding:28px 12px 22px;">

    <table role="presentation" class="rr-card" cellpadding="0" cellspacing="0" width="640" bgcolor="#ffffff"
           style="width:640px;max-width:640px;border-collapse:separate;border-radius:6px;overflow:hidden;background:#ffffff;border:1px solid {LINE};box-shadow:0 12px 32px rgba(15,23,42,.10);">

      <!-- header -->
      <tr><td style="background:#f8fafc;border-bottom:4px solid {sev_fg};padding:20px 24px 18px;">
        <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;">
          <tr>
            <td valign="middle" width="44" style="width:44px;padding-right:12px;">
              <span style="display:inline-block;width:38px;height:38px;border-radius:4px;background:{BRAND};color:#ffffff;font-family:{FONT_MONO};font-size:14px;font-weight:700;letter-spacing:.02em;text-align:center;line-height:38px;">RR</span>
            </td>
            <td valign="middle">
              <div style="font-family:{FONT_MONO};font-size:12px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:{INK};">Rohan Run Place</div>
              <div style="font-family:{FONT_SANS};font-size:11px;line-height:1.5;color:{MUTED};margin-top:2px;">Internal Operations · Incident Response</div>
            </td>
            <td align="right" valign="middle">
              {f'<span style="display:inline-block;background:#eff6ff;border:1px solid {BRAND};border-radius:4px;padding:6px 9px;font-family:{FONT_MONO};font-size:11.5px;font-weight:600;letter-spacing:.04em;color:{BRAND_DARK};">{_esc(incident_id)}</span>' if incident_id else ''}
            </td>
          </tr>
        </table>
        <div class="rr-title" style="font-family:{FONT_SANS};font-size:21px;line-height:1.32;font-weight:700;color:{INK};margin-top:16px;">{_esc(title)}</div>
        <div style="font-family:{FONT_MONO};font-size:11.5px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:{MUTED};margin-top:8px;">{_esc(kind_label)}</div>
      </td></tr>

      <!-- status strip -->
      <tr><td style="padding:0;background:{st_bg};border-bottom:1px solid {st_border};">
        <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;">
          <tr>
            <td style="padding:12px 24px;">
              <span style="font-family:{FONT_MONO};font-size:10px;font-weight:700;letter-spacing:.10em;text-transform:uppercase;color:{MUTED};display:block;">Status</span>
              <span class="rr-body-text" style="font-family:{FONT_SANS};font-size:14px;font-weight:700;color:{st_fg};">
                <span style="font-size:13px;line-height:1;">●</span>&nbsp; {_esc(st_label)}
              </span>
            </td>
            <td align="right" valign="middle" style="padding:12px 24px;">
              <span style="display:inline-block;background:{sev_bg};color:{sev_fg};border:1px solid {sev_border};border-radius:999px;padding:4px 11px;font-family:{FONT_MONO};font-size:11px;font-weight:700;letter-spacing:.05em;">{_esc(severity)} · {_esc(sev_label).upper()}</span>
            </td>
          </tr>
        </table>
      </td></tr>

      <!-- greeting -->
      <tr><td class="rr-pad rr-body-text" style="padding:20px 24px 0;font-family:{FONT_SANS};font-size:14px;line-height:1.6;color:{SLATE};">
        Hi Team,
      </td></tr>

      {_eta_callout(eta)}

      <!-- key facts -->
      <tr><td class="rr-pad" style="padding:16px 24px 0;">
        {_facts_table(fact_rows)}
      </td></tr>

      {''.join(sections)}

      {f'<tr><td class="rr-pad" style="padding:24px 24px 0;">{cta}</td></tr>' if cta else ''}

      <!-- sign-off -->
      <tr><td class="rr-pad" style="padding:24px 24px 6px;">
        <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;border-top:1px solid {LINE};">
          <tr>
            <td valign="top" width="56" style="width:56px;padding:16px 12px 0 0;">
              <span style="display:inline-block;width:44px;height:44px;border-radius:22px;background:{BRAND};color:#ffffff;font-family:{FONT_MONO};font-size:14px;font-weight:700;text-align:center;line-height:44px;">{_esc(initials)}</span>
            </td>
            <td valign="top" style="padding-top:16px;">
              <div class="rr-muted" style="font-family:{FONT_SANS};font-size:12px;color:{MUTED};">Best regards,</div>
              <div class="rr-fact-val" style="font-family:{FONT_SANS};font-size:14.5px;font-weight:700;color:{INK};margin-top:2px;">{_esc(agent_name)}</div>
              <div class="rr-muted" style="font-family:{FONT_SANS};font-size:12px;line-height:1.55;color:{MUTED};">
                {_esc(agent_role)}<br>
                <a href="mailto:{_esc(agent_email)}" style="font-family:{FONT_MONO};font-size:12px;color:{BRAND_DARK};text-decoration:none;">{_esc(agent_email)}</a>
              </div>
            </td>
          </tr>
        </table>
      </td></tr>

      <!-- footer -->
      <tr><td class="rr-pad rr-footer" style="padding:14px 24px 18px;background:{SOFT};border-top:1px solid {LINE};">
        <div class="rr-muted" style="font-family:{FONT_MONO};font-size:10.5px;line-height:1.7;color:{MUTED};">
          Automated incident notification from the <span style="color:{SLATE};font-weight:700;">IT Admin Agent</span>, verified against live telemetry before sending.
          {f'<br>Recipients: {_esc(recipients)}' if recipients else ''}
          <br>Reply in this thread only to add human context — automated replies loop back to the agent mailbox.
          <br><span style="letter-spacing:.06em;text-transform:uppercase;font-size:10px;">Rohan Run Place · a1 · micro-1 · micro-2</span>
        </div>
      </td></tr>

    </table>

  </td></tr>
</table>
</body>
</html>"""

    # ------------------------- plain text alternative ---------------------- #
    width = 72

    def wrap(text: str, indent: str = "", hang: str = "") -> List[str]:
        return textwrap.fill(
            text,
            width=width,
            initial_indent=indent,
            subsequent_indent=hang or indent,
        ).splitlines()

    def field(label: str, value: str) -> str:
        return f"{label:<15}: {value}"

    plain_lines: List[str] = []
    plain_lines.append("=" * width)
    plain_lines.append("ROHAN RUN PLACE — INCIDENT NOTIFICATION")
    plain_lines.append("=" * width)
    plain_lines.append(f"[{severity} · {sev_label.upper()}] {title}")
    if incident_id:
        plain_lines.append(field("Incident", incident_id))
    plain_lines.append(field("Kind", kind_label))
    plain_lines.append(field("Status", status_key))
    if detected:
        plain_lines.append(field("Detected", detected))
    if acknowledged:
        plain_lines.append(field("Acknowledged", acknowledged))
    if eta:
        plain_lines.append(field("Next update", eta))
    if environment:
        plain_lines.append(field("Environment", environment))
    if source:
        plain_lines.append(field("Detected by", source))
    plain_lines.append("-" * width)

    def plain_section(title_: str, lines: List[str]) -> None:
        plain_lines.append("")
        plain_lines.append(title_.upper())
        plain_lines.extend(lines)

    if summary:
        plain_section("Summary", wrap(summary))
    if impact:
        plain_section("Impact", [l for i in impact for l in wrap(i, "  - ", "    ")])
    if actions:
        plain_section("Actions taken", [l for n_, a in enumerate(actions, 1) for l in wrap(a, f"  {n_}. ", "     ")])
    if root_cause:
        plain_section("Root cause", wrap(root_cause))
    if evidence:
        plain_section("Verification evidence", [l for i in evidence for l in wrap(i, "  - ", "    ")])
    if next_steps:
        plain_section("Next steps", [l for i in next_steps for l in wrap(i, "  - ", "    ")])
    if issue_url:
        plain_lines += ["", field("Incident URL", issue_url)]
    plain_lines += [
        "",
        "-" * width,
        "Best regards,",
        agent_name,
        agent_role,
        agent_email,
        "",
        "Automated incident notification from the IT Admin Agent (Rohan Run Place).",
    ]
    return "\n".join(plain_lines), html_doc


def sample() -> Tuple[str, str]:
    return render(
        kind="eta",
        incident_id="ROH-142",
        title="Authelia SSO unavailable — login blocked for all users",
        severity="SEV-1",
        status="investigating",
        detected="2026-12-13 10:42 UTC",
        acknowledged="2026-12-13 10:44 UTC",
        eta="11:15 UTC (estimate, will update by 11:00 UTC)",
        summary=(
            "Authelia returned HTTP 502 at 10:42 UTC after the `authelia` container restarted. "
            "Logins to every SSO-protected service are failing; existing sessions remain valid."
        ),
        impact=[
            "New logins to all `*.rohan.run.place` apps fail with a redirect loop.",
            "Existing Authelia sessions (up to 1 h TTL) continue to work.",
            "Mail, DNS and the AI Gateway are unaffected.",
        ],
        actions=[
            "10:43 UTC — Alert received from Uptime Kuma (`Authelia SSO` DOWN).",
            "10:44 UTC — Confirmed with `docker inspect authelia`: exit code 137 (OOM-killed).",
            "10:46 UTC — Raised container memory limit and restarted `authelia`; health check passing.",
            "10:49 UTC — Re-verified SSO flow end-to-end with an authenticated request.",
            "Added a follow-up monitor for container OOM restarts",
        ],
        root_cause="Awaiting confirmation from `authelia` logs; leading hypothesis is host memory pressure evicting the container.",
        evidence=[
            "`docker ps` reports `authelia` healthy since 10:46 UTC.",
            "`https://auth.rohan.run.place/api/health` returns `OK`.",
        ],
        next_steps=[
            "Pin `authelia` memory with a compose limit and add a Kuma monitor for OOM restarts.",
            "Publish the final RCA to `Memory/incidents.md`.",
        ],
        issue_url="https://paperclip.rohan.run.place/issues/ROH-142",
        recipients="rohan@, admin@, jatin@, it@",
        environment="Production · a1 · micro-1 · micro-2",
        source="Uptime Kuma (Authelia SSO monitor)",
    )
