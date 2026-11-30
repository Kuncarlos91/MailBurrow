"""CMS authenticity checks for provisioning profiles, using a fictional chain.

The fictional certificates reuse Apple's public distinguished names so the
production signer/issuer pins are exercised; only the root pin is swapped for
the fictional root's fingerprint. ``test_macos_system_roots_contain_apple_root``
runs only on macOS and checks the real Apple Root CA is selectable there.
"""
import contextlib
import hashlib
import io
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ios_profile
from ios_profile import (APPLE_ROOT_SHA256, PROFILE_SIGNER, PROFILE_SIGNER_ISSUER, ProfileError,
                         select_root, verify_cms)



def _openssl3():
    # macOS ships LibreSSL as /usr/bin/openssl; the workflow uses Homebrew OpenSSL 3.
    for candidate in ('/opt/homebrew/opt/openssl@3/bin/openssl', '/usr/local/opt/openssl@3/bin/openssl',
                      shutil.which('openssl')):
        if candidate and Path(candidate).is_file():
            version = subprocess.run([candidate, 'version'], capture_output=True, text=True).stdout
            if version.startswith('OpenSSL 3.'):
                return candidate
    return None


OPENSSL = _openssl3()
CONTENT = plistlib.dumps({'Name': 'fictional profile', 'UUID': '12345678-1234-1234-1234-123456789ABC'})


def _subj(rfc2253):
    # RFC 2253 lists the most specific part first; -subj wants it last.
    return '/' + '/'.join(reversed(rfc2253.split(',')))


def _run(*args, cwd):
    subprocess.run([OPENSSL, *args], cwd=cwd, check=True, capture_output=True)


@unittest.skipUnless(OPENSSL, 'OpenSSL 3 is required')
class VerifyCmsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        d = cls.dir = Path(cls._tmp.name)
        (d / 'ca.ext').write_text('basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n')
        (d / 'leaf.ext').write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n')

        def root(name, cn):
            _run('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', f'{name}.key', '-out', f'{name}.pem',
                 '-days', '30', '-subj', _subj(f'C=US,O=Apple Inc.,OU=Apple Certification Authority,CN={cn}'),
                 '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                 cwd=d)

        def issue(name, subject, issuer, ext):
            _run('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-keyout', f'{name}.key', '-out', f'{name}.csr',
                 '-subj', _subj(subject), cwd=d)
            _run('x509', '-req', '-in', f'{name}.csr', '-CA', f'{issuer}.pem', '-CAkey', f'{issuer}.key',
                 '-CAcreateserial', '-days', '30', '-extfile', ext, '-out', f'{name}.pem', cwd=d)

        root('root', 'Apple Root CA')
        root('other-root', 'Apple Root CA')  # look-alike name, different key
        issue('inter', PROFILE_SIGNER_ISSUER, 'root', 'ca.ext')
        issue('signer', PROFILE_SIGNER, 'inter', 'leaf.ext')
        issue('wwdr', 'C=US,O=Apple Inc.,OU=Developer Relations,CN=Fictional Worldwide Developer Relations', 'root', 'ca.ext')
        issue('developer', 'C=US,O=Fictional Team,CN=iPhone Distribution: Fictional Team', 'wwdr', 'leaf.ext')
        issue('fake-inter', PROFILE_SIGNER_ISSUER, 'other-root', 'ca.ext')
        issue('fake-signer', PROFILE_SIGNER, 'fake-inter', 'leaf.ext')
        (d / 'content.plist').write_bytes(CONTENT)
        der = subprocess.run([OPENSSL, 'x509', '-in', 'root.pem', '-outform', 'DER'], cwd=d, check=True,
                             capture_output=True).stdout
        cls.root_pin = hashlib.sha256(der).hexdigest()
        (d / 'roots.pem').write_bytes((d / 'other-root.pem').read_bytes() + (d / 'root.pem').read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def sign(self, name, *signers, chain=(), content='content.plist'):
        args = ['cms', '-sign', '-binary', '-nodetach', '-md', 'sha256', '-outform', 'DER',
                '-in', content, '-out', f'{name}.mobileprovision']
        for signer in signers:
            args += ['-signer', f'{signer}.pem', '-inkey', f'{signer}.key']
        if chain:
            (self.dir / f'{name}.chain').write_bytes(b''.join((self.dir / f'{c}.pem').read_bytes() for c in chain))
            args += ['-certfile', f'{name}.chain']
        _run(*args, cwd=self.dir)
        return self.dir / f'{name}.mobileprovision'

    def verify(self, profile, roots='roots.pem'):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, 'profile.plist')
            out.write_bytes(b'stale')
            try:
                verify_cms(profile, self.dir / roots, out, openssl=OPENSSL, root_sha256=self.root_pin)
            except ProfileError as error:
                self.assertFalse(out.exists(), 'refusal must remove any earlier output')
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [])
                return str(error)
            return out.read_bytes()

    def test_apple_profile_signer_under_pinned_root_is_accepted(self):
        self.assertEqual(self.verify(self.sign('good', 'signer', chain=['inter'])), CONTENT)

    def test_pinned_root_must_be_present(self):
        (self.dir / 'other-only.pem').write_bytes((self.dir / 'other-root.pem').read_bytes())
        self.assertEqual(self.verify(self.sign('good2', 'signer', chain=['inter']), 'other-only.pem'),
                         'Apple root certificate not available')

    def test_look_alike_chain_is_refused(self):
        profile = self.sign('lookalike', 'fake-signer', chain=['fake-inter', 'other-root'])
        self.assertEqual(self.verify(profile), 'profile signature is not from Apple')

    def test_developer_certificate_under_apple_root_is_refused(self):
        profile = self.sign('developer', 'developer', chain=['wwdr'])
        self.assertEqual(self.verify(profile), 'profile was not signed by Apple profile signing')

    def test_second_signer_is_refused(self):
        profile = self.sign('two', 'signer', 'developer', chain=['inter', 'wwdr'])
        self.assertEqual(self.verify(profile), 'profile must have exactly one signer')

    def test_tampered_content_is_refused(self):
        data = bytearray(self.sign('tamper', 'signer', chain=['inter']).read_bytes())
        index = data.find(b'fictional profile')
        self.assertGreater(index, 0)
        data[index] ^= 0x01
        tampered = self.dir / 'tampered.mobileprovision'
        tampered.write_bytes(bytes(data))
        self.assertEqual(self.verify(tampered), 'profile signature is not from Apple')

    def test_missing_intermediate_and_garbage_are_refused(self):
        self.assertEqual(self.verify(self.sign('nochain', 'signer')), 'profile signature is not from Apple')
        garbage = self.dir / 'garbage.mobileprovision'
        garbage.write_bytes(CONTENT)
        self.assertEqual(self.verify(garbage), 'profile signature is not from Apple')

    def test_oversized_profile_is_refused_before_openssl(self):
        big = self.dir / 'big.mobileprovision'
        big.write_bytes(b'\0' * (ios_profile.MAX_PROFILE_BYTES + 1))
        with mock.patch('subprocess.run', side_effect=AssertionError('openssl must not run')):
            self.assertEqual(self.verify(big), 'profile too large')

    def test_default_trust_stores_are_disabled(self):
        calls = []
        real = subprocess.run

        def record(args, **kwargs):
            calls.append(args)
            return real(args, **kwargs)

        with mock.patch('subprocess.run', side_effect=record):
            self.verify(self.sign('stores', 'signer', chain=['inter']))
        verify = next(c for c in calls if c[1:3] == ['cms', '-verify'])
        for flag in ('-no-CApath', '-no-CAstore', '-binary'):
            self.assertIn(flag, verify)
        self.assertNotIn('-noverify', verify)
        self.assertNotIn('-nosigs', verify)

    def test_cli_output_is_fixed_text(self):
        profile = self.sign('cli', 'developer', chain=['wwdr'])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ios_profile, 'APPLE_ROOT_SHA256', self.root_pin):
            for args, expected, code in (
                    ([str(self.dir / 'good.mobileprovision')],
                     'Profile signature verified: Apple Root CA, Apple profile signing.\n', 0),
                    ([str(profile)], 'Refused: profile was not signed by Apple profile signing.\n', 1)):
                self.sign('good', 'signer', chain=['inter'])
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    result = ios_profile.main(['verify-cms', *args, str(self.dir / 'roots.pem'),
                                               str(Path(tmp, 'p.plist')), '--openssl', OPENSSL])
                self.assertEqual((result, stdout.getvalue()), (code, expected))
                self.assertNotIn('Fictional Team', stdout.getvalue())

    def test_pinned_constants(self):
        self.assertRegex(APPLE_ROOT_SHA256, r'^[a-f0-9]{64}$')
        self.assertEqual(PROFILE_SIGNER, 'C=US,O=Apple Inc.,CN=Apple iPhone OS Provisioning Profile Signing')
        self.assertEqual(PROFILE_SIGNER_ISSUER,
                         'C=US,O=Apple Inc.,OU=Certification Authority,CN=Apple iPhone Certification Authority')


class SelectRootTest(unittest.TestCase):
    def test_ignores_malformed_blocks(self):
        bundle = b'-----BEGIN CERTIFICATE-----\n!!!!\n-----END CERTIFICATE-----\n'
        with self.assertRaises(ProfileError):
            select_root(bundle, APPLE_ROOT_SHA256)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('security'), 'macOS system roots only')
    def test_macos_system_roots_contain_apple_root(self):
        roots = subprocess.run(['security', 'find-certificate', '-a', '-c', 'Apple Root CA', '-p',
                                '/System/Library/Keychains/SystemRootCertificates.keychain'],
                               check=True, capture_output=True).stdout
        pem = select_root(roots, APPLE_ROOT_SHA256)
        self.assertEqual(len(re.findall(rb'BEGIN CERTIFICATE', pem)), 1)


if __name__ == '__main__':
    unittest.main()
