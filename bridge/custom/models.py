"""Plugin version reader for `status.py`."""
from __future__ import annotations

from pathlib import Path


def plugin_version() -> str:
    manifest = Path(__file__).resolve().parents[2] / "plugin.yaml"
    try:
        for line in manifest.read_text().splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return "0.0.0-fork"
