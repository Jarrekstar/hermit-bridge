"""Minimal profile/home helper matching redde-push's `calls.caller`."""
from __future__ import annotations

from pathlib import Path


def caller(home: Path) -> tuple[str, Path]:
    home = Path(home)
    if home.parent.name == "profiles":
        return home.name, home.parent.parent
    return "default", home
