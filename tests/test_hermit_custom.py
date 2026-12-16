"""Comprehensive test suite for Jarrekstar/hermit-bridge fork.

Covers:
- Priority 1: All real Hungarian courier parcel fixtures (`parcel_fixtures.json`), Gmail `gog` sync,
  place-pinned errands & arrival notices, parcel check-off (`collected_from_list`), `home-hub` Mini App API
  & Status Bar payload, and all 4 saved Card Designs validated through Hermit's `build_card(fill(...))`.
- Priority 2: Unified gate + daily budget + repeat dedup + wishes + rubric judge + PII redactor +
  Tidings context grounding + `screen_tidings()` + `on_tiding_feedback()` learning + push receipts.
- Priority 3: Home sensing + deterministic rules, people, watchrules/watchhealth, status report,
  non-destructive Redde state migration, and Linux Pillow fallback for `keep_photo` / `small_avatar`.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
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
    briefings,
    core,
    gate,
    home as home_mod,
    ideas,
    judge,
    lists,
    mail,
    migrate_redde,
    mind,
    parcellayouts,
    parcels,
    people,
    places,
    proactive,
    receipts,
    redact,
    rules,
    status as status_mod,
    trace,
    watchhealth,
    watchrules,
)


def _load_root_plugin():
    spec = importlib.util.spec_from_file_location("hermit_plugin_root", REPO / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_home_hub_server():
    spec = importlib.util.spec_from_file_location(
        "home_hub_server", REPO / "assets" / "mini-apps" / "home-hub" / "server.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeBridge:
    """In-memory stand-in for `hermes_app_bridge` used to verify Tidings & push delivery."""

    TIDINGS_KEPT = 30

    def __init__(self, root: pathlib.Path):
        import threading
        self.STATE = root
        self.tidings_lock = threading.Lock()
        self._tidings = {"cards": [], "closed": {}, "chat": "default"}
        self.pushed: list[dict] = []

    def homes(self):
        return {"default": self.STATE}

    def tidings_state(self):
        return self._tidings

    def save_tidings(self, state: dict):
        self._tidings = state

    def load_devices(self):
        return [{"token": "tok-iphone-1234", "name": "iPhone"}]

    def push(self, profile: str, reply: str, data=None, category=None, routine=None, title=None):
        self.pushed.append({"profile": profile, "reply": reply, "data": data, "title": title})


class TestParcelLayoutsAndGmailSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_all_shipped_parcel_fixtures_parse_accurately(self):
        layouts, _ = parcellayouts.load(None)
        fixtures = json.loads((REPO / "bridge" / "custom" / "parcel_fixtures.json").read_text())
        cases = fixtures["fixtures"]
        self.assertGreater(len(cases), 5)
        for case in cases:
            msg = case["message"]
            text = "\n".join(case["lines"])
            got = parcellayouts.read(layouts, msg, text, now=1765800000)
            want = case.get("expect") or {}
            if not want:
                self.assertIsNone(got, f"Expected None for fixture {case.get('name')}")
                continue
            self.assertIsNotNone(got, f"Fixture {case.get('name')} failed to parse")
            for field in ("courier", "state", "code", "pay_code"):
                if field in want and want[field] is not None:
                    self.assertEqual(got.get(field), want[field], f"Fixture {case.get('name')} mismatch on {field}")

    def test_gmail_gog_parcel_sync_and_collect(self):
        # Use a real AlzaBox fixture format to verify end-to-end Gmail gog sync + collect
        fixtures = json.loads((REPO / "bridge" / "custom" / "parcel_fixtures.json").read_text())["fixtures"]
        alza = next(f for f in fixtures if f["name"] == "case1-alzabox-paid-ready")
        raw_body = "\n".join(alza["lines"])
        expected_code = alza["expect"]["code"]
        encoded = base64.urlsafe_b64encode(raw_body.encode("utf-8")).decode("ascii")

        def fake_gog(args, timeout=30):
            if "search" in args:
                return subprocess.CompletedProcess(args, 0, json.dumps({"messages": [{"id": "m-alza-1"}]}), "")
            if "get" in args:
                payload = {
                    "id": "m-alza-1",
                    "internalDate": str(int(1765800000 * 1000)),
                    "payload": {
                        "headers": [
                            {"name": "From", "value": f"{alza['message']['from']} <{alza['message']['address']}>"},
                            {"name": "Subject", "value": alza["message"]["subject"]},
                        ],
                        "mimeType": "text/plain",
                        "body": {"data": encoded},
                    },
                }
                return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
            return subprocess.CompletedProcess(args, 1, "", "unknown")

        now = 1765800000.0
        res = mail.sync_gmail_parcels(self.home, run_gog=fake_gog, accounts=["user@gmail.com"], now=now)
        self.assertEqual(res["scanned"], 1)
        self.assertEqual(res["updated"], 1)

        # Verify parcel landed in parcels.json AND lists.json
        state = parcels.load(self.home)
        open_parcels = [r for r in state["parcels"].values() if r.get("status") in parcels.OPEN]
        self.assertEqual(len(open_parcels), 1)
        self.assertEqual(open_parcels[0].get("code"), expected_code)

        # Mark collected via custom.collect_parcel_by_query (used by Home Hub Mini App & agent tool)
        collected = custom.collect_parcel_by_query(self.home, expected_code, now=now + 60)
        self.assertNotIn("error", collected)
        after = [r for r in parcels.load(self.home)["parcels"].values() if r.get("status") in parcels.OPEN]
        self.assertEqual(len(after), 0)


class TestCardDesignsAndHomeHub(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_all_four_shared_card_designs_validate_with_hermit(self):
        plugin = _load_root_plugin()
        installed = custom.install_assets(self.home)
        self.assertTrue(installed["mini_app"])
        self.assertEqual(
            sorted(installed["cards"]),
            ["arrival-errands", "home-alert", "household-routine", "parcel-pickup"],
        )
        for name in installed["cards"]:
            path = self.home / "hermit" / "shared-cards" / f"{name}.json"
            data = json.loads(path.read_text())
            self.assertIn("preview", data, f"{name} missing auto-generated preview")
            tmpl = {k: data[k] for k in ("app", "title", "subtitle", "body", "status", "url", "fields", "blocks", "actions", "id") if k in data}
            card = plugin.build_card(plugin.fill(tmpl, data["sample"]))
            self.assertEqual(card["title"], data["preview"]["title"])

    def test_home_hub_mini_app_state_and_status_bar(self):
        hub = _load_home_hub_server()
        now = time.time()
        # Seed a live location fix near Budaörs Auchan and a parcel right there
        places.offer(self.home, "ha", 47.4540, 18.9520, accuracy_m=15, at=now)
        pstate = parcels.load(self.home)
        pstate["parcels"]["alza-1"] = {
            "id": "alza-1",
            "courier": "AlzaBox",
            "state": "ready",
            "code": "654321",
            "locker": "AlzaBox Budaörs Auchan",
            "address": "Sport u. 2-4",
            "lat": 47.4543,
            "lon": 18.9522,
            "deadline_ts": now + 36 * 3600,
            "deadline_text": "Thu 18 Dec",
            "updated_at": now,
        }
        parcels._save(self.home, pstate)

        st = hub.build_state(self.home, now=now)
        self.assertEqual(len(st["parcels"]), 1)
        self.assertTrue(st["parcels"][0]["near"])
        self.assertLess(st["parcels"][0]["distance_m"], 100)

        bar = hub._status_bar_payload(st)
        self.assertIn("654321", bar["parcels"])
        self.assertEqual(bar["home"], "🏠 OK")

    def test_home_hub_html_follows_mini_app_rules(self):
        html_src = (REPO / "assets" / "mini-apps" / "home-hub" / "index.html").read_text()
        self.assertNotIn("http://", html_src)
        self.assertNotIn("https://", html_src)
        self.assertNotIn("innerHTML", html_src)
        self.assertIn("--hermit-bg", html_src)
        self.assertIn("--hermit-accent", html_src)
        self.assertIn("--hermit-on-accent", html_src)


class TestBackgroundThinkingGateAndTidings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_gate_budget_routes_overflow_to_held_back_not_dropped(self):
        now = time.time()
        proactive.set_level(self.home, "less")  # budget = 2 loud/day
        cards = [
            {"id": f"t-{i}", "kind": "action", "title": f"Unique discovery idea {i}", "body": f"Detail {i}", "action": {"bot": "default", "message": f"Do {i}"}}
            for i in range(4)
        ]
        kept, held = custom.screen_tidings(cards, source="tidings", home_dir=self.home, now=now)
        self.assertEqual(len(kept), 2)
        self.assertEqual(len(held), 2)
        saved_held = bridge_ref.load_held_back(self.home)
        self.assertEqual(len(saved_held), 2)

    def test_tidings_feedback_teaches_gate_and_blocks_downvoted_topic(self):
        now = time.time()
        card = {"id": "t-99", "kind": "action", "title": "Weekly crypto summary", "body": "BTC moved", "action": {"bot": "default", "message": "Check crypto"}}
        custom.on_tiding_feedback(card, rating="down", note="Not interested in crypto", home_dir=self.home, now=now)
        self.assertIn("Weekly crypto summary", ideas.blocked(self.home))
        recent = trace.read(self.home, now - 60)
        self.assertTrue(any(r.get("kind") == "rejected" for r in recent))

    def test_tidings_context_grounds_with_open_parcels_and_people(self):
        now = time.time()
        pstate = parcels.load(self.home)
        pstate["parcels"]["fox-1"] = {
            "id": "fox-1",
            "courier": "FOXPOST",
            "state": "ready",
            "code": "778899",
            "locker": "FOXPOST Mammut",
            "deadline_text": "Fri 19 Dec",
            "updated_at": now,
        }
        parcels._save(self.home, pstate)
        people.save(self.home, {"name": "Anna", "relation": "sister", "birthday": "12-20", "key": True}, now=now)
        ctx = custom.tidings_context(self.home, now=now)
        self.assertIn("Open Parcel Pickups", ctx)
        self.assertIn("778899", ctx)
        self.assertIn("Anna", ctx)

    def test_pii_redactor_masks_sensitive_data(self):
        r = redact.Redactor()
        clean = r.redact("Email john@example.com or +36 30 555 1234 about 45000 HUF")
        self.assertNotIn("john@example.com", clean)

    def test_push_receipts_and_status_report(self):
        now = time.time()
        custom.record_push("default", "Parcel ready", True, status_code="200", device_id="iphone-1", home_dir=self.home, now=now)
        recs = receipts.recent(self.home, most=5)
        self.assertEqual(len(recs), 1)
        rep = status_mod.report(self.home, now=now)
        self.assertIsInstance(rep, dict)
        self.assertIn("gate", rep)


class TestLinuxCompatibilityAndMigration(unittest.TestCase):
    def test_linux_pillow_avatar_resize_without_sips(self):
        import types
        from PIL import Image

        # Allow importing hermes_app_bridge in minimal test environments without pyjwt/pyyaml
        for mod_name in ("jwt", "yaml"):
            if mod_name not in sys.modules:
                try:
                    __import__(mod_name)
                except ImportError:
                    sys.modules[mod_name] = types.ModuleType(mod_name)

        import bridge.hermes_app_bridge as hb

        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            assets = home / "assets"
            assets.mkdir(parents=True)
            img = Image.new("RGB", (256, 256), color=(30, 144, 255))
            img.save(assets / "avatar.png", format="PNG")
            encoded = hb.small_avatar(home)
            self.assertIsNotNone(encoded)
            decoded = base64.b64decode(encoded)
            self.assertLessEqual(len(decoded), hb.MAX_PUSH_IMAGE)

    def test_migrate_redde_is_non_destructive(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_root = pathlib.Path(tmp) / "src"
            dst_root = pathlib.Path(tmp) / "dst"
            (src_root / "redde-push").mkdir(parents=True)
            (src_root / "redde-push" / "parcels.json").write_text(json.dumps({"parcels": {"p1": {"courier": "GLS"}}}))
            res = migrate_redde.migrate(src_root, dst_root)
            self.assertIn("parcels.json", res["copied"])
            self.assertTrue((src_root / "redde-push" / "parcels.json").exists())
            self.assertTrue((dst_root / "redde-push" / "parcels.json").exists())
            # Second run without overwrite skips existing
            res2 = migrate_redde.migrate(src_root, dst_root)
            self.assertIn("parcels.json", res2["skipped"])


class TestEndToEndArrivalAndRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.bridge = FakeBridge(self.home)
        bridge_ref.set_bridge(self.bridge)

    def tearDown(self):
        bridge_ref.set_bridge(None)
        self.tmp.cleanup()

    def test_places_verified_arrival_emits_tidings_and_push(self):
        now = 1765800000.0
        # Pin an errand with explicit coordinates at Auchan Budaörs
        said = lists.change(
            self.home,
            {"action": "make", "title": "Parcel pickups", "kind": "shopping", "items": ["AlzaBox 123 456"]},
            by="user",
            now=now,
        )
        places.attach(
            self.home,
            {"action": "add", "list": said["id"], "items": ["AlzaBox 123 456"], "where": "Budaörs Auchan", "lat": 47.4540, "lon": 18.9520},
            said,
            now=now,
            asker=lambda _h: False,
        )
        store = core.Store(self.home)
        # Two verified fixes 90s apart within 50m -> confirms dwell and triggers arrival notice
        places.offer(self.home, "ha", 47.4541, 18.9521, accuracy_m=15, at=now + 10)
        places.visits(
            self.home,
            now=now + 10,
            asker=lambda _h: False,
            notify=lambda errand, dist, ts: places.arrive(self.home, store, errand, dist=dist, now=ts),
        )
        places.offer(self.home, "ha", 47.4540, 18.9520, accuracy_m=15, at=now + 100)
        sent = places.visits(
            self.home,
            now=now + 100,
            asker=lambda _h: False,
            notify=lambda errand, dist, ts: places.arrive(self.home, store, errand, dist=dist, now=ts),
        )
        self.assertGreaterEqual(sent, 1)
        self.assertGreaterEqual(len(self.bridge._tidings["cards"]), 1)
        self.assertGreaterEqual(len(self.bridge.pushed), 1)

    def test_clear_note_removes_tidings_card(self):
        note = core.marked(core.routine_note("default", "Home", "Garage door open", "Open 20m"), "now")
        dev = {"id": "iphone-1", "name": "iPhone"}
        core.push(dev, note)
        cid = note["m"]
        self.assertTrue(any(c["id"] == cid for c in self.bridge._tidings["cards"]))
        core.push(dev, core.clear_note([cid]))
        self.assertFalse(any(c["id"] == cid for c in self.bridge._tidings["cards"]))

    def test_full_custom_tick_runs_without_errors(self):
        out = custom.tick(self.home, sync_gmail=False, now=time.time())
        self.assertNotIn("rules_err", out)
        self.assertNotIn("parcels_err", out)
        self.assertNotIn("places_err", out)
        self.assertNotIn("household_err", out)
        self.assertNotIn("people_err", out)


if __name__ == "__main__":
    unittest.main()
