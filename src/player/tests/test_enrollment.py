import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from app import utils

RECEIVER_KEY = 'a' * 43


class EnrollmentTests(unittest.TestCase):
    def test_new_device_prompts_without_echo(self):
        with patch.object(utils, 'read_saved_api_key', return_value=None), patch.object(utils.getpass, 'getpass', return_value=RECEIVER_KEY) as prompt:
            self.assertEqual(utils.get_or_read_api_key(), RECEIVER_KEY)
            prompt.assert_called_once_with('Enter Receiver API Key: ')

    def test_legacy_voting_key_rejected_by_new_enrollment_prompt(self):
        with patch.object(utils.getpass, 'getpass', return_value='a' * 64), self.assertRaises(SystemExit) as failure:
            utils.prompt_receiver_key()
        self.assertIn('not the voting token', str(failure.exception))

    def test_existing_saved_key_still_works(self):
        with patch.object(utils, 'read_saved_api_key', return_value='existing'), patch.object(utils, 'prompt_receiver_key') as prompt:
            self.assertEqual(utils.get_or_read_api_key(), 'existing')
            prompt.assert_not_called()

    def test_enroll_overrides_environment_and_saved_key(self):
        device = SimpleNamespace(name='test', channels=2, samplerate=48000, channels_assumed=False)
        # Failed setup must not modify existing config or launch playback.
        with patch.dict(os.environ, {'COSOUND_API_KEY': 'legacy'}), patch.object(main, 'prompt_receiver_key', return_value=RECEIVER_KEY), patch.object(main, 'detect_output', return_value=device), patch.object(main, 'setup', side_effect=RuntimeError('auth failed')) as setup, patch.object(main, 'save_config') as save, self.assertRaises(RuntimeError):
            main.main(enroll=True)
        setup.assert_called_once_with(RECEIVER_KEY, main.CONDITION_SAMPLE_RATE)
        save.assert_not_called()

    def test_explicit_token_starts_without_a_prompt(self):
        device = SimpleNamespace(name='test', channels=2, samplerate=48000, channels_assumed=False)
        with patch.dict(os.environ, {'COSOUND_API_KEY': 'legacy'}), patch.object(main, 'prompt_receiver_key') as prompt, patch.object(main, 'get_or_read_api_key') as saved, patch.object(main, 'detect_output', return_value=device), patch.object(main, 'setup', side_effect=RuntimeError('stop before audio')) as setup, self.assertRaises(RuntimeError):
            main.main(token=RECEIVER_KEY)
        prompt.assert_not_called()
        saved.assert_not_called()
        setup.assert_called_once_with(RECEIVER_KEY, main.CONDITION_SAMPLE_RATE)

    def test_save_config_atomically_replaces_previous_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'cosound.json')
            path.write_text('{"API_KEY":"legacy"}')
            with patch.object(main, 'CONFIG_PATH', str(path)):
                main.save_config(RECEIVER_KEY, {'1': '/sound'})
            self.assertEqual(json.loads(path.read_text()), {'API_KEY': RECEIVER_KEY, 'MANIFEST': {'1': '/sound'}})
            self.assertEqual(list(Path(directory).iterdir()), [path])
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_headless_enrollment_refuses_prompt(self):
        with patch.object(main, 'prompt_receiver_key') as prompt, self.assertRaises(SystemExit):
            main.main(headless=True, enroll=True)
        prompt.assert_not_called()
