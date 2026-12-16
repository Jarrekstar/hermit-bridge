"""Standing facts reader merging Hermit's `watch-guide.json` with local `facts.json`."""
from __future__ import annotations

import json
from pathlib import Path

from . import bridge_ref

FILE = "facts.json"


def load(home: Path) -> list[dict]:
    try:
        raw = json.loads((Path(home) / "redde-push" / FILE).read_text())
        items = raw.get("facts") if isinstance(raw, dict) else raw
        return [f for f in items or [] if isinstance(f, dict) and f.get("t")]
    except Exception:
        return []


def texts(home: Path) -> list[str]:
    out = [str(f["t"]) for f in load(home)]
    # Also surface Hermit's own Watch Guide lines to judge.py.
    try:
        guide_path = bridge_ref.hermes_home() / "app-bridge" / "watch-guide.json"
        if guide_path.exists():
            guide = json.loads(guide_path.read_text())
            owner = str(guide.get("owner") or "").strip()
            if owner:
                out.append(owner[:300])
            for entry in guide.get("entries") or []:
                if isinstance(entry, dict) and entry.get("status") == "active" and entry.get("text"):
                    out.append(str(entry["text"]))
    except Exception:
        pass
    return list(dict.fromkeys(out))
