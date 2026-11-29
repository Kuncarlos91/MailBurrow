import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ios_failure_summary import classify, main

class IOSFailureSummaryTests(unittest.TestCase):
    def test_unsupported_target_profile(self):
        self.assertEqual(classify('Target ExamplePod does not support provisioning profiles.'),
                         ['profile-applied-to-unsupported-target'])

    def test_certificate_mismatch(self):
        self.assertEqual(classify('Provisioning profile "Synthetic Profile" doesn\'t include signing certificate "Synthetic Owner".'),
                         ['profile-certificate-mismatch'])

    def test_unknown_error_does_not_echo_private_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'private.log'
            path.write_text('private-marker-987 error: unknown failure', encoding='utf-8')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([str(path)]), 0)
            self.assertNotIn('private-marker-987', output.getvalue())
            self.assertNotIn(str(path), output.getvalue())
            self.assertIn('unclassified-native-failure', output.getvalue())

    def test_missing_log_does_not_echo_path(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(['missing-private-marker.log']), 2)
        self.assertNotIn('missing-private-marker', output.getvalue())

    def test_codesign_trust_errors_use_a_fixed_label(self):
        for message in ('CSSMERR_TP_NOT_TRUSTED', 'CSSMERR_TP_INVALID_ANCHOR_CERT',
                        'unable to build chain to self-signed root for signer Synthetic'):
            with self.subTest(message=message):
                self.assertIn('signing-certificate-untrusted', classify(message))
        self.assertIn('signing-identity-unavailable', classify('no identity found'))

    def test_unknown_error_shaped_payload_is_not_an_output_category(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'native.log'
            path.write_text('CSSMERR_SYNTHETIC_CANARY errSecSyntheticCanary\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([str(path)]), 0)
            self.assertIn('unclassified-native-failure', output.getvalue())
            self.assertNotIn('SYNTHETIC_CANARY', output.getvalue())
            self.assertNotIn('errSecSyntheticCanary', output.getvalue())

    def test_known_error_does_not_echo_adjacent_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'native.log'
            path.write_text('errSecInternalComponent CSSMERR_SYNTHETIC_CANARY\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([str(path)]), 0)
            self.assertIn('keychain-access-denied', output.getvalue())
            self.assertNotIn('SYNTHETIC_CANARY', output.getvalue())
            self.assertNotIn('errSecInternalComponent', output.getvalue())

    def test_oversized_log_is_not_read_or_echoed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'native.log'
            path.write_text('SYNTHETIC_LOG_CANARY')
            output = io.StringIO()
            with patch('ios_failure_summary.MAX_LOG_BYTES', 4), contextlib.redirect_stdout(output):
                self.assertEqual(main([str(path)]), 2)
            self.assertIn('exceeds scan bound', output.getvalue())
            self.assertNotIn('SYNTHETIC_LOG_CANARY', output.getvalue())

if __name__ == '__main__':
    unittest.main()
