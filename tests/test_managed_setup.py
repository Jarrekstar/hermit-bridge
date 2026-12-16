import argparse
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from bridge import hermit_setup as setup


class ManagedSetupTests(unittest.TestCase):
    def test_only_plain_private_origins(self):
        for url in ('http://10.0.1.1', 'http://172.31.0.1:8650', 'http://192.168.1.1:8650/'):
            with self.subTest(url=url):
                self.assertTrue(setup.private_http_origin(url))
        for url in ('http://example.org', 'http://127.0.0.1', 'http://172.32.0.1',
                    'https://192.168.1.1', 'http://me:pass@192.168.1.1', 'http://192.168.1.1/path',
                    'http://192.168.1.1?x=y', 'http://192.168.1.1#part', 'http://192.168.1.1:0',
                    'http://192.168.1.1:99999'):
            with self.subTest(url=url):
                self.assertFalse(setup.private_http_origin(url))

    def test_managed_check_never_mints_code(self):
        reply = io.BytesIO(json.dumps({'status': 'ok'}).encode())
        with patch.object(setup.urllib.request, 'urlopen', return_value=reply), \
             patch.object(setup, 'profiles', return_value={'default': Path('/fake')}), \
             patch.object(setup, 'api_key', return_value='synthetic-key-for-test'), \
             patch('hermes_app_bridge.new_pair_code') as code, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(setup.managed_setup(argparse.Namespace(check=True, yes=True), 'http://192.168.1.1'), 0)
        code.assert_not_called()

    def test_profile_allowlist_excludes_other_folders(self):
        import tempfile
        import hermes_app_bridge as bridge
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            for name in ('atlas', 'unrelated'):
                folder = home / 'profiles' / name
                folder.mkdir(parents=True)
                (folder / '.env').touch()
            with patch.object(bridge, 'HOME', home), patch.dict(bridge.os.environ, {'HERMIT_ALLOWED_PROFILES': ' atlas '}, clear=True):
                self.assertEqual(set(bridge.homes()), {'default', 'atlas'})
