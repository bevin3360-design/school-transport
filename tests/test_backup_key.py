"""Guard the gpg passphrase hand-off encoding.

Windows text mode silently rewrites "\n" as "\r\n"; when that happens the CRLF
becomes part of the encryption key and an operator typing the passphrase at the
prompt can no longer open their own backups.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))

import backup_production as bp  # noqa: E402
import restore_backup as rb  # noqa: E402


class PassedBytes(unittest.TestCase):
    def setUp(self):
        self.captured = []

        def fake_run(cmd, input=None, capture_output=True, **kwargs):
            self.captured.append({'input': input, 'text': kwargs.get('text')})
            return mock.Mock(returncode=0, stderr=b'')

        self.patcher = mock.patch.object(bp.subprocess, 'run', side_effect=fake_run)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_encrypt_sends_no_carriage_return(self):
        bp.gpg_encrypt('gpg', 'src', 'dst', 'pass-phrase-1234', ['secret'])
        payload = self.captured[0]['input']
        self.assertIsInstance(payload, bytes)
        self.assertNotIn(b'\r', payload)
        self.assertEqual(payload, b'pass-phrase-1234\n')

    def test_encrypt_does_not_use_text_mode(self):
        bp.gpg_encrypt('gpg', 'src', 'dst', 'pass-phrase-1234', ['secret'])
        self.assertIsNone(self.captured[0]['text'])


class RestoredBytes(unittest.TestCase):
    def test_decrypt_sends_no_carriage_return(self):
        captured = {}

        def fake_run(cmd, input=None, capture_output=True, **kwargs):
            captured['input'] = input
            captured['text'] = kwargs.get('text')
            return mock.Mock(returncode=0, stderr=b'')

        with mock.patch.object(rb.subprocess, 'run', side_effect=fake_run):
            rb.decrypt('gpg', 'archive', 'target', 'pass-phrase-1234')
        self.assertEqual(captured['input'], b'pass-phrase-1234\n')
        self.assertNotIn(b'\r', captured['input'])
        self.assertIsNone(captured['text'])


if __name__ == '__main__':
    unittest.main()
