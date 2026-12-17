"""Regression tests for parcel identity and repair safety."""
import unittest
import tempfile
from pathlib import Path
from bridge.custom import parcels, parcelrepair, parcellayouts


class ClassificationTests(unittest.TestCase):
    def test_html_gmail_message_parses_as_the_real_gls_layout(self):
        import html, json
        from bridge.custom import mail
        root = Path(__file__).parent / 'fixtures'
        sample = json.loads((root / 'gls-placement.json').read_text())
        draft = json.loads((root / 'gls-response.json').read_text())['descriptor']
        layouts, _ = parcellayouts.merge(parcellayouts.shipped(), {'descriptors':[draft]})
        raw = {'id':'html-test', 'from':'GLS <notify@gls-hungary.com>',
               'subject':sample['message']['subject'], 'body':'<html><body>' + ''.join('<p>'+html.escape(line)+'</p>' for line in sample['text'].splitlines()) + '</body></html>'}
        msg, text = mail._gog_message_to_parcel_input(raw, 'person@example.test', sample['message']['date'])
        parsed = parcellayouts.read(layouts, msg, text, now=sample['message']['date'])
        self.assertEqual((parsed['status'], parsed['code']), ('ready', '654321'))

    def test_seen_message_does_not_create_new_drift_on_reparse(self):
        from unittest.mock import patch
        first = {'courier':'GLS', 'status':'unreadable', 'kind':None, 'fingerprint':'first', 'mail_id':'same-mail', 'subject':'parcel', 'date':1797437000}
        second = {**first, 'fingerprint':'different-layout'}
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            with patch.object(parcellayouts, 'read', side_effect=[first, second]):
                parcels.ingest(h, {'id':'same-mail'}, 'text', now=1797437000)
                parcels.ingest(h, {'id':'same-mail'}, 'text', now=1797437001)
            state = parcels.load(h)
            self.assertEqual(len(state['drift']), 1)
            self.assertEqual(len(state['outbox']), 1)

    def test_gmail_top_level_html_is_converted_before_parsing(self):
        from bridge.custom import mail
        raw = {'id': 'example-message', 'from': 'GLS <notify@gls-hungary.com>',
               'subject': 'Csomag', 'body': '<!doctype html><html><head><style>.x{display:none}</style></head>'
               '<body><p>Nyitókód:</p><p>654321</p><p>Átvételi határidő:</p><p>2026.12.23</p></body></html>'}
        message, text = mail._gog_message_to_parcel_input(raw, 'person@example.test', 1797437000)
        self.assertNotIn('<html', text.lower())
        self.assertNotIn('display:none', text)
        self.assertRegex(text, r'Nyitókód:\s+654321')

    def test_waiting_and_ready_with_proven_same_parcel_converge(self):
        import json
        root = Path(__file__).parent / 'fixtures'
        sample = json.loads((root / 'gls-placement.json').read_text())
        draft = json.loads((root / 'gls-response.json').read_text())['descriptor']
        layouts, _ = parcellayouts.merge(parcellayouts.shipped(), {'descriptors': [draft]})
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            state = parcels.load(h)
            state['parcels'] = {
                'waiting': {'courier': 'GLS', 'status': 'waiting', 'parcel_id': '1234567890', 'ids': ['1234567890']},
                'ready': {'courier': 'GLS', 'status': 'ready', 'code': '654321', 'place': {'n': 'test'}},
            }
            parcels._save(h, state)
            parcels.ingest(h, **sample, layouts=layouts, now=sample['message']['date'])
            parcels.ingest(h, **sample, layouts=layouts, now=sample['message']['date'] + 10)
            after = parcels.load(h)['parcels']
            self.assertEqual(after['ready']['status'], 'ready')
            self.assertEqual(after['waiting']['status'], 'superseded')
            self.assertEqual(after['waiting']['superseded_by'], 'ready')
            self.assertEqual(sum(r.get('status') in parcels.OPEN for r in after.values()), 1)

    def test_collected_parcel_does_not_revive_on_mail_replay(self):
        import json
        root = Path(__file__).parent / 'fixtures'
        sample = json.loads((root / 'gls-placement.json').read_text())
        reply = (root / 'gls-response.json').read_text()
        now = sample['message']['date']
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            parcels.ingest(h, **sample, now=now)
            parcels.tend(h, lambda *a: True, call=lambda **kw: reply, now=now)
            state = parcels.load(h)
            record = next(iter(state['parcels'].values()))
            record['status'] = 'collected'
            parcels._save(h, state)
            parcels.ingest(h, **sample, now=now + 10)
            state = parcels.load(h)
            self.assertEqual([r['status'] for r in state['parcels'].values()], ['collected'])

    def test_repair_keeps_legacy_unreadable_without_evidence(self):
        import json
        root = Path(__file__).parent / 'fixtures'
        sample = json.loads((root / 'gls-placement.json').read_text())
        reply = (root / 'gls-response.json').read_text()
        now = sample['message']['date']
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            parcels.ingest(h, **sample, now=now)
            state = parcels.load(h)
            fp = next(iter(state['drift']))
            state['parcels']['legacy'] = {'status': 'unreadable', 'fingerprint': fp, 'mail_id': 'missing'}
            parcels._save(h, state)
            result = parcels.tend(h, lambda *a: True, call=lambda **kw: reply, now=now)
            self.assertEqual(result['repairs'][0]['outcome'], 'partial')
            state = parcels.load(h)
            self.assertIn('legacy', state['parcels'])
            self.assertNotEqual(state['drift'][fp]['status'], 'repaired')

    def test_multiple_failures_replay_only_after_verified_repair(self):
        import json
        root = Path(__file__).parent / 'fixtures'
        sample = json.loads((root / 'gls-placement.json').read_text())
        reply = (root / 'gls-response.json').read_text()
        now = sample['message']['date']
        other = json.loads(json.dumps(sample).replace('1234567890', '2345678901').replace('654321', '765432').replace('sample-gls', 'second'))
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            for m in (sample, other):
                parcels.ingest(h, **m, now=now)
            send = lambda *a: True
            first = parcels.tend(h, send, call=lambda **kw: '', now=now)
            self.assertIn('empty', first['repairs'][0]['reason'])
            self.assertFalse(parcels.tend(h, send, call=lambda **kw: reply, now=now+1)['repairs'])
            result = parcels.tend(h, send, call=lambda **kw: reply, now=now+901)
            self.assertEqual(result['repairs'][0]['outcome'], 'accepted')
            self.assertCountEqual([r['code'] for r in parcels.load(h)['parcels'].values()], ['654321','765432'])
            self.assertFalse(parcels.tend(h, send, call=lambda **kw: reply, now=now+9999)['repairs'])


    def test_real_gls_drift_keeps_tracking_and_does_not_repeat(self):
        import json
        sample = json.loads((Path(__file__).parent / 'fixtures/gls-placement.json').read_text())
        now = sample['message']['date']
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            notices = []
            for _ in range(2):
                result = parcels.ingest(h, **sample, now=now)
                self.assertEqual(result['status'], 'unreadable')
                parcels.tend(h, lambda *a: notices.append(a) or True, now=now, repair=False)
            self.assertEqual(len(notices), 1)
            got = parcellayouts.read(parcellayouts.shipped(), **sample)
            self.assertEqual(got['parcel_id'], '1234567890')
            self.assertEqual(next(iter(parcels.load(h)['drift'].values()))['mails'], 1)


    def test_flattened_family_forward_and_expired_replay(self):
        msg = {"address": "family@example.org", "subject": "Fwd: Vedd át", "id": "forward", "date": 1796817600}
        text = """---------- Forwarded message ---------
From: Alza <shop@alza.hu>
Subject: Vedd át 12345678 sz. megrendelésed
To: Family <family@example.org>

 Vedd át a megrendelésed az AlzaBoxból
 12345678 sz. megrendelésed megérkezett a(z) Mintaváros -
(Teszt tér) AlzaBoxba, melynek címe: Teszt tér 1.
 Kód az átvételhez A fizetendő összeg Az átvétel határideje
 123 456 Kifizetve Csütörtök 12.10. 23:59"""
        parsed = parcellayouts.read(parcellayouts.shipped(), msg, text)
        self.assertEqual((parsed['status'], parsed['code']), ('ready', '123456'))
        with tempfile.TemporaryDirectory() as tmp:
            record = parcels.ingest(Path(tmp), msg, text, now=msg['date'])
            self.assertEqual(record['status'], 'ready')
            self.assertEqual(record['code'], '123456')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            parcels.ingest(home, msg, text, now=1797437000)
            self.assertFalse(parcels.load(home)['drift'])
            self.assertFalse(any(x['status'] in parcels.OPEN for x in parcels.load(home)['parcels'].values()))


    def test_survey_is_not_drift(self):
        layouts = parcellayouts.load()[0]
        message = {"address": "info@foxpost.hu", "subject": "A csomagküldés teljesült"}
        self.assertIsNone(parcellayouts.read(layouts, message, "A csomagküldés teljesült. Kérjük értékeld a véleményed a csomagautomatáról és átvételről."))

    def test_order_processing_is_not_drift(self):
        layouts = parcellayouts.load()[0]
        message = {"address": "info@alza.hu", "subject": "Már dolgozunk rajta. / 12345 sz. megr."}
        self.assertIsNone(parcellayouts.read(layouts, message, "A megrendelés csomagját feldolgozzuk. AlzaBox átvétel, rendelési kód."))

    def test_warehouse_notice_is_waiting(self):
        layouts = parcellayouts.load()[0]
        message = {"address": "info@foxpost.hu", "subject": "Csomagod már a raktárunkban van"}
        result = parcellayouts.read(layouts, message, "A csomagod már a raktárunkban van, hamarosan automatába kerül.")
        self.assertEqual(result and result.get("status"), "waiting")


class ParcelIdentityTests(unittest.TestCase):
    def test_conflicting_existing_key_cannot_be_overwritten(self):
        from unittest.mock import patch
        incoming = {'courier': 'GLS', 'status': 'waiting', 'kind': 'waiting', 'parcel_id': 'NEW-456', 'ids': ['NEW-456'], 'mail_id': 'new-mail'}
        key = parcels._parcel_key(incoming)
        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp)
            state = parcels.load(h)
            state['parcels'][key] = {'courier': 'GLS', 'status': 'collected', 'parcel_id': 'OLD-123', 'ids': ['OLD-123']}
            parcels._save(h, state)
            with patch.object(parcellayouts, 'read', return_value=incoming):
                parcels.ingest(h, {'id': 'new-mail'}, '', now=1797437000)
            after = parcels.load(h)['parcels']
            self.assertEqual(after[key]['status'], 'collected')
            self.assertEqual(after[key]['parcel_id'], 'OLD-123')
            self.assertTrue(any(r.get('parcel_id') == 'NEW-456' for r in after.values()))

    def test_collection_without_shared_identity_does_not_close_only_open_parcel(self):
        existing = {"one": {"courier": "FOXPOST", "status": "ready", "parcel_id": "KNOWN-123"}}
        incoming = {"courier": "FOXPOST", "status": "collected", "kind": "collected", "ids": []}
        self.assertEqual(parcels._find_match(existing, incoming), (None, None))

    def test_unidentified_distinct_mails_do_not_share_generic_record_key(self):
        first = {"courier": "FOXPOST", "mail_id": "mail-a"}
        second = {"courier": "FOXPOST", "mail_id": "mail-b"}
        self.assertNotEqual(parcels._parcel_key(first), parcels._parcel_key(second))

    def test_shared_code_with_distinct_other_ids_produces_distinct_keys(self):
        base = {"courier": "FOXPOST", "code": "123456"}
        self.assertNotEqual(parcels._parcel_key({**base, "ids": ["OLD-123"]}), parcels._parcel_key({**base, "ids": ["NEW-456"]}))

    def test_code_key_does_not_override_conflicting_tracking_identifiers(self):
        incoming = {"courier": "FOXPOST", "status": "ready", "kind": "ready", "ids": ["NEW-456"], "code": "123456"}
        existing = {parcels._parcel_key(incoming): {"courier": "FOXPOST", "status": "collected", "ids": ["OLD-123"], "code": "123456"}}
        self.assertEqual(parcels._find_match(existing, incoming), (None, None))

    def test_distinct_identifiers_do_not_merge_on_shared_code(self):
        existing = {"one": {"courier": "FOXPOST", "status": "collected", "parcel_id": "OLD-123", "code": "123456"}}
        incoming = {"courier": "FOXPOST", "status": "ready", "kind": "ready", "parcel_id": "NEW-456", "ids": ["NEW-456"], "code": "123456"}
        self.assertEqual(parcels._find_match(existing, incoming), (None, None))

class RepairBackoffTests(unittest.TestCase):
    def test_date_only_claim_compares_date_not_invented_midnight(self):
        layouts = parcellayouts.load()[0]
        fixture = next(f for f in parcellayouts.fixtures() if f.get("name") == "case1-alzabox-paid-ready")
        message, text = parcellayouts.fixture_input(fixture)
        text = text.replace("12.16. 23:59", "12.16.")
        drift = {"courier": "AlzaBox", "descriptor": "alza-box", "kind": "ready", "mail": {"message": message, "text": text}}
        draft = next(d for d in layouts["descriptors"] if d["id"] == "alza-box")
        with tempfile.TemporaryDirectory() as tmp:
            ok, reason, _ = parcelrepair.validate(Path(tmp), layouts, drift, draft, {"deadline": "2026-12-16 00:00"})
        self.assertTrue(ok, reason)

    def test_timed_deadline_mismatch_is_rejected(self):
        layouts = parcellayouts.load()[0]
        fixture = next(f for f in parcellayouts.fixtures() if f.get("name") == "case2-foxpost-abox-forwarded")
        message, text = parcellayouts.fixture_input(fixture)
        drift = {"courier": "FOXPOST", "descriptor": "foxpost-arrival", "kind": "ready", "mail": {"message": message, "text": text}}
        draft = next(d for d in layouts["descriptors"] if d["id"] == "foxpost-arrival")
        with tempfile.TemporaryDirectory() as tmp:
            ok, reason, _ = parcelrepair.validate(Path(tmp), layouts, drift, draft, {"deadline": "2026-12-20 00:00"})
        self.assertFalse(ok)
        self.assertIn("deadline", reason)

    def test_repair_requests_reasoning_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = parcels.load(home)
            state["drift"]["sample"] = {"status": "open", "alert": "sent", "courier": "GLS", "mail": {"message": {}, "text": "sample"}}
            parcels._save(home, state)
            calls = []
            def answer(**kw):
                calls.append(kw)
                return ""
            parcelrepair.run(home, lambda *args: None, call=answer, now=1765800000)
            self.assertEqual(calls[0].get("reasoning_config"), {"effort": "none"})

    def test_repeated_call_failures_notify_only_once_when_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = parcels.load(home)
            state["drift"]["sample"] = {"status": "open", "alert": "sent", "courier": "GLS", "mail": {"message": {}, "text": "sample"}}
            parcels._save(home, state)
            notices = []
            def failed(**kwargs):
                raise TimeoutError("timeout")
            now = 1765800000.0
            for attempt in range(3):
                parcelrepair.run(home, lambda *args: notices.append(args), call=failed, now=now)
                if attempt < 2:
                    self.assertEqual(notices, [])
                now = parcels.load(home)["drift"]["sample"]["retry_after"] + 1
            parcelrepair.run(home, lambda *args: notices.append(args), call=failed, now=now)
            self.assertEqual(len(notices), 1)

    def test_bad_reply_notifies_only_after_exhausting_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = parcels.load(home)
            state["drift"]["sample"] = {"status": "open", "alert": "sent", "courier": "GLS", "mail": {"message": {}, "text": "sample"}}
            parcels._save(home, state)
            notices = []
            now = 1765800000.0
            for attempt in range(3):
                parcelrepair.run(home, lambda *args: notices.append(args), call=lambda **kw: "", now=now)
                if attempt < 2:
                    self.assertEqual(notices, [])
                now = parcels.load(home)["drift"]["sample"]["retry_after"] + 1
            self.assertEqual(len(notices), 1)

    def test_failed_call_has_persistent_backoff_and_retries_same_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = parcels.load(home)
            state["drift"]["sample"] = {"status": "open", "alert": "sent", "courier": "GLS", "mail": {"message": {}, "text": "sample"}}
            parcels._save(home, state)
            calls = []
            def failed(**kwargs):
                calls.append(kwargs)
                raise TimeoutError("timeout")
            now = 1765800000.0
            parcelrepair.run(home, lambda *args: None, call=failed, now=now)
            entry = parcels.load(home)["drift"]["sample"]
            self.assertGreater(entry.get("retry_after", 0), now)
            parcelrepair.run(home, lambda *args: None, call=failed, now=now + 1)
            self.assertEqual(len(calls), 1)
            parcelrepair.run(home, lambda *args: None, call=failed, now=entry["retry_after"] + 1)
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
