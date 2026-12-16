#!/usr/bin/env python3
"""Home Hub Mini App server for Hermit.

Stdlib-only local server (`127.0.0.1:$PORT`) answering under `/api/`:
- GET  /api/state                -> live parcels (with distance!), errands, location, gate/held-back, home/car/rules/household/people/health
- POST /api/parcels/collect      -> mark a parcel collected in parcels.json + lists.json
- POST /api/errands/add          -> pin a new place-based errand
- POST /api/errands/done         -> check off an errand
- POST /api/gate/config          -> update proactivity dial (`off`/`less`/`normal`/`more`) or gate enabled toggle
- POST /api/held/dismiss         -> dismiss a held-back idea
- POST /api/refresh              -> trigger an immediate sensing/parcel/places tick

Also runs a 60s background refresher posting live status pills to `HERMIT_STATUS_URL`.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Resolve the hermit-bridge repo root so `bridge.custom` imports cleanly regardless of install folder.
_POINTER = pathlib.Path(__file__).resolve().parent / "bridge_repo.txt"
_FROM_POINTER = _POINTER.read_text().strip() if _POINTER.is_file() else ""
_CANDIDATES = [
    os.environ.get("HERMIT_BRIDGE_REPO", ""),
    _FROM_POINTER,
    str(pathlib.Path.home() / ".hermes" / "plugins" / "hermit"),
    str(pathlib.Path.home() / ".hermes" / "plugins" / "hermit-bridge"),
    str(pathlib.Path(__file__).resolve().parents[3]),
]
for _cand in _CANDIDATES:
    if _cand and (pathlib.Path(_cand) / "bridge" / "custom").is_dir() and _cand not in sys.path:
        sys.path.insert(0, _cand)

from bridge import custom  # noqa: E402
from bridge.custom import (  # noqa: E402
    bridge_ref,
    gate,
    home as home_mod,
    household,
    lists,
    parcels,
    people,
    places,
    proactive,
    receipts,
    rules,
    status as status_mod,
    trace,
    watchhealth,
)


def _c_home() -> pathlib.Path:
    return bridge_ref.custom_home()


def _parcel_cards(c_home: pathlib.Path, me: dict, now: float) -> list[dict]:
    state = parcels.load(c_home)
    out: list[dict] = []
    my_lat, my_lon = me.get("lat"), me.get("lon")
    for key, rec in (state.get("parcels") or {}).items():
        if not isinstance(rec, dict):
            continue
        st = rec.get("status") or rec.get("state")
        if st not in parcels.OPEN:
            continue
        place = rec.get("place") if isinstance(rec.get("place"), dict) else {}
        p_lat = rec.get("lat") if rec.get("lat") is not None else place.get("lat")
        p_lon = rec.get("lon") if rec.get("lon") is not None else place.get("lon")
        dist_m = None
        if my_lat is not None and my_lon is not None and p_lat is not None and p_lon is not None:
            try:
                dist_m = int(round(places.distance_m(float(my_lat), float(my_lon), float(p_lat), float(p_lon))))
            except Exception:
                dist_m = None
        deadline_ts = rec.get("deadline_ts") or rec.get("deadline")
        hours_left = None
        if isinstance(deadline_ts, (int, float)) and deadline_ts > 0:
            hours_left = round((float(deadline_ts) - now) / 3600.0, 1)
        out.append({
            "id": key,
            "courier": str(rec.get("display") or rec.get("courier") or "Parcel"),
            "state": str(st or "ready"),
            "code": str(rec.get("code_display") or rec.get("code") or ""),
            "pay_code": str(rec.get("payment_code") or rec.get("pay_code") or ""),
            "locker": str(rec.get("locker") or ""),
            "address": str(rec.get("address") or ""),
            "deadline_text": str(rec.get("deadline_label") or rec.get("deadline_text") or ""),
            "hours_left": hours_left,
            "distance_m": dist_m,
            "near": dist_m is not None and dist_m <= 250,
            "updated_at": float(rec.get("updated_at") or 0),
        })
    # Nearest parcels first when location is fresh, then soonest deadline.
    out.sort(key=lambda r: (
        0 if r["near"] else 1,
        r["distance_m"] if r["distance_m"] is not None else 9_999_999,
        r["hours_left"] if r["hours_left"] is not None else 9_999.0,
    ))
    return out


def _errand_rows(c_home: pathlib.Path, me: dict) -> list[dict]:
    my_lat, my_lon = me.get("lat"), me.get("lon")
    rows: list[dict] = []
    for err in places.errands(c_home):
        place = err.get("place") or {}
        p_lat, p_lon = place.get("lat"), place.get("lon")
        dist_m = None
        if my_lat is not None and my_lon is not None and p_lat is not None and p_lon is not None:
            try:
                dist_m = int(round(places.distance_m(float(my_lat), float(my_lon), float(p_lat), float(p_lon))))
            except Exception:
                dist_m = None
        open_items = [i for i in err.get("items") or [] if isinstance(i, dict) and not i.get("done")]
        if not open_items:
            continue
        rows.append({
            "list_id": err.get("list_id") or "",
            "list_title": err.get("list_title") or "Errands",
            "place": places.short_place(place) if place else "",
            "distance_m": dist_m,
            "near": dist_m is not None and dist_m <= 250,
            "items": [{"id": i.get("id") or "", "text": str(i.get("text") or "")} for i in open_items[:20]],
        })
    rows.sort(key=lambda r: (0 if r["near"] else 1, r["distance_m"] if r["distance_m"] is not None else 9_999_999))
    return rows


def build_state(c_home: pathlib.Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    root = _c_home() if c_home is None else pathlib.Path(c_home)
    me = places.where(root, now)
    parcel_list = _parcel_cards(root, me, now)
    errand_list = _errand_rows(root, me)

    # Gate, trace, held-back, receipts
    dial = proactive.level(root)
    gate_on = gate.enabled(root)
    budget = gate.budget(root, dial)
    used = gate.used(root, now)
    held = bridge_ref.load_held_back(root)[:30]
    recent_trace = trace.read(root, now - 48 * 3600)[-20:]
    recent_receipts = receipts.recent(root, most=12)

    # Home, car, rules, household, people, watchhealth
    facts = home_mod.load(root).get("facts") or {}
    car_facts = {k: v for k, v in facts.items() if str(k).startswith("tesla:")}
    home_facts = {k: v for k, v in facts.items() if not str(k).startswith("tesla:")}
    rules_path = root / "redde-push" / rules.STATE
    try:
        rules_state = json.loads(rules_path.read_text()) if rules_path.exists() else {}
    except Exception:
        rules_state = {}
    active_alerts = []
    for subj, rval in (rules_state.get("open") or {}).items():
        if isinstance(rval, dict):
            active_alerts.append({
                "id": subj,
                "rule": str(rval.get("rule") or ""),
                "title": str(subj),
                "note": str(rval.get("note") or ""),
            })

    hh_state = household.load(root) if hasattr(household, "load") else {}
    pending_offers = [
        {
            "question": str(o.get("question") or ""),
            "request": str(o.get("request") or o.get("question") or ""),
            "status": str(o.get("status") or "open"),
            "created": o.get("created"),
        }
        for o in (hh_state.get("offers") or [])[-10:]
        if isinstance(o, dict) and o.get("status") in (None, "open", "sent", "offered") and o.get("question")
    ]
    learned_routines = []
    for ent, entry in (hh_state.get("routines") or {}).items():
        for r in (entry.get("found") or []) if isinstance(entry, dict) else []:
            if isinstance(r, dict):
                learned_routines.append({
                    "entity": str(ent),
                    "daypart": str(r.get("daypart") or ""),
                    "day_class": str(r.get("day_class") or ""),
                    "days": int(r.get("days") or 0),
                })

    # Parcel drift & self-repair status
    from bridge.custom import parcelrepair  # noqa: E402
    p_raw = parcels.load(root)
    parcel_drifts = [
        {
            "fp": fp,
            "courier": str(d.get("courier") or "Courier"),
            "missing": d.get("missing") or [],
            "count": int(d.get("count") or 1),
            "repaired": bool(d.get("repaired")),
        }
        for fp, d in (p_raw.get("drift") or {}).items()
        if isinstance(d, dict) and not d.get("repaired")
    ][:10]
    repair_proposals = parcelrepair.proposals(root)[-5:]

    ppl_lines = people.context(root, now)[:10] if hasattr(people, "context") else []
    wh_state = watchhealth.load(root) if hasattr(watchhealth, "load") else {}
    fork_report = status_mod.report(root, now)

    return {
        "updated": now,
        "location": {
            "place": me.get("place") or me.get("zone") or "",
            "provider": me.get("provider") or "",
            "fresh": bool(me.get("fresh")),
            "age_s": me.get("age_s"),
            "towns": [t.get("town") for t in places.towns(root, now, most=3) if isinstance(t, dict) and t.get("town")],
        },
        "parcels": parcel_list,
        "parcel_drift": parcel_drifts,
        "repair_proposals": len(repair_proposals),
        "errands": errand_list,
        "gate": {
            "enabled": gate_on,
            "dial": dial,
            "used": used,
            "budget": budget,
            "held_back": held,
            "trace": list(reversed(recent_trace)),
            "receipts": recent_receipts,
        },
        "home": {
            "car": car_facts,
            "facts_count": len(home_facts),
            "sample_facts": dict(list(home_facts.items())[:16]),
            "alerts": active_alerts,
            "routines_count": len(learned_routines),
            "routines": learned_routines[:12],
            "household_offers": pending_offers,
            "people": ppl_lines,
            "watch_failures": [
                {"id": k, "streak": v.get("streak", 0), "title": v.get("title", k)}
                for k, v in (wh_state.get("jobs") or {}).items()
                if isinstance(v, dict) and int(v.get("streak") or 0) > 0
            ],
            "summary": fork_report,
        },
    }


def _status_bar_payload(state: dict) -> dict[str, str]:
    """Build compact status bar values (`<= 30` chars each) for Hermit's pinned chat bar."""
    values: dict[str, str] = {}
    open_parcels = state.get("parcels") or []
    near_parcels = [p for p in open_parcels if p.get("near")]
    if near_parcels:
        first = near_parcels[0]
        code = first.get("code") or first.get("pay_code") or ""
        values["parcels"] = f"📦 {first['courier']} {code}".strip()[:28]
    elif open_parcels:
        values["parcels"] = f"📦 {len(open_parcels)}"
    else:
        values["parcels"] = ""

    car = (state.get("home") or {}).get("car") or {}
    soc = next((v.get("value") for k, v in car.items() if k.endswith(".battery_level") and isinstance(v, dict)), None)
    if soc is not None:
        values["car"] = f"🚗 {int(round(float(soc)))}%"

    alerts = (state.get("home") or {}).get("alerts") or []
    if alerts:
        values["home"] = f"⚠️ {alerts[0]['title'][:24]}"
    else:
        held = len((state.get("gate") or {}).get("held_back") or [])
        values["home"] = f"💡 {held} held" if held else "🏠 OK"
    return values


def push_status_bar(state: dict) -> None:
    url = os.environ.get("HERMIT_STATUS_URL", "").strip()
    token = os.environ.get("HERMIT_STATUS_TOKEN", "").strip()
    if not url or not token:
        return
    req = urllib.request.Request(
        url,
        data=json.dumps({"set": _status_bar_payload(state)}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=5).close()
    except OSError:
        pass


def _status_loop() -> None:
    while True:
        try:
            push_status_bar(build_state())
        except Exception:
            pass
        time.sleep(60)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 262_144:
            return {}
        try:
            raw = json.loads(self.rfile.read(length).decode("utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            self._send(200, build_state())
            return
        self._send(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        c_home = _c_home()

        if path == "/api/parcels/collect":
            query = str(body.get("id") or body.get("query") or "").strip()
            if not query:
                self._send(400, {"error": "Missing parcel id"})
                return
            res = custom.collect_parcel_by_query(c_home, query)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200 if "error" not in res else 404, {"result": res, "state": state})
            return

        if path == "/api/errands/add":
            item_text = str(body.get("text") or "").strip()
            where = str(body.get("place") or "").strip()
            if not item_text or not where:
                self._send(400, {"error": "Give both text and place"})
                return
            said = lists.change(c_home, {"action": "make", "title": "Errands", "kind": "shopping", "items": [item_text]}, by="user")
            list_id = said.get("id") or said.get("made") or said.get("already_there")
            if list_id:
                places.attach(c_home, {"action": "add", "list": list_id, "items": [item_text], "where": where}, said)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "state": state})
            return

        if path == "/api/errands/done":
            list_id = str(body.get("list_id") or "").strip()
            item_id = str(body.get("item_id") or "").strip()
            if not list_id or not item_id:
                self._send(400, {"error": "Missing list_id or item_id"})
                return
            lists.change(c_home, {"action": "check", "list": list_id, "item": item_id}, by="user")
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "state": state})
            return

        if path == "/api/rules/snooze":
            subject = str(body.get("id") or body.get("subject") or "").strip()
            hours = float(body.get("hours") or 2.0)
            if not subject:
                self._send(400, {"error": "Missing rule subject"})
                return
            res = custom.snooze_rule(c_home, subject, hours=hours)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "result": res, "state": state})
            return

        if path == "/api/household/skip":
            question = str(body.get("question") or "").strip()
            if not question:
                self._send(400, {"error": "Missing offer question"})
                return
            res = custom.skip_household_offer(c_home, question)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "result": res, "state": state})
            return

        if path == "/api/gate/config":
            if isinstance(body.get("enabled"), bool):
                gate.set_enabled(c_home, body["enabled"])
            if isinstance(body.get("dial"), str) and body["dial"] in proactive.LEVELS:
                proactive.set_level(c_home, body["dial"])
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "state": state})
            return

        if path == "/api/held/dismiss":
            item_id = str(body.get("id") or "").strip()
            if not item_id:
                self._send(400, {"error": "Missing id"})
                return
            bridge_ref.dismiss_held_back(c_home, item_id)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "state": state})
            return

        if path == "/api/refresh":
            custom.tick(c_home, sync_gmail=True)
            state = build_state(c_home)
            push_status_bar(state)
            self._send(200, {"ok": True, "state": state})
            return

        self._send(404, {"error": "Not found"})

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    threading.Thread(target=_status_loop, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
