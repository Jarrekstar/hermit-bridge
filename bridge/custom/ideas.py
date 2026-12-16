"""Hermit-native `ideas` facade: screens cards through `gate.py` + `judge.py` and delivers to Tidings / Held Back."""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

from . import bridge_ref, core, gate, proactive, receipts

BLOCKED = "dont_suggest.json"
BLOCKED_MOST = 80
SENT_FILE = "ideas_sent.json"
HOURLY = 6
DAY = 86400
HOUR = 3600


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", gate.fold(text)))


def _entries(home: Path, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    try:
        raw = json.loads((Path(home) / "redde-push" / BLOCKED).read_text())
    except Exception:
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        entry = item if isinstance(item, dict) else {"t": str(item)}
        until = entry.get("u")
        if until and float(until) < now:
            continue
        if entry.get("t"):
            out.append(entry)
    return out


def blocked(home: Path) -> list[str]:
    return [str(entry.get("t")) for entry in _entries(home)]


def _keep_blocked(home: Path, entries: list) -> None:
    path = Path(home) / "redde-push" / BLOCKED
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    clean = [e if isinstance(e, dict) else {"t": str(e)} for e in entries][:BLOCKED_MOST]
    tmp.write_text(json.dumps(clean, ensure_ascii=False))
    tmp.replace(path)


def block(home: Path, title: str, every: list[str] | None = None, until: float | None = None) -> bool:
    title = core.clipped(" ".join(str(title or "").split()), 60)
    if not _words(title):
        return False
    entry: dict = {"t": title}
    if every:
        entry["a"] = list(every)
    if until:
        entry["u"] = until
    _keep_blocked(home, [entry] + [e for e in _entries(home) if str(e.get("t") or "").lower() != title.lower()])
    return True


def unblock(home: Path, title: str) -> bool:
    low = str(title or "").strip().lower()
    entries = _entries(home)
    after = [e for e in entries if str(e.get("t") or "").lower() != low]
    if len(after) == len(entries):
        return False
    _keep_blocked(home, after)
    return True


def _matches_block(entry: dict, title: str, body: str) -> bool:
    hay = _words(f"{title} {body}")
    every = entry.get("a")
    if isinstance(every, list) and every:
        return all(gate.fold(w) in gate.fold(f"{title} {body}") for w in every if w)
    needle = _words(str(entry.get("t") or ""))
    return bool(needle) and needle <= hay


def wanted(home: Path, ideas: list[dict], now: float | None = None) -> list[dict]:
    entries = _entries(home, now)
    if not entries:
        return ideas
    return [c for c in ideas if not any(_matches_block(e, str(c.get("t") or ""), str(c.get("b") or "")) for e in entries)]


def cleaned(ideas) -> list[dict]:
    out: list[dict] = []
    for raw in ideas if isinstance(ideas, list) else []:
        if not isinstance(raw, dict):
            continue
        title = core.clipped(str(raw.get("title") or raw.get("t") or ""), 80)
        body = core.clipped(str(raw.get("body") or raw.get("b") or ""), 320, lines=True)
        request = core.clipped(str(raw.get("request") or raw.get("r") or ""), 400)
        if not title or not request:
            continue
        item = {"t": title, "b": body, "r": request}
        if raw.get("kind"):
            item["kind"] = str(raw["kind"])
        out.append(item)
    return out[:6]


def _sent_path(home: Path) -> Path:
    return Path(home) / "redde-push" / SENT_FILE


def sent_lately(home: Path, profile: str, now: float, window: float = HOUR) -> list[float]:
    try:
        raw = json.loads(_sent_path(home).read_text())
        times = raw.get(profile) or [] if isinstance(raw, dict) else []
        return [float(t) for t in times if now - float(t) < window]
    except Exception:
        return []


def _record_sent(home: Path, profile: str, now: float) -> None:
    try:
        raw = json.loads(_sent_path(home).read_text()) if _sent_path(home).exists() else {}
    except Exception:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    times = [float(t) for t in raw.get(profile) or [] if now - float(t) < DAY]
    times.append(now)
    raw[profile] = times[-50:]
    path = _sent_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(raw))
    tmp.replace(path)


def offer(
    store: core.Store,
    home: Path,
    profile: str,
    name: str,
    ideas,
    now: float | None = None,
    level: str = "",
    dialed: bool = False,
    kinds: list[str] | None = None,
    quiet: bool = False,
) -> dict:
    """Screen idea cards through `gate.py`, then route loud cards to Tidings+Push and quiet/gated cards to Held Back."""
    now = time.time() if now is None else float(now)
    dial = proactive.level(home)
    if not dialed:
        refused = proactive.ideas_refused(dial, level, len(sent_lately(home, profile, now, DAY)))
        if refused:
            return {"error": refused}
    given = cleaned(ideas)
    kept = wanted(home, given, now)
    if given and not kept:
        return {"error": "Blocked by standing mute wishes (Don't Suggest)."}
    if not kept:
        return {"error": "No ideas to send: each card needs title and request."}

    place_linked = dialed and level == "now" and "errand" in (kinds or [])
    if not place_linked and len(sent_lately(home, profile, now)) >= HOURLY:
        return {"error": f"Rate limit: already sent {HOURLY} idea sets in the last hour."}

    note_id = uuid.uuid4().hex[:16]
    made = core.marked(core.ideas_note(profile, name, kept, note_id), level)
    if quiet:
        made["z"] = "drawer"

    # Run through the unified gate (mutates `made` in-place: sets `z = "drawer"` when gated).
    source = "redde" if dialed else "agent"
    if not quiet:
        gate.screen_safely(home, made, kinds=kinds or [], source=source, now=now)

    is_quiet = made.get("z") == "drawer" or made.get("l") == "quiet"
    is_urgent = made.get("l") == "now"

    if is_quiet:
        # Quiet/gated cards are NEVER lost: saved in Held Back (Home Hub Mini App).
        # Arrival check-off cards (`quiet=True`) also land silently in Tidings without double-ringing.
        if quiet:
            for idx, card in enumerate(kept):
                cid = note_id if idx == 0 else f"{note_id}-{idx}"
                bridge_ref.emit_tiding(
                    cid,
                    card["t"],
                    card["b"],
                    kind="action",
                    source=name or "Home Hub",
                    request=card["r"],
                    notify=False,
                    urgent=False,
                    profile=profile or "default",
                    now=now,
                )
        else:
            bridge_ref.add_held_back(home, kept, reason="gated", source=name or source, now=now)
        _record_sent(home, profile, now)
        return {"sent": len(kept), "id": note_id, "note": note_id, "quiet": True}

    # Loud cards: inject into Hermit Tidings + send sealed E2E push notification.
    devices = store.devices if store is not None else []
    has_real_device = any(not d.get("virtual") for d in devices)
    for idx, card in enumerate(kept):
        cid = note_id if idx == 0 else f"{note_id}-{idx}"
        bridge_ref.emit_tiding(
            cid,
            card["t"],
            card["b"],
            kind="headsup" if is_urgent else "action",
            source=name or "Home Hub",
            request=card["r"],
            notify=(idx == 0) and has_real_device,
            urgent=is_urgent,
            profile=profile or "default",
            now=now,
        )
    try:
        for dev in devices:
            receipts.record_sent(home, made, dev, True, status="200", now=now)
    except Exception:
        pass
    _record_sent(home, profile, now)
    return {"sent": len(kept), "id": note_id, "note": note_id}
