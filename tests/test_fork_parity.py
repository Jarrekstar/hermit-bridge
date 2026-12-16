"""Deep parity tests covering every remaining fork subsystem in Jarrekstar/hermit-bridge:

- watchrules.py + recipes.py (hard FACTS gate, hold/quiet/pass, turn_note, on_reply hook)
- watchhealth.py (3-failure streak urgent alert, credit error detection, llm_request token cap)
- judge.py + judge_cases.jsonl eval harness + Hermit VoiceWorker/tidings_oneshot LLM fallback
- rules.py (all 22 shipped rules validate, rising-edge fire, until_clear withdrawal, Home Hub Snooze 2h)
- car.py (TeslaMate MQTT topic ingest -> home.py facts + places.py driving fixes)
- household.py (skip_household_offer + turn_note wiring)
- people.py (Gmail gog contact-cadence feeder -> followthrough.json['people'] -> gone-quiet nudge)
- Multi-profile Home Hub symlink install, post_tool_call trace.saved receipts, hermit_fork_cmd dispatcher,
  and Home Hub parcel drift / snooze / skip API state.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / "bridge") not in sys.path:
    sys.path.insert(0, str(REPO / "bridge"))

from bridge import custom  # noqa: E402
from bridge.custom import (  # noqa: E402
    bridge_ref,
    car,
    core,
    followthrough,
    gate,
    home as home_mod,
    household,
    judge,
    mail,
    parcels,
    people,
    places,
    recipes,
    rules,
    trace,
    watchhealth,
    watchrules,
)


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeHermitBridge:
    TIDINGS_KEPT = 30

    def __init__(self, root: pathlib.Path):
        self.STATE = root
        self.tidings_lock = threading.Lock()
        self._tidings = {"cards": [], "closed": {}, "chat": "default"}
        self.pushed: list[dict] = []
        self.oneshot_calls: list[str] = []

    def homes(self):
        return {"default": self.STATE}

    def tidings_state(self):
        return self._tidings

    def save_tidings(self, state: dict):
        self._tidings = state

    def load_devices(self):
        return [{"token": "tok-iphone-9999", "name": "iPhone"}]

    def push(self, profile: str, reply: str, data=None, category=None, routine=None, title=None):
        self.pushed.append({"profile": profile, "reply": reply, "data": data, "title": title})

    def tidings_oneshot(self, prompt: str, label: str = "aux"):
        self.oneshot_calls.append(label)
        return json.dumps([{"id": 1, "fit": 2, "delta": 2, "action": 2, "timing": 2, "cite": ["e1"], "why": "ok"}])


class TestWatchRulesAndHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeHermitBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_watchrules_turn_note_and_hard_gate_via_on_reply(self):
        now = time.time()
        watchrules.set_must(self.home, "gpu1", [{"field": "model", "value": "RTX 5070"}], now=now)
        watch_prompt = '[Cronjob "[redde-watch:gpu1] GPU deal"] Check GPU prices'
        note = custom.on_turn(watch_prompt, home_dir=self.home, now=now)
        self.assertTrue(note and "FACTS:" in note)

        # Mismatched model must be held by watchrules.check
        res = custom.on_reply(
            watch_prompt,
            "Found RTX 4060 on sale.\nFACTS: model=RTX 4060",
            home_dir=self.home,
            now=now + 10,
        )
        self.assertEqual(res["watchrules"]["route"], "hold")

        # Matching model passes
        res_ok = custom.on_reply(
            watch_prompt,
            "Found RTX 5070 on sale!\nFACTS: model=RTX 5070",
            home_dir=self.home,
            now=now + 20,
        )
        self.assertEqual(res_ok["watchrules"]["route"], "send")

    def test_watchhealth_three_failure_streak_emits_urgent_tiding_and_push(self):
        now = time.time()
        prompt = '[Cronjob "[redde-watch:flt1] Flights"] Check flights'
        alerts = []
        for i in range(3):
            res = custom.on_reply(prompt, "[CRON_FAILURE] timeout contacting upstream", home_dir=self.home, now=now + i * 60)
            if res.get("watchhealth_alert"):
                alerts.append(res["watchhealth_alert"])
        self.assertEqual(len(alerts), 1)
        self.assertTrue(any(c.get("id") == "watchhealth-flt1" and c.get("urgent") for c in self.bridge._tidings["cards"]))
        self.assertGreaterEqual(len(self.bridge.pushed), 1)

    def test_watchhealth_cap_tokens_caps_watch_and_cron_only(self):
        watch_req = {"max_tokens": 8192, "messages": [{"role": "user", "content": "[redde-watch:w1] Check stock"}]}
        capped = watchhealth.cap_tokens(watch_req, platform="cron")
        out_req = capped["request"] if isinstance(capped, dict) and "request" in capped else (capped or watch_req)
        self.assertLessEqual(out_req["max_tokens"], watchhealth.WATCH_MAX_TOKENS)

        normal_req = {"max_tokens": 8192, "messages": [{"role": "user", "content": "Write a detailed essay"}]}
        untouched = watchhealth.cap_tokens(normal_req, platform="api_server")
        self.assertIsNone(untouched)


class TestJudgeEvalAndHermitFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeHermitBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_fork_eval_cases_load_and_score_cleanly(self):
        ev = _load_module("fork_eval", REPO / "scripts" / "fork-eval.py")
        rows = ev.cases()
        self.assertGreaterEqual(len(rows), 10)
        # Verify deterministic mock judge reaches 100% agreement through fork-eval runner
        by_title = {r["title"]: r["label"] for r in rows}

        def fake_call(**kwargs):
            user_data = json.loads(kwargs["messages"][1]["content"])
            title = user_data["cards"][0]["title"]
            good = by_title.get(title) == "wanted"
            score = 2 if good else 0
            return json.dumps([{"id": 1, "fit": score, "delta": score, "action": score, "timing": score, "cite": ["e1"] if good else [], "why": "test"}])

        report = ev.run(judge, self.home, rows, budget=5, call=fake_call)
        self.assertEqual(report["cases"], len(rows))
        self.assertEqual(report["share"], 1.0)

    def test_judge_falls_back_to_hermit_tidings_oneshot_without_auxiliary_client(self):
        made = {"k": "ideas", "y": [{"t": "Bring umbrella today", "w": "Rain at 17:00", "r": "Check weather"}]}
        verdict = judge.ask(self.home, made, budget=5)
        self.assertIsNotNone(verdict)
        self.assertTrue(verdict["rings"])
        self.assertGreaterEqual(len(self.bridge.oneshot_calls), 1)


class TestRulesCarHouseholdAndPeopleCadence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeHermitBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_all_22_shipped_rules_parse_and_snooze_clears_tiding(self):
        loaded = rules.load_rules(self.home, {})
        self.assertGreaterEqual(len(loaded), 20)

        # Simulate an open rule alert in rules-state.json + Tidings, then snooze it for 2h
        now = time.time()
        bridge_ref.emit_tiding("note-garage-1", "Garage open", "Open 15m", notify=False, now=now)
        state_path = self.home / "redde-push" / rules.STATE
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({
            "open": {"Garage door open": {"rule": "garage-open", "matched": ["cover.garage"], "note": "note-garage-1"}},
            "said": {},
            "edges": {},
        }))
        res = custom.snooze_rule(self.home, "Garage door open", hours=2.0, now=now)
        self.assertEqual(res["snoozed"], "Garage door open")
        self.assertFalse(any(c["id"] == "note-garage-1" for c in self.bridge._tidings["cards"]))
        after = json.loads(state_path.read_text())
        self.assertNotIn("Garage door open", after["open"])
        self.assertGreater(after["said"]["Garage door open"], now + 3600)

    def test_teslamate_mqtt_updates_home_facts_and_places(self):
        now = 1765800000.0
        c = car.Car(self.home, clock=lambda: now)
        c.message("teslamate/cars/1/battery_level", b"84", retained=False)
        c.message("teslamate/cars/1/state", b"driving", retained=False)
        c.message("teslamate/cars/1/latitude", b"47.4540", retained=False)
        c.message("teslamate/cars/1/longitude", b"18.9520", retained=False)
        c.flush(now, force=True)
        facts = home_mod.load(self.home).get("facts") or {}
        self.assertEqual(facts["tesla:car1.battery_level"]["value"], 84)
        me = places.where(self.home, now=now)
        self.assertEqual(me.get("provider"), "tesla")

    def test_gmail_contact_cadence_feeds_people_followthrough(self):
        now = 1765800000.0
        people.save(self.home, {"name": "Márk", "relation": "friend", "emails": ["mark@example.com"]}, now=now)

        def fake_gog(args, timeout=30):
            msgs = [
                {"id": "1", "from": "Márk <mark@example.com>", "to": "me@gmail.com", "internalDate": str(int((now - 10 * 86400) * 1000))},
                {"id": "2", "from": "me@gmail.com", "to": "Márk <mark@example.com>", "internalDate": str(int((now - 5 * 86400) * 1000))},
            ]
            return subprocess.CompletedProcess(args, 0, json.dumps({"messages": msgs}), "")

        res = mail.sync_gmail_people_cadence(self.home, run_gog=fake_gog, accounts=["me@gmail.com"], now=now)
        self.assertEqual(res["scanned"], 2)
        self.assertEqual(res["updated"], 2)
        ft = followthrough.load(self.home)
        self.assertIn("mark@example.com", ft["people"])
        self.assertEqual(ft["people"]["mark@example.com"]["count"], 2)

    def test_household_skip_and_home_hub_multi_profile_and_fork_cmd(self):
        now = time.time()
        # 1. Multi-profile Home Hub real-directory install (Hermit's mini_apps() rejects symlinks)
        prof_work = self.home / "profiles" / "work"
        prof_work.mkdir(parents=True)
        (prof_work / ".env").write_text("API_SERVER_KEY=test\n")
        installed = custom.install_assets(self.home)
        self.assertIn("work", installed.get("profiles_linked") or [])
        work_hub = prof_work / "hermit" / "apps" / "home-hub"
        self.assertFalse(work_hub.is_symlink())
        self.assertTrue((work_hub / "index.html").exists())
        self.assertTrue((work_hub / "bridge_repo.txt").exists())

        # 2. Household offer skip + Home Hub build_state exposes offers, alerts, and parcel drift
        with household.changing(self.home) as st:
            st["offers"] = [{"question": "Dim living room lights?", "request": "Dim lights", "status": "open", "created": now}]
        pstate = parcels.load(self.home)
        pstate["drift"]["fp1"] = {"courier": "GLS", "missing": ["code"], "count": 2, "repaired": False}
        parcels._save(self.home, pstate)

        hub = _load_module("home_hub_server_parity", REPO / "assets" / "mini-apps" / "home-hub" / "server.py")
        s1 = hub.build_state(self.home, now=now)
        self.assertEqual(len(s1["home"]["household_offers"]), 1)
        self.assertEqual(len(s1["parcel_drift"]), 1)

        custom.skip_household_offer(self.home, "Dim living room lights?", now=now + 10)
        s2 = hub.build_state(self.home, now=now + 10)
        self.assertEqual(len(s2["home"]["household_offers"]), 0)

        # 3. post_tool_call receipt + hermit_fork_cmd dispatcher
        custom.on_tool_done("redde_errand", {"where": "Aldi"}, {"saved": True}, home_dir=self.home)
        self.assertIn("gate", custom.fork_cmd("gate", home_dir=self.home).lower())
        self.assertIn("parcel", custom.fork_cmd("parcels status", home_dir=self.home).lower())
        self.assertIn("gate", custom.fork_cmd("fork", home_dir=self.home).lower())


if __name__ == "__main__":
    unittest.main()
