"""Hermit-native `core` facade mapping Redde's Store/Pusher/push/clear_note onto Hermit Tidings & E2E Push."""
from __future__ import annotations

import secrets
import socket
import time
from pathlib import Path

from . import bridge_ref

LEVELS = ("quiet", "look", "now")


class Gone(Exception):
    pass


class NoCalls(Exception):
    pass


def host_name() -> str:
    return socket.gethostname().split(".")[0] or "host"


def clipped(text: str, limit: int, lines: bool = False) -> str:
    text = str(text or "").strip() if lines else " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def marked(made: dict, level: str = "now") -> dict:
    if level in LEVELS:
        made["l"] = level
    return made


def clear_note(note_ids: list[str]) -> dict:
    return {"v": 1, "k": "clear", "at": int(time.time()), "b": ",".join(str(i) for i in note_ids if i)}


def routine_note(
    profile: str,
    display_name: str,
    title: str,
    body: str,
    failed: bool = False,
    brief: str = "",
    starts: str = "",
    where: str = "",
    goal: str = "",
    progress: str = "",
    session: str = "",
    weather: str = "",
) -> dict:
    made: dict = {
        "v": 1,
        "k": "routine",
        "m": secrets.token_hex(6),
        "at": int(time.time()),
        "n": host_name(),
        "p": clipped(profile or "default", 64),
        "t": clipped(title, 80),
        "b": clipped(body, 600, lines=True),
    }
    if display_name:
        made["d"] = clipped(display_name, 40)
    if failed:
        made["w"] = "failed"
    if brief:
        made["x"] = "brief"
        made["i"] = clipped(brief, 40)
    if where:
        made["e"] = clipped(where, 120)
    return made


def ideas_note(profile: str, name: str, ideas: list[dict], batch_id: str) -> dict:
    return {
        "v": 1,
        "k": "ideas",
        "m": batch_id or secrets.token_hex(6),
        "at": int(time.time()),
        "n": host_name(),
        "p": clipped(profile or "default", 64),
        "d": clipped(name or "Home Hub", 40),
        "y": ideas,
    }


class Store:
    """Thin device store backed by Hermit's `load_devices()` (or a virtual local device when running headless/tests)."""

    def __init__(self, home: Path | None = None):
        self.home = Path(home) if home is not None else bridge_ref.custom_home()

    @property
    def devices(self) -> list[dict]:
        bridge = bridge_ref.get_bridge()
        if bridge is not None and hasattr(bridge, "load_devices"):
            try:
                devs = bridge.load_devices()
                if devs:
                    return [{"id": d.get("token", f"dev-{i}")[:12], "name": d.get("name") or "Hermit", "hermit": d}
                            for i, d in enumerate(devs) if isinstance(d, dict)]
            except Exception:
                pass
        # Always provide a virtual Tidings target so local cards/Mini App still receive updates before first phone push reg.
        return [{"id": "tidings-local", "name": "Hermit Tidings", "virtual": True}]

    def unmuted(self, devices: list[dict], key: str = "") -> list[dict]:
        return list(devices)

    def job_choice(self, key: str) -> str:
        return ""

    def remove(self, device_id: str) -> None:
        pass


def push(device: dict, made: dict, ttl: int = 3600, call: bool = False) -> dict:
    """Deliver a `made` note through Hermit Tidings + E2E push, or remove cleared cards on `k == 'clear'`."""
    if made.get("k") == "clear":
        ids = [x.strip() for x in str(made.get("b") or "").split(",") if x.strip()]
        removed = sum(1 for cid in ids if bridge_ref.remove_tiding(cid))
        return {"ok": True, "cleared": removed}

    note_id = str(made.get("m") or secrets.token_hex(6))
    made["m"] = note_id
    quiet = made.get("z") == "drawer" or made.get("l") == "quiet"
    urgent = made.get("l") == "now"
    profile = str(made.get("p") or bridge_ref.default_profile())

    if made.get("k") == "ideas":
        cards = made.get("y") or []
        first = cards[0] if cards and isinstance(cards[0], dict) else {}
        title = str(first.get("t") or made.get("d") or "Idea")
        body = str(first.get("b") or "")
        req = str(first.get("r") or "")
    else:
        title = str(made.get("t") or "Update")
        body = str(made.get("b") or "")
        req = ""

    bridge_ref.emit_tiding(
        note_id,
        title,
        body,
        kind="headsup" if urgent else "action",
        source=str(made.get("d") or "Home Hub"),
        request=req,
        notify=(not quiet) and (not device.get("virtual")),
        urgent=urgent,
        profile=profile,
    )
    return {"ok": True, "id": note_id}


class Pusher:
    """Synchronous Hermit bridge delivery wrapper matching `core.Pusher(store).send(targets, made)`."""

    def __init__(self, store: Store, **_kwargs):
        self.store = store

    def send(self, targets: list[dict], made: dict) -> int:
        if not targets:
            return 0
        # Hermit's `bridge.push()` fans out to all devices itself, so emit once per note.
        primary = next((d for d in targets if not d.get("virtual")), targets[0])
        push(primary, made)
        try:
            from . import receipts
            for dev in targets:
                receipts.record_sent(self.store.home, made, dev, True, status="200")
        except Exception:
            pass
        return len(targets)
