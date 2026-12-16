"""Follow-through facade for people.py (reads local followthrough.json + optional Gmail contact timestamps)."""
from __future__ import annotations

import json
from pathlib import Path

FILE = "followthrough.json"


def load(home: Path) -> dict:
    try:
        raw = json.loads((Path(home) / "redde-push" / FILE).read_text())
        if isinstance(raw, dict):
            raw.setdefault("items", {})
            raw.setdefault("people", {})
            return raw
    except Exception:
        pass
    return {"items": {}, "people": {}}
