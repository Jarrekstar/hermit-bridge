"""Runtime bridge handle and Hermit Tidings / Push / Held-Back helpers for bridge/custom."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_lock = threading.Lock()
_bridge: Any = None


def set_bridge(module: Any) -> None:
    global _bridge
    _bridge = module


def get_bridge() -> Any:
    return _bridge


def hermes_home() -> Path:
    """Real Hermes home where `.env`, `config.yaml`, and `hermit/` live."""
    raw = os.environ.get("HERMES_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def custom_home() -> Path:
    """Isolated state root (`~/.hermes/app-bridge`), so `Path(home) / 'redde-push'` never clashes with stock redde-push."""
    raw = os.environ.get("HERMIT_CUSTOM_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    bridge = get_bridge()
    if bridge is not None and hasattr(bridge, "STATE"):
        return Path(bridge.STATE)
    return hermes_home() / "app-bridge"


def default_profile() -> str:
    bridge = get_bridge()
    if bridge is None:
        return "default"
    try:
        known = bridge.homes()
        chosen = bridge.tidings_state().get("chat")
        if chosen and chosen in known:
            return chosen
        return "default" if "default" in known else next(iter(known), "default")
    except Exception:
        return "default"


def emit_tiding(
    card_id: str,
    title: str,
    body: str,
    *,
    kind: str = "headsup",
    source: str = "Home Hub",
    request: str = "",
    notify: bool = False,
    urgent: bool = False,
    profile: str | None = None,
    extra: dict | None = None,
    now: float | None = None,
) -> dict | None:
    """Insert or update a card in Hermit's Tidings feed and optionally send a sealed push."""
    now = time.time() if now is None else now
    clean_id = str(card_id or "").strip() or ("custom-" + hashlib.sha256(f"{title}:{body}".encode()).hexdigest()[:12])
    clean_title = " ".join(str(title or "").split())[:80]
    clean_body = str(body or "").strip()[:320]
    if not clean_title:
        return None
    card: dict[str, Any] = {
        "id": clean_id,
        "key": clean_id,
        "kind": kind if kind in ("action", "trip", "followup", "headsup", "link") else "headsup",
        "title": clean_title,
        "body": clean_body,
        "at": now,
        "from": [str(source)[:40]],
        "custom": True,
    }
    if urgent:
        card["urgent"] = True
    target_profile = profile or default_profile()
    if request:
        card["action"] = {"bot": target_profile, "label": "Do it", "message": str(request)[:400]}
    if isinstance(extra, dict):
        for k, v in extra.items():
            if k not in card and v is not None:
                card[k] = v

    bridge = get_bridge()
    if bridge is None:
        return card

    try:
        with bridge.tidings_lock:
            latest = bridge.tidings_state()
            closed = latest.get("closed") or {}
            # Allow updating an existing card or replacing a newly fired rule card.
            closed.pop(clean_id, None)
            latest["closed"] = closed
            kept = [old for old in latest.get("cards") or [] if old.get("id") != clean_id]
            limit = getattr(bridge, "TIDINGS_KEPT", 30)
            latest["cards"] = ([card] + kept)[:limit]
            bridge.save_tidings(latest)
    except Exception:
        return card

    if notify:
        try:
            bridge.push(target_profile, clean_body or clean_title, data={"screen": "tidings"}, title=clean_title)
        except Exception:
            pass
    return card


def remove_tiding(card_id: str) -> bool:
    """Remove a cleared alert card (e.g., rules.py `until_clear`) from Hermit's Tidings feed."""
    bridge = get_bridge()
    if bridge is None or not card_id:
        return False
    try:
        with bridge.tidings_lock:
            latest = bridge.tidings_state()
            before = latest.get("cards") or []
            after = [c for c in before if c.get("id") != card_id]
            if len(after) == len(before):
                return False
            latest["cards"] = after
            bridge.save_tidings(latest)
            return True
    except Exception:
        return False


# ---- Held-Back store (gated / quiet cards, never dropped) ----------------------------------------

HELD_FILE = "held_back.json"
HELD_KEEP = 60


def _held_path(home: Path) -> Path:
    return Path(home) / "redde-push" / HELD_FILE


def load_held_back(home: Path | None = None) -> list[dict]:
    root = custom_home() if home is None else Path(home)
    try:
        raw = json.loads(_held_path(root).read_text())
        return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
    except Exception:
        return []


def save_held_back(home: Path, entries: list[dict]) -> None:
    path = _held_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(entries[:HELD_KEEP], ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def add_held_back(home: Path, items: list[dict], *, reason: str = "", source: str = "", now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        kept = load_held_back(home)
        seen = {x.get("id") for x in kept}
        added = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("t") or item.get("title") or "").strip()
            body = str(item.get("b") or item.get("body") or "").strip()
            req = str(item.get("r") or item.get("request") or (item.get("action") or {}).get("message") or "").strip()
            if not title:
                continue
            item_id = str(item.get("id") or "") or hashlib.sha256(f"{title}:{req}".encode()).hexdigest()[:12]
            if item_id in seen:
                continue
            seen.add(item_id)
            added.append({
                "id": item_id,
                "title": title[:80],
                "body": body[:320],
                "request": req[:400],
                "reason": reason[:60],
                "source": source[:40],
                "at": now,
            })
        if added:
            save_held_back(home, added + kept)


def dismiss_held_back(home: Path, item_id: str) -> bool:
    with _lock:
        kept = load_held_back(home)
        after = [x for x in kept if x.get("id") != item_id]
        if len(after) == len(kept):
            return False
        save_held_back(home, after)
        return True


def resolve_llm_call(call=None):
    """Return an auxiliary LLM callable: explicit `call`, Hermes `agent.auxiliary_client.call_llm`,
    or a fallback backed by Hermit's own `voice_worker` / `tidings_oneshot`."""
    if call is not None:
        return call
    try:
        from agent.auxiliary_client import call_llm
        return call_llm
    except Exception:
        pass

    bridge = get_bridge()
    if bridge is None:
        return None

    def _hermit_call(*, task: str = "aux", messages: list[dict] | None = None, max_tokens: int = 800,
                     temperature: float = 0.0, tools=None, timeout: float = 30.0, **_kwargs) -> str:
        msgs = messages or []
        # 1. Prefer Hermit's warm VoiceWorker `think` op if available.
        worker = getattr(bridge, "voice_worker", None)
        if worker is not None and hasattr(worker, "call"):
            try:
                ans = worker.call({
                    "op": "think",
                    "messages": msgs,
                    "max_tokens": int(max_tokens),
                    "temperature": float(temperature),
                }, timeout=float(timeout))
                if isinstance(ans, dict) and ans.get("text"):
                    return str(ans["text"])
            except Exception:
                pass
        # 2. Fallback to Hermit's isolated `tidings_oneshot`.
        if hasattr(bridge, "tidings_oneshot"):
            prompt = "\n\n".join(
                f"{str(m.get('role') or 'user').upper()}:\n{str(m.get('content') or '')}"
                for m in msgs if isinstance(m, dict)
            )
            return str(bridge.tidings_oneshot(prompt, label=task) or "")
        raise RuntimeError("No auxiliary LLM available")

    return _hermit_call
