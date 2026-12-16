"""Proactivity dial (`off` / `less` / `normal` / `more`) matching redde-push's `proactive.py`."""
from __future__ import annotations

import json
from pathlib import Path

FILE = "proactive.json"
LEVELS = ("off", "less", "normal", "more")
SOON = frozenset({"security", "planned", "meeting", "bill", "trial", "expiry", "trip", "bounce"})
LESS_PER_DAY = 1
IGNORED_AT = {"more": 6}
REFUSED = "Proactivity dial is set to Off: offer ideas only when asked."
ONE_A_DAY = "Proactivity dial is set to Less (1 unasked idea set per day already sent)."


def level(home: Path) -> str:
    try:
        said = json.loads((Path(home) / "redde-push" / FILE).read_text()).get("level")
    except Exception:
        return "normal"
    return said if said in LEVELS else "normal"


def set_level(home: Path, value: str) -> bool:
    if value not in LEVELS:
        return False
    path = Path(home) / "redde-push" / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps({"level": value}))
    tmp.replace(path)
    return True


def card_allowed(dial: str, kind: str = "", mark: str = "") -> bool:
    if dial == "off":
        return mark == "now"
    if dial == "less":
        return mark in ("now", "look") or kind in SOON
    return True


def ideas_refused(dial: str, mark: str, sent_today: int) -> str | None:
    if mark == "now":
        return None
    if dial == "off":
        return REFUSED
    if dial == "less" and sent_today >= LESS_PER_DAY:
        return ONE_A_DAY
    return None
