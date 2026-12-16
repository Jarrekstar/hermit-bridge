"""Follow-through facade for people.py (reads/writes local `followthrough.json`, fed by Gmail contact-cadence sync)."""
from __future__ import annotations

import json
import os
from pathlib import Path

FILE = "followthrough.json"


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


def load(home: Path) -> dict:
    try:
        raw = json.loads(_path(home).read_text())
        if isinstance(raw, dict):
            raw.setdefault("items", {})
            raw.setdefault("people", {})
            return raw
    except Exception:
        pass
    return {"items": {}, "people": {}}


def save(home: Path, data: dict) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)
