"""Email text extraction (preserving Alza/courier HTML table breaks) + Gmail (`gog`) parcel sync."""
from __future__ import annotations

import base64
import datetime
import email.utils
import html
import json
import logging
import re
import time
import unicodedata
from pathlib import Path

from . import bridge_ref

log = logging.getLogger("hermit_custom")

TEXT_LIMIT = 24_000
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_HTML_START = re.compile(
    r"\A[\s\ufeff]*(?:<!--.*?-->\s*)*"
    r"(?:<!doctype\s+html\b|<(?:html|head|body|meta|style|div|table|tbody|tr|td|p|span|br|blockquote)(?=[\s/>]))",
    re.I | re.S,
)
_TAGS = re.compile(r"<(?:script|style|head)\b[^>]*>.*?</(?:script|style|head)\s*>", re.S | re.I)
_ANCHOR = re.compile(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.S | re.I)
# Ends lines at block/table cell boundaries so Alza/courier label/value rows stay separated.
_BREAKS = re.compile(r"</?(?:br|p|div|tr|li|h[1-6]|table|blockquote|hr)\b[^>]*>|</t[dh]\s*>", re.I)


def plain(text: str, limit: int = TEXT_LIMIT) -> str:
    """Clean email text: invisible chars, controls, and excess whitespace removed."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _INVISIBLE.sub("", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    return text[:limit] + (" …" if len(text) > limit else "")


def html_text(markup: str) -> tuple[str, list[dict]]:
    """HTML body as plain text, preserving table-cell line breaks."""
    links: list[dict] = []

    def anchor(m):
        url, label = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if url.startswith(("http://", "https://")) and len(links) < 30:
            links.append({"text": html.unescape(label)[:80], "url": url[:500]})
        return label

    markup = re.sub(r"<!--.*?-->", "", markup or "", flags=re.S)
    markup = _TAGS.sub("", markup)
    markup = re.sub(r"<(?:script|style|head)\b.*$", "", markup, flags=re.S | re.I)
    markup = _ANCHOR.sub(anchor, markup)
    markup = _BREAKS.sub("\n", markup)
    return html.unescape(re.sub(r"<[^>]+>", "", markup)), links


def body_of(msg) -> tuple[str, list[dict], list[dict]]:
    """A parsed `email.message.Message`'s text (plain preferred), links, and attachments."""
    text, markup, attachments = "", "", []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        ctype = part.get_content_type()
        if disposition == "attachment" or (part.get_filename() and ctype not in ("text/plain", "text/html")):
            payload = part.get_payload(decode=True) or b""
            attachments.append({"name": (part.get_filename() or "attachment")[:120], "size": len(payload)})
            continue
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(part.get_content_charset() or "utf-8", "replace")
        if ctype == "text/plain" and not text:
            text = str(content)
        elif ctype == "text/html" and not markup:
            markup = str(content)
    links: list[dict] = []
    if markup:
        converted, links = html_text(markup)
        if not plain(text):
            text = converted
    return text, links, attachments


# ---- Gmail (`gog`) courier parcel sync ----------------------------------------------------------

def _b64_decode(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", "replace")
    except Exception:
        return ""


def _extract_gmail_payload(payload: dict) -> tuple[str, str]:
    """Return (plain_text, html_markup) from a Gmail API message payload."""
    text, markup = "", ""

    def walk(part: dict):
        nonlocal text, markup
        if not isinstance(part, dict):
            return
        mime = str(part.get("mimeType") or "").lower()
        body_data = (part.get("body") or {}).get("data") or ""
        if mime == "text/plain" and body_data and not text:
            text = _b64_decode(body_data)
        elif mime == "text/html" and body_data and not markup:
            markup = _b64_decode(body_data)
        for child in part.get("parts") or []:
            walk(child)

    walk(payload or {})
    return text, markup


def _gmail_headers(payload: dict) -> dict[str, str]:
    headers: dict[str, str] = {}
    for row in (payload or {}).get("headers") or []:
        if isinstance(row, dict) and row.get("name"):
            headers[str(row["name"]).lower()] = str(row.get("value") or "")
    return headers


def _parse_date_ts(raw_date: str, internal_ms=None, fallback: float = 0.0) -> float:
    if internal_ms:
        try:
            val = float(internal_ms)
            return val / 1000.0 if val > 1e12 else val
        except (TypeError, ValueError):
            pass
    if raw_date:
        try:
            dt = email.utils.parsedate_to_datetime(raw_date)
            if dt is not None:
                return dt.timestamp()
        except Exception:
            pass
        try:
            return datetime.datetime.fromisoformat(raw_date.replace("Z", "+00:00")).timestamp()
        except Exception:
            pass
    return fallback


def _courier_search_terms(home: Path) -> list[str]:
    """Sender domains/keywords from `parcel_layouts.json` for fast Gmail search."""
    from . import parcellayouts as engine

    layouts = engine.load(home)[0]
    terms: list[str] = []
    for desc in layouts.get("descriptors") or []:
        if desc.get("disabled"):
            continue
        for sender in (desc.get("match") or {}).get("senders") or []:
            clean = str(sender).strip().lstrip("@").lower()
            if clean and clean not in terms:
                terms.append(clean)
    return terms


def _gog_message_to_parcel_input(raw: dict, account: str, now: float) -> tuple[dict, str] | None:
    """Normalize a `gog gmail get` JSON payload into `(message_dict, plain_text)` for `parcels.after_sync`."""
    if not isinstance(raw, dict):
        return None
    msg = raw.get("message") if isinstance(raw.get("message"), dict) else raw
    msg_id = str(msg.get("id") or raw.get("id") or "").strip()
    if not msg_id:
        return None
    payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
    headers = _gmail_headers(payload)
    sender = headers.get("from") or str(msg.get("from") or raw.get("from") or "")
    subject = headers.get("subject") or str(msg.get("subject") or raw.get("subject") or "")
    date_ts = _parse_date_ts(
        headers.get("date") or str(msg.get("date") or raw.get("date") or ""),
        msg.get("internalDate") or raw.get("internalDate"),
        fallback=now,
    )
    body_plain, body_html = _extract_gmail_payload(payload)
    # `gog` may also return top-level `body` / `text` / `html` fields depending on version.
    if not plain(body_plain) and isinstance(raw.get("body"), str):
        body_plain = raw["body"]
    if not plain(body_plain) and isinstance(raw.get("text"), str):
        body_plain = raw["text"]
    if not body_html and isinstance(raw.get("html"), str):
        body_html = raw["html"]
    if body_plain and _HTML_START.match(body_plain):
        # gog can label HTML documents or fragments as top-level "body".
        body_html, body_plain = body_plain, ''
    full_text = plain(body_plain)
    if not full_text and body_html:
        full_text = plain(html_text(body_html)[0])
    if not full_text:
        full_text = plain(str(msg.get("snippet") or raw.get("snippet") or ""))

    _disp, addr = email.utils.parseaddr(sender)
    message_dict = {
        "id": f"gmail:{account}:{msg_id}",
        "from": _disp or sender,
        "address": (addr or sender).strip().lower(),
        "subject": subject,
        "date": date_ts,
        "account": account,
    }
    return message_dict, full_text


def sync_gmail_parcels(
    home: Path,
    *,
    run_gog=None,
    accounts: list[str] | None = None,
    days: int = 14,
    limit: int = 30,
    now: float | None = None,
) -> dict:
    """Scan Gmail via Hermit's `gog` CLI for courier parcel mails and pass them into `parcels.ingest`."""
    from . import parcellayouts as engine
    from . import parcels

    now = time.time() if now is None else float(now)
    bridge = bridge_ref.get_bridge()
    gog = run_gog or (getattr(bridge, "run_gog", None) if bridge is not None else None)
    if gog is None:
        return {"scanned": 0, "updated": 0, "reason": "no_gog"}
    if accounts is None:
        if bridge is not None and hasattr(bridge, "calendar_accounts"):
            try:
                accounts = bridge.calendar_accounts()
            except Exception:
                accounts = []
        else:
            accounts = []
    if not accounts:
        return {"scanned": 0, "updated": 0, "reason": "no_accounts"}

    terms = _courier_search_terms(home)
    if not terms:
        return {"scanned": 0, "updated": 0, "reason": "no_layouts"}

    # Include forwarded parcel keywords in addition to courier domains.
    from_clause = " OR ".join(f"from:{t}" for t in terms[:20])
    query = f"newer_than:{int(days)}d (({from_clause}) OR csomagautomata OR foxpost OR alzabox OR packeta OR z-box OR gls)"

    seen_ids = set(parcels.load(home).get("seen_mails") or [])
    layouts = engine.load(home)[0]
    scanned = 0
    updated = 0

    for account in accounts:
        try:
            res = gog(["--readonly", "--account", account, "gmail", "search", query, "--max", str(limit)], timeout=30)
            if res.returncode != 0 or not (res.stdout or "").strip():
                continue
            found = json.loads(res.stdout)
        except Exception:
            log.debug("hermit-custom: gog gmail search failed for %s", account, exc_info=True)
            continue

        rows = found if isinstance(found, list) else (
            found.get("messages") or found.get("threads") or found.get("results") or []
        )
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            msg_id = str(row.get("id") or row.get("messageId") or "").strip()
            if not msg_id:
                continue
            scoped_id = f"gmail:{account}:{msg_id}"
            if scoped_id in seen_ids:
                continue
            try:
                got = gog(["--readonly", "--account", account, "gmail", "get", msg_id], timeout=25)
                if got.returncode != 0 or not (got.stdout or "").strip():
                    continue
                detail = json.loads(got.stdout)
            except Exception:
                continue
            parsed_pair = _gog_message_to_parcel_input(detail, account, now)
            if parsed_pair is None:
                continue
            scanned += 1
            msg_dict, full_text = parsed_pair
            try:
                if parcels.ingest(home, msg_dict, full_text, now=now, layouts=layouts) is not None:
                    updated += 1
            except Exception:
                log.debug("hermit-custom: parcels.ingest failed for %s", scoped_id, exc_info=True)

    return {"scanned": scanned, "updated": updated}


def sync_gmail_people_cadence(
    home: Path,
    *,
    run_gog=None,
    accounts: list[str] | None = None,
    days: int = 30,
    limit: int = 40,
    now: float | None = None,
) -> dict:
    """Update `followthrough.json['people']` with recent Gmail contact timestamps so `people.py`
    cadence & gone-quiet nudges work on Hermit without full Follow-Through."""
    from . import followthrough

    now = time.time() if now is None else float(now)
    bridge = bridge_ref.get_bridge()
    gog = run_gog or (getattr(bridge, "run_gog", None) if bridge is not None else None)
    if gog is None:
        return {"scanned": 0, "updated": 0, "reason": "no_gog"}
    if accounts is None:
        if bridge is not None and hasattr(bridge, "calendar_accounts"):
            try:
                accounts = bridge.calendar_accounts()
            except Exception:
                accounts = []
        else:
            accounts = []
    if not accounts:
        return {"scanned": 0, "updated": 0, "reason": "no_accounts"}

    own = {str(a).strip().lower() for a in accounts if a}
    ft = followthrough.load(home)
    ppl = ft.setdefault("people", {})
    scanned = 0
    touched = 0

    for account in accounts:
        try:
            res = gog(
                ["--readonly", "--account", account, "gmail", "search", f"newer_than:{int(days)}d", "--max", str(limit)],
                timeout=30,
            )
            if res.returncode != 0 or not (res.stdout or "").strip():
                continue
            found = json.loads(res.stdout)
        except Exception:
            continue

        rows = found if isinstance(found, list) else (
            found.get("messages") or found.get("threads") or found.get("results") or []
        )
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            scanned += 1
            ts = _parse_date_ts(str(row.get("date") or ""), row.get("internalDate"), fallback=0.0)
            if ts <= 0:
                continue
            for field in ("from", "to", "sender", "recipients"):
                raw_val = row.get(field)
                if not raw_val:
                    continue
                vals = raw_val if isinstance(raw_val, list) else [str(raw_val)]
                for disp, addr in email.utils.getaddresses([str(v) for v in vals]):
                    addr = (addr or "").strip().lower()
                    if not addr or "@" not in addr or addr in own or "noreply" in addr or "no-reply" in addr:
                        continue
                    entry = ppl.get(addr) if isinstance(ppl.get(addr), dict) else {}
                    seen = [float(t) for t in entry.get("seen") or [] if isinstance(t, (int, float))]
                    if all(abs(t - ts) > 60 for t in seen):
                        seen.append(ts)
                        seen = sorted(seen)[-30:]
                        touched += 1
                    entry["seen"] = seen
                    entry["last"] = max(float(entry.get("last") or 0), ts)
                    entry["count"] = max(int(entry.get("count") or 0), len(seen))
                    if disp and not entry.get("name"):
                        entry["name"] = disp[:80]
                    ppl[addr] = entry

    if touched:
        followthrough.save(home, ft)
    return {"scanned": scanned, "updated": touched}
