import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ios_transfer import MAX_ENVELOPE, Refused, main, verify_envelope


class TransferInputTests(unittest.TestCase):
    def test_errors_have_fixed_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'SYNTHETIC_PATH_CANARY'
            for data in (None, b'SYNTHETIC_DATA_CANARY', b'\x30\x80\0\0', b'\x30\x85abcde'):
                if data is not None:
                    path.write_bytes(data)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(main(['verify-envelope', str(path)]), 1)
                self.assertEqual(output.getvalue(), 'Transfer envelope format refused.\n')

    def test_oversize_file_is_refused_before_parsing(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'oversize'
            with path.open('wb') as handle:
                handle.truncate(MAX_ENVELOPE + 1)
            with patch('ios_transfer.Der.node', side_effect=AssertionError('must not parse')):
                with self.assertRaises(Refused):
                    verify_envelope(path)

    @unittest.skipUnless(os.name == 'posix', 'POSIX special files required')
    def test_special_files_and_symlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            os.mkfifo(root / 'fifo')
            (root / 'file').write_bytes(b'synthetic')
            (root / 'link').symlink_to(root / 'file')
            for name in ('fifo', 'link'):
                with self.subTest(name=name), self.assertRaises((Refused, OSError)):
                    verify_envelope(root / name)


class OpenSSLTransferFormatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.openssl = None
        for candidate in ('/opt/homebrew/opt/openssl@3/bin/openssl',
                          '/usr/local/opt/openssl@3/bin/openssl', shutil.which('openssl')):
            if candidate and Path(candidate).is_file() and subprocess.run(
                    [candidate, 'version'], capture_output=True, text=True).stdout.startswith('OpenSSL 3.'):
                cls.openssl = candidate
                break
        if not cls.openssl:
            raise unittest.SkipTest('OpenSSL 3 required')
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        cls.cert, cls.key = cls.root / 'cert.pem', cls.root / 'key.pem'
        subprocess.run([cls.openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(cls.key), '-out', str(cls.cert), '-days', '1',
                        '-subj', '/CN=Synthetic Transfer'], check=True, capture_output=True)
        (cls.root / 'plain').write_bytes(b'synthetic-transfer-content')

    def envelope(self, cipher='-aes-256-gcm', transport='oaep-sha256'):
        output = self.root / 'envelope.cms'
        command = [self.openssl, 'cms', '-encrypt', '-binary', cipher,
                   '-in', str(self.root / 'plain'), '-outform', 'DER', '-out', str(output),
                   '-recip', str(self.cert)]
        if transport.startswith('oaep'):
            command += ['-keyopt', 'rsa_padding_mode:oaep']
        if transport == 'oaep-sha256':
            command += ['-keyopt', 'rsa_oaep_md:sha256', '-keyopt', 'rsa_mgf1_md:sha256']
        subprocess.run(command, check=True, capture_output=True)
        return output

    def test_approved_native_envelope_is_accepted(self):
        path = self.envelope()
        verify_envelope(path)
        subprocess.run([self.openssl, 'cms', '-decrypt', '-binary', '-inform', 'DER',
                        '-in', str(path), '-inkey', str(self.key), '-out', str(self.root / 'decoded')],
                       check=True, capture_output=True)
        self.assertEqual((self.root / 'decoded').read_bytes(), (self.root / 'plain').read_bytes())

    def test_unauthenticated_or_weaker_algorithms_are_refused(self):
        for cipher, transport in (('-aes-256-cbc', 'oaep-sha256'),
                                  ('-aes-128-gcm', 'oaep-sha256'),
                                  ('-aes-256-gcm', 'pkcs1'),
                                  ('-aes-256-gcm', 'oaep-sha1')):
            with self.subTest(cipher=cipher, transport=transport), self.assertRaises(Refused):
                verify_envelope(self.envelope(cipher, transport))

    def test_truncated_and_appended_data_is_refused(self):
        path = self.envelope()
        original = path.read_bytes()
        for data in (original[:1], original[:10], original[:-1], original + b'\0'):
            path.write_bytes(data)
            with self.assertRaises(Refused):
                verify_envelope(path)


if __name__ == '__main__':
    unittest.main()
