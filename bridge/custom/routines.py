"""Minimal routines facade for places.py and watchhealth.py."""
from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger("hermit_custom")

NOTIFY = "[redde-notify]"
_MODEL = re.compile(r"\s*\[redde-model:[^\]]+\]")


def job_mute(profile: str, job_id: str) -> str:
    return f"job:{profile}:{job_id}"


def quiet_if_drawer_only(store, profile: str, made: dict) -> None:
    if made.get("i") and hasattr(store, "job_choice") and store.job_choice(f"{profile}|{made['i']}") == "drawerOnly":
        made["z"] = "drawer"


def untagged(name: str) -> str:
    name = _MODEL.sub("", str(name or "")).strip()
    if (name.startswith("[bot:") or name.startswith(NOTIFY)) and "]" in name:
        return name.split("]", 1)[1].strip()
    return name


def set_model(home: Path, job: dict, model: str, provider: str, cron=None, rename: bool = True) -> str:
    if cron is None:
        try:
            from cron import jobs as cron
        except Exception:
            return "failed"
    job_id = str(job.get("id") or "")
    if not job_id:
        return "failed"
    updates = {"model": model or None, "provider": (provider or None) if model else None}
    try:
        with cron.use_cron_store(home):
            changed = cron.update_job(job_id, updates)
    except Exception:
        log.debug("hermit-custom: couldn't set model on %s", job_id, exc_info=True)
        return "failed"
    return "set" if changed else "failed"
