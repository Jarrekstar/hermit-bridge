from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
import hermes_app_bridge as bridge


class TidingsManagedHomeTests(unittest.TestCase):
    def test_child_process_keeps_the_bridges_selected_home(self):
        expected = Path('/srv/managed-hermes')
        with patch.object(bridge, 'HOME', expected), patch.dict(bridge.os.environ,
                {'HERMES_HOME': '/wrong-home', 'HERMES_DISABLE_LAZY_INSTALLS': '1'}, clear=True):
            child_env = bridge.hermes_env()
        self.assertEqual(child_env.get('HERMES_HOME'), str(expected))
        self.assertNotIn('HERMES_DISABLE_LAZY_INSTALLS', child_env)

    def test_profile_creation_keeps_owner_credentials_out_of_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(bridge, 'HOME', Path(tmp)), patch.object(bridge, 'hermes_binary', return_value='hermes'), \
                 patch.object(bridge, 'strip_tidings_profile'):
                def create_profile(args, *, env, **kwargs):
                    self.assertIn('--no-credentials', args)
                    self.assertIn('--no-skills', args)
                    self.assertNotIn('--clone-from', args)
                    self.assertEqual(env.get('HERMES_HOME'), tmp)
                    bridge.tidings_home().mkdir(parents=True)
                    return bridge.subprocess.CompletedProcess(args, 0)

                bridge.ensure_tidings(run=create_profile)
