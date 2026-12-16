"""Minimal watches facade for watchrules.py and watchhealth.py."""
from __future__ import annotations

import re

TAG = "[watch]"
_ID = re.compile(r"\[watch-id:([a-z0-9_-]{4,40})\]", re.IGNORECASE)


def watch_id(text: str) -> str | None:
    match = _ID.search(text or "")
    return match.group(1) if match else None


def title(name: str) -> str:
    name = str(name or "")
    return name.split("]", 1)[1].strip() if name.startswith(TAG) and "]" in name else name
