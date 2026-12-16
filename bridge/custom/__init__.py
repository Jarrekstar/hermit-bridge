"""Jarrekstar custom intelligence package for `hermit-bridge`.

Integrates all 21+ ported proactive modules into Hermit with minimal `# fork:` hooks:
- Priority 1: Location-based parcel pickups & errands (`places`, `parcels`, `parcellayouts`, `parcelrepair`, `home-hub` Mini App, Card Designs).
- Priority 2: Background thinking, discovery & idea gating (`gate`, `judge`, `redact`, `trace`, `mind`, `briefings`, `receipts`) hooked into Hermit Tidings & Signals.
- Priority 3: Home/Car/Rules (`home`, `car`, `rules`), Household routines (`household`), People (`people`), Watch rules/health (`watchrules`, `recipes`, `watchhealth`), and unified `status`.
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from pathlib import Path

from . import (
    bridge_ref,
    briefings,
    car,
    core,
    gate,
    home as home_mod,
    household,
    ideas,
    judge,
    lists,
    mail,
    mind,
    parcels,
    people,
    places,
    proactive,
    receipts,
    rules,
    status,
    trace,
    watchhealth,
    watchrules,
)

log = logging.getLogger("hermit_custom")

_started = False
_start_lock = threading.Lock()
_loop_lock = threading.Lock()
_last_gmail_sync = 0.0
GMAIL_SYNC_EVERY = 300  # 5 minutes
LOOP_EVERY = 60         # 60 seconds


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def install_assets(hermes_dir: Path | None = None) -> dict:
    """Install/update the `home-hub` Mini App and 4 shared Card Designs into `~/.hermes/hermit/`."""
    target_home = Path(hermes_dir) if hermes_dir else bridge_ref.hermes_home()
    assets = _repo_root() / "assets"
    installed = {"mini_app": False, "cards": []}

    # 1. Install `home-hub` Mini App (and symlink into every named profile)
    src_app = assets / "mini-apps" / "home-hub"
    dst_app = target_home / "hermit" / "apps" / "home-hub"
    if src_app.is_dir():
        dst_app.mkdir(parents=True, exist_ok=True)
        for item in src_app.iterdir():
            if item.is_file():
                shutil.copy2(item, dst_app / item.name)
        installed["mini_app"] = True
        installed["profiles_linked"] = []
        profiles_dir = target_home / "profiles"
        if profiles_dir.is_dir():
            for prof in sorted(profiles_dir.iterdir()):
                if not prof.is_dir() or prof.name == "tidings":
                    continue
                if not ((prof / "config.yaml").exists() or (prof / ".env").exists()):
                    continue
                p_apps = prof / "hermit" / "apps"
                p_apps.mkdir(parents=True, exist_ok=True)
                link = p_apps / "home-hub"
                try:
                    if link.is_symlink() and link.resolve() != dst_app.resolve():
                        link.unlink()
                    if not link.exists():
                        link.symlink_to(dst_app)
                    installed["profiles_linked"].append(prof.name)
                except OSError:
                    pass

    # 2. Install shared Card Designs (preserve user's `off: true` toggle & populate preview)
    src_cards = assets / "shared-cards"
    dst_cards = target_home / "hermit" / "shared-cards"
    if src_cards.is_dir():
        dst_cards.mkdir(parents=True, exist_ok=True)
        card_builder = None
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("hermit_root_plugin", _repo_root() / "__init__.py")
            if spec and spec.loader:
                root_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(root_mod)
                card_builder = (root_mod.build_card, root_mod.fill)
        except Exception:
            card_builder = None
        for item in sorted(src_cards.glob("*.json")):
            dest = dst_cards / item.name
            try:
                new_data = json.loads(item.read_text())
                if dest.exists():
                    old_data = json.loads(dest.read_text())
                    if isinstance(old_data, dict) and old_data.get("off") is True:
                        new_data["off"] = True
                if card_builder and "preview" not in new_data and isinstance(new_data.get("sample"), dict):
                    tmpl = {k: new_data[k] for k in ("app", "title", "subtitle", "body", "status", "url", "fields", "blocks", "actions", "id") if k in new_data}
                    new_data["preview"] = card_builder[0](card_builder[1](tmpl, new_data["sample"]))
                tmp = dest.with_suffix(".tmp")
                tmp.write_text(json.dumps(new_data, ensure_ascii=False, indent=2))
                tmp.replace(dest)
                installed["cards"].append(item.stem)
            except Exception:
                log.debug("hermit-custom: failed installing card design %s", item.name, exc_info=True)
    return installed


def _ingest_hermit_device_places(custom_dir: Path, now: float) -> None:
    """Mirror fresh saved-place arrivals from Hermit's `device-data.json` into `places.py` as an extra hint."""
    bridge = bridge_ref.get_bridge()
    if bridge is None:
        return
    try:
        dev_file = Path(bridge.STATE) / "device-data.json"
        if not dev_file.exists():
            return
        loc = json.loads(dev_file.read_text()).get("location") or {}
        events = loc.get("events") or []
        if not events:
            return
        last = events[-1]
        if isinstance(last, dict) and last.get("kind") == "arrived" and last.get("place"):
            at = float(last.get("at") or 0)
            if now - at < 900:
                places.here(custom_dir, str(last["place"]), now=now)
    except Exception:
        pass


def tick(home_dir: Path | None = None, *, store: core.Store | None = None, now: float | None = None, sync_gmail: bool = True) -> dict:
    """One 60s background sensing/parcels/places/household/people pass under `_loop_lock` (deadlock-safe order)."""
    global _last_gmail_sync
    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    st = store or core.Store(c_home)
    out: dict = {}

    with _loop_lock:
        # 1. Gmail courier parcel scan + people contact-cadence sync (every 5 min)
        if sync_gmail and (now - _last_gmail_sync >= GMAIL_SYNC_EVERY):
            _last_gmail_sync = now
            try:
                out["gmail_parcels"] = mail.sync_gmail_parcels(c_home, now=now)
            except Exception as exc:
                out["gmail_parcels_err"] = type(exc).__name__
            try:
                out["gmail_people"] = mail.sync_gmail_people_cadence(c_home, now=now)
            except Exception as exc:
                out["gmail_people_err"] = type(exc).__name__

        # 2. Home sensing + 22 deterministic rules
        try:
            out["rules"] = rules.look(c_home, st, now=now)
        except Exception as exc:
            out["rules_err"] = type(exc).__name__

        # 3. Parcel expiry sweep + drift alert/self-repair
        try:
            def _send_drift(title: str, body: str) -> bool:
                return bool(bridge_ref.emit_tiding("", title, body, kind="headsup", source="Parcels", notify=True, now=now))
            out["parcels_sweep"] = parcels.sweep(c_home, now=now)
            out["parcels_tend"] = parcels.tend(c_home, _send_drift, now=now)
        except Exception as exc:
            out["parcels_err"] = type(exc).__name__

        # 4. Multi-source location fusion + verified arrival errand notices
        try:
            _ingest_hermit_device_places(c_home, now)
            out["places"] = places.look(c_home, st, now=now)
        except Exception as exc:
            out["places_err"] = type(exc).__name__

        # 5. Household HA routine learning & offers
        try:
            out["household"] = household.look(c_home, st, now=now)
        except Exception as exc:
            out["household_err"] = type(exc).__name__

        # 6. People birthdays / contact cadence nudges
        try:
            out["people"] = people.look(c_home, st, now=now)
        except Exception as exc:
            out["people_err"] = type(exc).__name__

    return out


def _custom_loop() -> None:
    time.sleep(15)
    while True:
        try:
            tick()
        except Exception as exc:
            print(f"custom loop: {type(exc).__name__}", flush=True)
        time.sleep(LOOP_EVERY)


def start(bridge_module) -> None:
    """Called once from `hermes_app_bridge.py` startup."""
    global _started
    with _start_lock:
        if _started:
            return
        _started = True
    bridge_ref.set_bridge(bridge_module)
    c_home = bridge_ref.custom_home()
    try:
        install_assets()
    except Exception as exc:
        print(f"custom assets: {type(exc).__name__}", flush=True)
    try:
        car.start(c_home)
    except Exception as exc:
        print(f"custom car: {type(exc).__name__}", flush=True)
    threading.Thread(target=_custom_loop, daemon=True, name="hermit-custom-loop").start()


# ---- Priority 2: Background Thinking, Discovery & Idea Gating (Tidings / Overview / Feedback) ----

def _open_parcels_lines(c_home: Path, now: float) -> list[str]:
    state = parcels.load(c_home)
    lines: list[str] = []
    for rec in (state.get("parcels") or {}).values():
        if not isinstance(rec, dict):
            continue
        st = rec.get("status") or rec.get("state")
        if st not in parcels.OPEN:
            continue
        courier = str(rec.get("display") or rec.get("courier") or "Parcel").strip()
        locker = str(rec.get("locker") or rec.get("address") or "").strip()
        code = str(rec.get("code_display") or rec.get("code") or rec.get("payment_code") or rec.get("pay_code") or "").strip()
        due = str(rec.get("deadline_label") or rec.get("deadline_text") or "").strip()
        parts = [p for p in (courier, locker, f"code {code}" if code else "", f"until {due}" if due else "") if p]
        if parts:
            lines.append("- " + " · ".join(parts))
    return lines[:10]


def tidings_context(home_dir: Path | None = None, now: float | None = None) -> str:
    """Grounded real-world context appended to Hermit's `tidings_material()` and `overview_material()`."""
    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    sections: list[str] = []

    try:
        m_lines = mind.context(c_home, now)
        if m_lines:
            sections.append("## Home, Car, People & Areas (live sensed)\n" + "\n".join(f"- {l}" for l in m_lines))
    except Exception:
        pass

    try:
        p_lines = _open_parcels_lines(c_home, now)
        if p_lines:
            sections.append("## Open Parcel Pickups\n" + "\n".join(p_lines))
    except Exception:
        pass

    try:
        held_line, _ = briefings.held_back(c_home, now)
        health_lines = briefings.health(c_home, now)
        b_lines = ([held_line] if held_line else []) + list(health_lines or [])
        if b_lines:
            sections.append("## Gate & System Health\n" + "\n".join(f"- {l}" for l in b_lines))
    except Exception:
        pass

    return "\n\n".join(sections)


def screen_tidings(
    cards: list[dict],
    *,
    source: str = "tidings",
    home_dir: Path | None = None,
    now: float | None = None,
) -> tuple[list[dict], list[dict]]:
    """Run discovered Hermit Tidings/Signals cards through `gate.py` + `judge.py`.

    Returns `(kept_for_tidings, held_back_cards)`. Urgent cards always pass untouched.
    """
    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    if not cards or not gate.enabled(c_home):
        return list(cards), []

    kept: list[dict] = []
    held: list[dict] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        if card.get("urgent") or card.get("custom"):
            kept.append(card)
            continue
        req = str((card.get("action") or {}).get("message") or card.get("title") or "")
        made = {
            "v": 1,
            "k": "ideas",
            "m": str(card.get("id") or ""),
            "p": str((card.get("action") or {}).get("bot") or "default"),
            "y": [{"t": str(card.get("title") or ""), "b": str(card.get("body") or ""), "r": req}],
        }
        gate.screen_safely(c_home, made, kinds=[str(card.get("kind") or source)], source=source, now=now)
        if made.get("z") == "drawer":
            held.append(card)
            bridge_ref.add_held_back(c_home, [card], reason="gate", source=source, now=now)
        else:
            kept.append(card)
    return kept, held


def on_tiding_feedback(
    card: dict | None,
    *,
    rating: str | None = None,
    outcome: str | None = None,
    note: str | None = None,
    home_dir: Path | None = None,
    now: float | None = None,
) -> None:
    """Feed Hermit Tidings ratings (`up`/`down` + note) and close outcomes (`done`/`dismissed`) into `gate.py`."""
    if not isinstance(card, dict):
        return
    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    title = str(card.get("title") or "")
    src = f"tidings:{card.get('kind') or 'action'}"

    if rating == "up" or outcome == "done":
        req = str((card.get("action") or {}).get("message") or title)
        try:
            trace.write(c_home, {
                "at": now,
                "kind": "taken",
                "sources": [src],
                "req": gate.request_id(req),
                "title": title[:80],
            })
        except Exception:
            pass
    elif rating == "down":
        try:
            trace.write(c_home, {
                "at": now,
                "kind": "rejected",
                "sources": [src],
                "title": title[:80],
                "note": str(note or "")[:160],
            })
        except Exception:
            pass
        if note and title:
            ideas.block(c_home, title)


def record_push(
    profile: str,
    title: str,
    ok: bool,
    *,
    status_code: str = "",
    device_id: str = "hermit",
    home_dir: Path | None = None,
    now: float | None = None,
) -> None:
    """Record Hermit `push()` outcomes in `receipts.py`."""
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    try:
        made = {"k": "push", "p": profile, "t": str(title or "")[:80], "m": f"h-{int(time.time())}"}
        receipts.record_sent(c_home, made, {"id": device_id[:12], "name": "Hermit"}, ok, status=status_code, now=now)
    except Exception:
        pass


# ---- Hermes Plugin Hooks & Tools (called from root `__init__.py`) -------------------------------

def on_turn(user_message: str, home_dir: Path | None = None, now: float | None = None) -> str:
    """`pre_llm_call`: tracks `gate.took()` and injects place-crossing, watch-rules, and household offer notes."""
    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    notes: list[str] = []
    try:
        gate.took(c_home, user_message, now=now)
    except Exception:
        pass
    try:
        hit = places.crossing(c_home, user_message, now=now)
        if hit:
            notes.append(hit)
    except Exception:
        pass
    try:
        w_note = watchrules.turn_note(c_home, user_message)
        if w_note:
            notes.append(w_note)
    except Exception:
        pass
    try:
        h_note = household.turn_note(c_home, user_message)
        if h_note:
            notes.append(h_note)
    except Exception:
        pass
    return "\n".join(notes)


def on_reply(
    user_message: str | None,
    assistant_response: str | None,
    *,
    profile: str = "default",
    home_dir: Path | None = None,
    now: float | None = None,
) -> dict:
    """`post_llm_call`: runs `watchrules.check()` and `watchhealth.record()` on cron/watch turns."""
    from . import watches as watches_mod

    now = time.time() if now is None else float(now)
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    umsg = str(user_message or "")
    reply = str(assistant_response or "")
    out: dict = {}

    wid = watches_mod.watch_id(umsg)
    is_cron = umsg.startswith("[Cronjob")
    if not wid and not is_cron:
        return out

    title = wid or "Routine"
    if is_cron:
        import re as _re
        m = _re.match(r'^\[Cronjob "([^"]+)"', umsg)
        if m:
            title = m.group(1)

    # 1. Watch hard-requirement verification (`watchrules.py`)
    if wid:
        try:
            route, cleaned, held = watchrules.check(c_home, wid, reply, title=title)
            out["watchrules"] = {"route": route, "held": held}
            if route == "quiet":
                bridge_ref.add_held_back(
                    c_home,
                    [{"title": f"Watch: {title}", "body": cleaned[:320], "request": f"Review watch {title}"}],
                    reason="watch_unconfirmed",
                    source="watch",
                    now=now,
                )
        except Exception:
            pass

    # 2. Failure-streak & credit-error monitoring (`watchhealth.py`)
    failed = "[CRON_FAILURE]" in reply or watchhealth.is_credit_error(reply)
    job = {"id": wid or f"cron:{title}", "name": f"[watch] {title}" if wid else title}
    try:
        alert = watchhealth.record(c_home, bridge_ref.hermes_home(), profile, job, failed=failed,
                                   error=reply[:300] if failed else "", now=now)
        if alert:
            out["watchhealth_alert"] = alert
            bridge_ref.emit_tiding(
                f"watchhealth-{job['id']}",
                alert.get("title") or f"Watch failing: {title}",
                alert.get("body") or reply[:240],
                kind="headsup",
                source="Watch Health",
                notify=True,
                urgent=True,
                profile=profile,
                now=now,
            )
    except Exception:
        pass
    return out


def on_tool_done(tool_name: str = "", args=None, result=None, home_dir: Path | None = None, **_kwargs) -> None:
    """`post_tool_call`: record saving-tool receipts in `trace.jsonl` for `redde_why`."""
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    try:
        trace.saved(c_home, str(tool_name or ""), args, result)
    except Exception:
        pass


def fork_cmd(command: str, home_dir: Path | None = None) -> str:
    """Unified command dispatcher mirroring `/redde-push <subcmd>` (`gate|why|places|parcels|receipts|watch-health|rules|household|people|fork`)."""
    c_home = Path(home_dir) if home_dir else bridge_ref.custom_home()
    words = [w for w in str(command or "").strip().split() if w]
    if not words:
        return status.slash(c_home, [])
    sub, rest = words[0].lower(), words[1:]
    if sub == "gate":
        return gate.slash(c_home, rest)
    if sub == "why":
        return trace.slash(c_home, rest) if hasattr(trace, "slash") else json.dumps(trace.read(c_home, time.time() - 86400)[-10:], ensure_ascii=False)
    if sub == "places":
        return places.slash(c_home, rest)
    if sub == "parcels":
        return parcels.slash(c_home, rest)
    if sub == "receipts":
        return receipts.slash(c_home, rest)
    if sub in ("watch-health", "watchhealth"):
        return watchhealth.slash(c_home, rest)
    if sub == "rules":
        return rules.slash(c_home, rest)
    if sub == "household":
        return household.slash(c_home, rest)
    if sub == "people":
        return people.slash(c_home, rest)
    if sub in ("fork", "status"):
        return status.slash(c_home, rest)
    return f"Unknown command {sub!r}. Try: gate, why, places, parcels, receipts, watch-health, rules, household, people, fork."


def snooze_rule(c_home: Path, subject: str, hours: float = 2.0, now: float | None = None) -> dict:
    """Snooze an active deterministic rule alert for `hours` and remove its Tidings card."""
    now = time.time() if now is None else float(now)
    path = Path(c_home) / "redde-push" / rules.STATE
    try:
        state = json.loads(path.read_text()) if path.exists() else {}
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    open_cards = state.get("open") if isinstance(state.get("open"), dict) else {}
    said = state.get("said") if isinstance(state.get("said"), dict) else {}
    entry = open_cards.pop(subject, None)
    said[subject] = now + max(0.25, float(hours)) * 3600.0
    state["open"] = open_cards
    state["said"] = said
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(path)
    if isinstance(entry, dict) and entry.get("note"):
        bridge_ref.remove_tiding(str(entry["note"]))
    return {"snoozed": subject, "hours": hours}


def skip_household_offer(c_home: Path, question: str, now: float | None = None) -> dict:
    """Mark a pending household routine offer as skipped so it stops showing in Home Hub."""
    now = time.time() if now is None else float(now)
    changed = False
    with household.changing(c_home) as state:
        for offer in state.get("offers") or []:
            if isinstance(offer, dict) and str(offer.get("question") or "") == question and offer.get("status") in (None, "open", "sent", "offered"):
                offer["status"] = "skipped"
                offer["answered_at"] = now
                changed = True
                if offer.get("note"):
                    bridge_ref.remove_tiding(str(offer["note"]))
    return {"skipped": question, "changed": changed}


def register_plugin_tools(ctx, toolset: str = "hermes_cards") -> None:
    """Register custom tools (`redde_why`/`redde_wish`/`redde_errand`/`redde_person` + parcel collect, status & fork cmd)."""
    home_of = lambda _args=None: bridge_ref.custom_home()
    try:
        gate.register(ctx, home_of)
    except Exception:
        log.debug("hermit-custom: gate.register failed", exc_info=True)
    try:
        places.register(ctx, home_of)
    except Exception:
        log.debug("hermit-custom: places.register failed", exc_info=True)
    try:
        people.register(ctx, home_of)
    except Exception:
        log.debug("hermit-custom: people.register failed", exc_info=True)

    collect_schema = {
        "name": "hermit_parcel_collect",
        "description": "Mark a parcel pickup as collected so reminder emails never revive it.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Courier, locker, or code to mark collected (e.g. 'AlzaBox' or '123456')."},
            },
            "required": ["query"],
        },
    }

    def handle_collect(args, **_kwargs):
        q = str((args or {}).get("query") or "").strip().lower()
        c_home = bridge_ref.custom_home()
        if not q:
            return json.dumps({"error": "Give courier, locker, or code in `query`."})
        return json.dumps(collect_parcel_by_query(c_home, q))

    status_schema = {
        "name": "hermit_home_status",
        "description": "Show live Home Hub status: open parcel pickups, place-pinned errands, location, home/car facts, gate budget, and health.",
        "parameters": {"type": "object", "properties": {}},
    }

    def handle_status(_args, **_kwargs):
        return json.dumps(status.report(bridge_ref.custom_home()), ensure_ascii=False)

    cmd_schema = {
        "name": "hermit_fork_cmd",
        "description": "Inspect or control Home Hub subsystems: gate (on|off), why, places, parcels, receipts, watch-health, rules, household, people, fork.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Subcommand and arguments, e.g. 'gate off', 'parcels status', 'watch-health'."},
            },
            "required": ["command"],
        },
    }

    def handle_cmd(args, **_kwargs):
        return fork_cmd(str((args or {}).get("command") or ""))

    try:
        ctx.register_tool(name="hermit_parcel_collect", toolset=toolset, schema=collect_schema,
                          handler=handle_collect, description=collect_schema["description"], emoji="📦")
        ctx.register_tool(name="hermit_home_status", toolset=toolset, schema=status_schema,
                          handler=handle_status, description=status_schema["description"], emoji="🏠")
        ctx.register_tool(name="hermit_fork_cmd", toolset=toolset, schema=cmd_schema,
                          handler=handle_cmd, description=cmd_schema["description"], emoji="🛠️")
    except Exception:
        pass

    # Output token caps on watch/cron runs + post_tool_call save receipts
    try:
        ctx.register_hook("llm_request", watchhealth.cap_tokens)
    except Exception:
        pass
    try:
        ctx.register_hook("post_tool_call", on_tool_done)
    except Exception:
        pass


def collect_parcel_by_query(c_home: Path, query: str, now: float | None = None) -> dict:
    """Mark matching open parcel collected both in `parcels.json` and `lists.json`."""
    now = time.time() if now is None else float(now)
    q = str(query or "").strip().lower()
    with parcels._locked(c_home):
        state = parcels.load(c_home)
        found_key, found_rec = None, None
        for key, rec in (state.get("parcels") or {}).items():
            if not isinstance(rec, dict):
                continue
            st = rec.get("status") or rec.get("state")
            if st not in parcels.OPEN:
                continue
            hay = " ".join(
                str(rec.get(f) or "")
                for f in ("key", "id", "parcel_id", "courier", "display", "locker", "address", "code", "code_display", "payment_code", "pay_code")
            ).lower()
            if key.lower() == q or q in hay:
                found_key, found_rec = key, rec
                break
        if found_rec is None:
            return {"error": f"No open parcel matched {query!r}."}
        found_rec["status"] = "collected"
        if "state" in found_rec:
            found_rec["state"] = "collected"
        found_rec["collected_at"] = now
        found_rec["updated_at"] = now
        list_id, item_id = found_rec.get("list_id"), found_rec.get("item_id")
        parcels._save(c_home, state)

    if list_id and item_id:
        lists.change(c_home, {"action": "check", "list": list_id, "item": item_id}, by="user", now=now)
    return {"collected": found_key, "courier": found_rec.get("display") or found_rec.get("courier"), "locker": found_rec.get("locker")}
