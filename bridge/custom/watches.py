"""Minimal watches facade for watchrules.py and watchhealth.py (matches redde-push `[redde-watch:<id>]`)."""
from __future__ import annotations

import re

TAG = "[redde-watch:"
_ID = re.compile(r"\[(?:redde-watch|watch-id):([A-Za-z0-9_-]{1,40})\]", re.IGNORECASE)


def watch_id(text: str) -> str | None:
    match = _ID.search(text or "")
    return match.group(1) if match else None


def is_watch(job: dict) -> bool:
    name = str((job or {}).get("name") or "")
    return name.startswith(TAG) or bool(_ID.search(name))


def title(name: str) -> str:
    name = str(name or "")
    if name.startswith(TAG) and "]" in name:
        return name.split("]", 1)[1].strip()
    return _ID.sub("", name).strip()
