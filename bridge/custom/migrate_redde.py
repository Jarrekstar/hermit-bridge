"""One-shot state migration from `~/.hermes/redde-push/` into `~/.hermes/app-bridge/redde-push/`.

Never deletes or modifies source files so Redde and Hermit can run side-by-side safely.
Run directly: `python3 -m bridge.custom.migrate_redde`
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from . import bridge_ref

FILES = (
    "parcels.json",
    "parcel_layouts.json",
    "places.json",
    "lists.json",
    "gate.json",
    "wishes.json",
    "dont_suggest.json",
    "proactive.json",
    "people.json",
    "household.json",
    "rules.json",
    "rules.yaml",
    "facts.json",
    "followthrough.json",
    "watchrules.json",
    "watchhealth.json",
    "trace.jsonl",
    "receipts.json",
)


def migrate(
    src_home: Path | None = None,
    dst_home: Path | None = None,
    *,
    overwrite: bool = False,
) -> dict:
    src = (Path(src_home) if src_home else bridge_ref.hermes_home()) / "redde-push"
    dst = (Path(dst_home) if dst_home else bridge_ref.custom_home()) / "redde-push"
    copied, skipped, missing = [], [], []
    if not src.is_dir():
        return {"copied": [], "skipped": [], "missing": list(FILES), "error": f"{src} not found"}
    dst.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        sp = src / name
        dp = dst / name
        if not sp.is_file():
            missing.append(name)
            continue
        if dp.exists() and not overwrite:
            skipped.append(name)
            continue
        shutil.copy2(sp, dp)
        copied.append(name)
    return {"copied": copied, "skipped": skipped, "missing": missing}


if __name__ == "__main__":
    overwrite = "--force" in sys.argv
    result = migrate(overwrite=overwrite)
    print(f"Copied: {len(result['copied'])} ({', '.join(result['copied']) or 'none'})")
    print(f"Skipped (already exist): {len(result['skipped'])} ({', '.join(result['skipped']) or 'none'})")
