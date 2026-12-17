"""Replay courier mail formats through the real ingress and a temporary store."""
import base64
from email.message import EmailMessage
import html
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.custom import mail, parcellayouts, parcels, places


FIXTURES = Path(__file__).parent / 'fixtures'
GLS = json.loads((FIXTURES / 'gls-placement.json').read_text())
GLS_OVERRIDE = json.loads((FIXTURES / 'gls-response.json').read_text())['descriptor']
NOW = GLS['message']['date']
ACCOUNT = 'person@example.test'


def gls_html():
    return html_lines(GLS['text'].splitlines())


def html_lines(lines):
    lines = [html.escape(line).replace(' ', '&nbsp;') for line in lines]
    return '<!-- mail wrapper --><p>' + '<br>'.join(f'<span>{line}</span>' for line in lines) + '</p>'


def scan(home, raw, now=NOW):
    def gog(args, timeout):
        if 'search' in args:
            data = {'messages': [{'id': raw['id']}]}
        else:
            data = raw
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    return mail.sync_gmail_parcels(home, run_gog=gog, accounts=[ACCOUNT], now=now)


def sync_raw(home, message, text, markup, now=NOW):
    mime = EmailMessage()
    mime.set_content(text)
    mime.add_alternative(markup, subtype='html')
    encoded = base64.urlsafe_b64encode(mime.as_bytes()).decode().rstrip('=')
    inbox = SimpleNamespace(root=home, _gmail=lambda account: SimpleNamespace(
        fetch=lambda *args: {'raw': encoded},
    ))
    return parcels.after_sync(inbox, SimpleNamespace(via='gmail_api'), [message], {}, now=now)


class MailFormatReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(places, '_get_json', return_value=[]))
        self.home = Path(tmp.name)
        path = parcellayouts.override_path(self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'descriptors': [GLS_OVERRIDE]}))

    def assert_ready_gls(self):
        state = parcels.load(self.home)
        self.assertFalse(state['drift'])
        self.assertFalse(state['outbox'])
        self.assertEqual(len(state['parcels']), 1)
        record = next(iter(state['parcels'].values()))
        self.assertEqual(record['status'], 'ready')
        self.assertEqual(record['sender'], 'Minta Bolt')
        self.assertEqual(record['locker'], 'Mintaváros Teszt tér 1')
        self.assertEqual(record['code'], '654321')
        self.assertTrue(record['item_id'])

    def test_gog_top_level_html_fragment_keeps_courier_fields_clean(self):
        raw = {'id': 'example-fragment', 'from': GLS['message']['address'],
               'subject': GLS['message']['subject'], 'body': gls_html()}
        self.assertEqual(scan(self.home, raw), {'scanned': 1, 'updated': 1})
        self.assert_ready_gls()
        before = parcels.load(self.home)
        message = {**GLS['message'], 'id': f'gmail:{ACCOUNT}:{raw["id"]}'}
        sync_raw(self.home, message, GLS['text'], gls_html())
        self.assertEqual(scan(self.home, raw), {'scanned': 0, 'updated': 0})
        self.assertEqual(parcels.load(self.home), before)

    def test_gog_multipart_uses_html_when_plain_alternative_is_blank(self):
        def part(mime, text):
            data = base64.urlsafe_b64encode(text.encode()).decode().rstrip('=')
            return {'mimeType': mime, 'body': {'data': data}}

        raw = {'id': 'example-multipart', 'from': GLS['message']['address'],
               'subject': GLS['message']['subject'], 'payload': {
                   'mimeType': 'multipart/alternative', 'parts': [
                       part('text/plain', '\r\n \t\u200b'),
                       part('text/html', gls_html()),
                   ],
               }}
        self.assertEqual(scan(self.home, raw), {'scanned': 1, 'updated': 1})
        self.assert_ready_gls()

    def test_raw_mime_uses_html_when_plain_alternative_is_blank(self):
        message = {**GLS['message'], 'id': f'gmail:{ACCOUNT}:example-raw'}
        self.assertEqual(sync_raw(self.home, message, '\n \t\u200b', gls_html()), 1)
        self.assert_ready_gls()

    def test_raw_mime_prefers_nonblank_plain_alternative(self):
        message = {**GLS['message'], 'id': f'gmail:{ACCOUNT}:example-plain'}
        self.assertEqual(sync_raw(self.home, message, GLS['text'], gls_html().replace('654321', '765432')), 1)
        self.assert_ready_gls()

    def test_gls_replay_after_reconciliation_preserves_the_existing_pickup(self):
        state = parcels.load(self.home)
        state['parcels'] = {
            'waiting': {'status': 'superseded', 'courier': 'GLS', 'ids': ['1234567890'],
                        'superseded_by': 'ready', 'superseded_at': NOW},
            'ready': {'status': 'ready', 'courier': 'GLS', 'code': '654321',
                      'ids': ['1234567890'], 'parcel_id': '1234567890'},
            'old': {'status': 'expired', 'courier': 'GLS', 'ids': ['9876543210']},
        }
        parcels._save(self.home, state)
        raw = {'id': 'example-reconciled', 'from': GLS['message']['address'],
               'subject': GLS['message']['subject'], 'body': gls_html()}
        self.assertEqual(scan(self.home, raw), {'scanned': 1, 'updated': 1})
        after = parcels.load(self.home)
        self.assertEqual({key: row['status'] for key, row in after['parcels'].items()},
                         {'waiting': 'superseded', 'ready': 'ready', 'old': 'expired'})
        self.assertTrue(after['parcels']['ready']['item_id'])
        self.assertFalse(after['drift'])
        self.assertFalse(after['outbox'])
        message = {**GLS['message'], 'id': f'gmail:{ACCOUNT}:{raw["id"]}'}
        sync_raw(self.home, message, GLS['text'], gls_html())
        self.assertEqual(parcels.load(self.home), after)

    def test_dismissed_mail_stays_dismissed_when_it_falls_out_of_seen_cache(self):
        parcellayouts.override_path(self.home).unlink()
        raw = {'id': 'example-drift', 'from': GLS['message']['address'],
               'subject': GLS['message']['subject'], 'body': gls_html()}
        self.assertEqual(scan(self.home, raw), {'scanned': 1, 'updated': 1})
        before = parcels.load(self.home)
        self.assertEqual(len(before['drift']), 1)
        fingerprint, drift = next(iter(before['drift'].items()))
        drift.update(status='dismissed', dismissed_at=NOW)
        before['outbox'] = [row for row in before['outbox']
                            if not (row.get('kind') == 'drift' and row.get('fp') == fingerprint)]
        parcels._save(self.home, before)
        # A second reader includes a footer label; it changes the layout fingerprint,
        # but not the account-scoped source message ID.
        message = {**GLS['message'], 'id': f'gmail:{ACCOUNT}:example-drift'}
        alternate = GLS['text'] + '\nHelp: test'
        self.assertNotEqual(parcellayouts.fingerprint(message, alternate), next(iter(before['drift'])))
        sync_raw(self.home, message, alternate, gls_html())
        self.assertEqual(parcels.load(self.home), before)
        before['seen_mails'].extend(f'other-{i}' for i in range(parcels.SEEN_KEEP))
        parcels._save(self.home, before)
        self.assertNotIn(message['id'], before['seen_mails'])
        sync_raw(self.home, message, alternate, gls_html())
        after = parcels.load(self.home)
        self.assertEqual(len(after['parcels']), len(before['parcels']))
        self.assertFalse(after['outbox'])
        self.assertEqual(after, before)

    def test_html_family_forward_stays_closed_after_collection_or_expiry(self):
        fixture = self.courier_fixture('case2-foxpost-abox-forwarded')
        message, text = parcellayouts.fixture_input(fixture)
        raw = {'id': 'example-forward', 'from': message['address'], 'date': fixture['message']['date'],
               'subject': message['subject'], 'body': html_lines(fixture['lines'])}
        message['id'] = f'gmail:{ACCOUNT}:{raw["id"]}'
        for terminal in ('collected', 'expired'):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                now = message['date']
                self.assertEqual(scan(home, raw, now), {'scanned': 1, 'updated': 1})
                state = parcels.load(home)
                record, = state['parcels'].values()
                self.assertEqual((record['status'], record['code']), ('ready', fixture['expect']['code']))
                if terminal == 'collected':
                    self.assertEqual(parcels.mark_collected(home, 'FOXPOST', now=now + 1), 1)
                else:
                    now = record['deadline_ts'] + 1
                    self.assertEqual(parcels.sweep(home, now=now), 1)
                before = parcels.load(home)
                self.assertEqual(before['parcels'][record['key']]['status'], terminal)
                sync_raw(home, message, text, raw['body'], now=now + 2)
                self.assertEqual(parcels.load(home), before)
                self.assertFalse(before['outbox'])

    def test_html_cod_authentication_and_plain_opening_code_remain_distinct(self):
        first = self.courier_fixture('case3-foxpost-zbox-pay-first')
        paid = self.courier_fixture('case4-foxpost-zbox-opening-code-after-payment')
        for i, fixture in enumerate((first, paid)):
            message, text = parcellayouts.fixture_input(fixture)
            raw = {'id': f'example-cod-{i}', 'from': message['address'], 'date': fixture['message']['date'],
                   'subject': message['subject'], 'body': html_lines(fixture['lines']) if i == 0 else text}
            self.assertEqual(scan(self.home, raw, message['date']), {'scanned': 1, 'updated': 1})
            state = parcels.load(self.home)
            record, = state['parcels'].values()
            self.assertFalse(state['drift'])
            self.assertEqual(record['status'], fixture['expect']['status'])
            self.assertEqual(record.get('code'), fixture['expect']['code'])
            self.assertEqual(record['auth_code'], first['expect']['auth_code'])
            self.assertEqual(bool(record.get('cod_paid')), i == 1)

    @staticmethod
    def courier_fixture(name):
        path = Path(parcellayouts.__file__).with_name('parcel_fixtures.json')
        return next(f for f in json.loads(path.read_text())['fixtures'] if f['name'] == name)
