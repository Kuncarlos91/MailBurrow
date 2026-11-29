"""Check job authorization independently of a cached successful preflight."""
import re
import zipfile
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parents[1] /
            '.github/workflows/ios-signing-feasibility.yml').read_text()
JOBS = dict(re.findall(r'^  ([a-z_]+):\n(.*?)(?=^  [a-z_]+:|\Z)',
                       WORKFLOW.split('\njobs:\n', 1)[1], re.M | re.S))
OWNER = {
    'event_name': 'workflow_dispatch', 'repository_id': '1451770492',
    'repository_owner_id': '42720570', 'actor_id': '42720570',
    'triggering_actor': 'Kuncarlos91', 'repository_owner': 'Kuncarlos91',
    'ref': 'refs/heads/main', 'run_attempt': '1',
}


def accepts(job, context):
    match = re.search(r'^    if: >-\n((?:^      [^\n]*\n)+)', JOBS[job], re.M)
    if not match:
        return True
    expression = ' '.join(match[1].split())
    results = []
    for clause in expression.split('&&'):
        comparison = re.fullmatch(r"\s*github\.([a-z_]+)\s*==\s*(?:'([^']*)'|github\.([a-z_]+))\s*", clause)
        if not comparison:
            raise AssertionError('Authorization expression needs review')
        left, literal, right = comparison.groups()
        results.append(context.get(left) == (context.get(right) if right else literal))
    return all(results)


def script_env_block(job, step):
    match = re.search(r'^      - name: ' + re.escape(step) + r'\n(.*?)(?=^      - name: |\Z)', JOBS[job], re.M | re.S)
    if not match:
        raise AssertionError(f'missing step {step}')
    return match[1]


def script_for(job, step):
    block = re.search(r'^      - name: ' + re.escape(step) +
                      r'\n(.*?)(?=^      - name:|\Z)', JOBS[job], re.M | re.S)[1]
    rows = block.splitlines()
    start = rows.index('        run: |') + 1
    return '\n'.join(row[10:] for row in rows[start:]) + '\n'


class FeasibilityAuthorizationTests(unittest.TestCase):
    def test_first_owner_dispatch_is_allowed(self):
        self.assertEqual(set(JOBS), {'preflight', 'build', 'sign'})
        for job in JOBS:
            self.assertTrue(accepts(job, OWNER), job)

    def test_each_job_rejects_untrusted_dispatch_context(self):
        for field, value in {
            'event_name': 'pull_request', 'repository_id': 'other',
            'repository_owner_id': 'other', 'actor_id': 'other',
            'triggering_actor': 'another-user', 'ref': 'refs/heads/other',
        }.items():
            for job in JOBS:
                with self.subTest(field=field, job=job):
                    self.assertFalse(accepts(job, {**OWNER, field: value}))
        for job in JOBS:
            self.assertFalse(accepts(job, {**OWNER, 'ref': 'refs/tags/main'}))

    def test_partial_reruns_cannot_reuse_preflight_authorization(self):
        # GitHub can keep preflight successful while rerunning only build or
        # sign, with the original actor. Each selected job must reject it.
        for attempt in ('2', '3', '50'):
            for job in ('build', 'sign'):
                with self.subTest(attempt=attempt, job=job):
                    self.assertFalse(accepts(job, {**OWNER, 'run_attempt': attempt}))

    def test_experiment_remains_manual_and_has_no_raw_log_fallback(self):
        self.assertRegex(WORKFLOW, r'(?m)^on:\n  workflow_dispatch:\n\n')
        # The only secret is the dummy transfer key, in one signing-job step.
        self.assertEqual(WORKFLOW.count('secrets.'), 1)
        self.assertNotIn('secrets.', JOBS['preflight'] + JOBS['build'])
        self.assertIn('secrets.DUMMY_TRANSFER_KEY', script_env_block('sign', 'Decrypt the bundle with the environment key'))
        self.assertNotRegex(WORKFLOW, r'\btail\s|\bcat\s+[^\n]*\.log')

    def test_signing_helpers_exist_in_the_sparse_checkout(self):
        sparse = re.search(r'^          sparse-checkout: \|\n((?:^            [^\n]*\n)+)',
                           JOBS['sign'], re.M)[1]
        checked_out = {row.strip() for row in sparse.splitlines()}
        used = set(re.findall(r'\bpython3 (tools/[a-z_]+\.py)\b', JOBS['sign']))
        self.assertLessEqual(used, checked_out)

    def _scanner_fixture(self, root, text):
        (root / 'tools').mkdir()
        shutil.copyfile(Path(__file__).with_name('privacy_failure_summary.py'),
                        root / 'tools/privacy_failure_summary.py')
        (root / 'tools/privacy_check.py').write_text(
            'import sys\nsys.stdout.write(' + repr(text) + ')\nsys.exit(1)\n')
        bindir = root / 'bin'
        bindir.mkdir()
        (bindir / 'python3').symlink_to(sys.executable)
        stub = bindir / 'ditto'
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(0o700)
        return bindir

    def test_failed_artifact_scans_cannot_print_tool_output(self):
        for job, step in [('build', 'Package and scan'),
                          ('sign', 'Package and scan the signed result')]:
            with self.subTest(job=job), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                bindir = self._scanner_fixture(root, 'SYNTHETIC_SCAN_CANARY\n')
                (root / 'build/ios/iphoneos/Runner.app').mkdir(parents=True)
                (root / 'pubspec.yaml').write_text('version: 0.6.0+1\n')
                temp = root / 'temp'
                temp.mkdir()
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script_for(job, step)],
                    cwd=root, env={**os.environ, 'RUNNER_TEMP': str(temp),
                                   'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                    text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('artifact privacy scan failed.', result.stdout)
                self.assertNotIn('SYNTHETIC_SCAN_CANARY', result.stdout + result.stderr)

    def test_signed_scan_failure_prints_only_category_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            text = ('Finding 1: provider-token-shaped, email-address-review; values and filenames withheld.\n'
                    'Finding 2: lowercase-synthetic-canary; values and filenames withheld.\n'
                    'Finding 3: person@synthetic.example; values and filenames withheld.\n')
            bindir = self._scanner_fixture(root, text)
            temp = root / 'temp'
            temp.mkdir()
            result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                script_for('sign', 'Package and scan the signed result')], cwd=root,
                env={**os.environ, 'RUNNER_TEMP': str(temp),
                     'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Finding categories: email-address-review provider-token-shaped', result.stdout)
            for leaked in ('lowercase-synthetic-canary', 'person@', 'synthetic.example'):
                self.assertNotIn(leaked, result.stdout + result.stderr)

    def test_sparse_checkout_can_run_the_real_scanner(self):
        sparse = re.search(r'^          sparse-checkout: \|\n((?:^            [^\n]*\n)+)',
                           JOBS['sign'], re.M)[1]
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in (row.strip() for row in sparse.splitlines()):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, target)
            with zipfile.ZipFile(root / 'clean.ipa', 'w') as archive:
                archive.writestr('Payload/Runner.app/Info.plist', 'synthetic fixture')
            env = {**os.environ, 'PYTHONPATH': ''}
            result = subprocess.run([sys.executable, 'tools/privacy_check.py', '--artifact', 'clean.ipa'],
                cwd=root, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('0 item(s) need review.', result.stdout)
            result = subprocess.run([sys.executable, '-I', 'tools/bounded_command.py', '--seconds', '1',
                                    '--', sys.executable, '-c', 'pass'], cwd=root, env=env,
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_signing_job_reserves_cleanup_time(self):
        limit = int(re.search(r'^    timeout-minutes: ([0-9]+)', JOBS['sign'], re.M)[1])
        steps = [int(value) for value in re.findall(r'^        timeout-minutes: ([0-9]+)', JOBS['sign'], re.M)]
        self.assertEqual(len(steps), 8)
        self.assertGreaterEqual(limit - sum(steps), 3)

    def test_signing_job_requires_the_approval_environment(self):
        self.assertIn('\n    environment: ios-transfer-dummy\n', JOBS['sign'])
        self.assertNotIn('environment:', JOBS['build'] + JOBS['preflight'])
        upload = script_env_block('build', 'Hand over the encrypted bundle')
        self.assertIn('runner-unsigned.cms', upload)
        self.assertNotIn('.zip', upload)

    def test_encrypted_transfer_round_trip_and_tamper_refusal(self):
        openssl = shutil.which('openssl')
        version = subprocess.run([openssl, 'version'], capture_output=True, text=True).stdout if openssl else ''
        if not version.startswith('OpenSSL 3.') or not shutil.which('shasum'):
            self.skipTest('OpenSSL 3 and shasum required')
        def local(script):
            return script.replace('/opt/homebrew/opt/openssl@3/bin/openssl', openssl)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'tools/ios_transfer').mkdir(parents=True)
            key = root / 'key.pem'
            cert = root / 'tools/ios_transfer/dummy-recipient.pem'
            subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key),
                            '-out', str(cert), '-days', '1', '-subj', '/CN=Synthetic Transfer'],
                           check=True, capture_output=True)
            pin = subprocess.run([openssl, 'x509', '-in', str(cert), '-noout', '-fingerprint', '-sha256'],
                                 capture_output=True, text=True).stdout.split('=')[1].strip().replace(':', '').lower()
            temp = root / 'temp'
            (temp / 'out').mkdir(parents=True)
            plain = os.urandom(4096)
            (temp / 'out/runner-unsigned.zip').write_bytes(plain)
            output = root / 'github-output'
            env = {**os.environ, 'RUNNER_TEMP': str(temp), 'GITHUB_OUTPUT': str(output),
                   'TRANSFER_RECIPIENT_SHA256': pin}
            enc = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                local(script_for('build', 'Encrypt for the signing runner'))], cwd=root, env=env,
                text=True, capture_output=True)
            self.assertEqual(enc.returncode, 0, enc.stdout + enc.stderr)
            self.assertFalse((temp / 'out/runner-unsigned.zip').exists())
            cipher = (temp / 'out/runner-unsigned.cms').read_bytes()
            self.assertNotIn(plain[:64], cipher)
            cipher_digest = output.read_text().split('cipher_digest=')[1].split()[0]
            plain_digest = __import__('hashlib').sha256(plain).hexdigest()

            # Wrong recipient pin is refused before encrypting.
            bad = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                local(script_for('build', 'Encrypt for the signing runner'))], cwd=root,
                env={**env, 'TRANSFER_RECIPIENT_SHA256': '0' * 64}, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('Transfer recipient certificate mismatch.', bad.stdout)

            def decrypt(data, digest, key_text):
                (temp / 'in').mkdir(exist_ok=True)
                (temp / 'in/runner-unsigned.cms').write_bytes(data)
                return subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                    local(script_for('sign', 'Decrypt the bundle with the environment key'))], cwd=root,
                    env={**os.environ, 'RUNNER_TEMP': str(temp), 'DUMMY_TRANSFER_KEY': key_text,
                         'EXPECTED_CIPHER_DIGEST': digest, 'EXPECTED_DIGEST': plain_digest},
                    text=True, capture_output=True)
            key_text = key.read_text()
            good = decrypt(cipher, cipher_digest, key_text)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertEqual((temp / 'in/runner-unsigned.zip').read_bytes(), plain)
            self.assertFalse((temp / 'transfer-key').exists())
            self.assertNotIn('PRIVATE KEY', good.stdout + good.stderr)

            # Tampered ciphertext with a matching expected digest: GCM refuses,
            # and any partial output is removed.
            (temp / 'in/runner-unsigned.zip').unlink()
            tampered = bytearray(cipher)
            tampered[len(tampered) // 2] ^= 1
            tampered_digest = __import__('hashlib').sha256(tampered).hexdigest()
            refused = decrypt(bytes(tampered), tampered_digest, key_text)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Decryption or authentication failed.', refused.stdout)
            self.assertFalse((temp / 'in/runner-unsigned.zip').exists())
            self.assertFalse((temp / 'transfer-key').exists())

            for label, data, digest, text, message in (
                    ('digest', cipher, '0' * 64, key_text, 'Encrypted digest mismatch.'),
                    ('missing key', cipher, cipher_digest, '', 'Transfer key is missing or not a PEM private key.')):
                with self.subTest(label):
                    result = decrypt(data, digest, text)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stdout)
                    self.assertFalse((temp / 'in/runner-unsigned.zip').exists())

    def test_cleanup_commands_are_bounded(self):
        cleanup = script_for('sign', 'Remove temporary signing material')
        self.assertNotIn('remove-trusted-cert', cleanup)
        for command in ('security delete-keychain',
                        'sudo security delete-certificate', 'rm -rf'):
            with self.subTest(command=command):
                line = next(row for row in cleanup.splitlines() if command in row)
                self.assertIn('bounded ', line)

    def test_fictional_trust_refuses_persistent_or_unknown_runners(self):
        self.assertRegex(JOBS['sign'], r'(?m)^    runs-on: macos-15$')
        identity = script_for('sign', 'Create a throwaway signing identity')
        gate = identity.split('umask 077', 1)[0]
        self.assertIn('RUNNER_ENVIRONMENT', gate)
        with tempfile.TemporaryDirectory() as temporary:
            for environment in (None, '', 'self-hosted', 'unknown-synthetic-canary'):
                with self.subTest(environment=environment):
                    env = {k: v for k, v in os.environ.items() if k != 'RUNNER_ENVIRONMENT'}
                    env.update(RUNNER_TEMP=temporary, PATH=temporary)
                    if environment is not None:
                        env['RUNNER_ENVIRONMENT'] = environment
                    result = subprocess.run([shutil.which('bash'), '-e', '-o', 'pipefail', '-c', identity],
                                            env=env, text=True, capture_output=True)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, 'Fictional trust requires a disposable GitHub-hosted runner.\n')
                    self.assertEqual(result.stderr, '')
                    self.assertFalse((Path(temporary) / 'fake-id').exists())
            result = subprocess.run([shutil.which('bash'), '-e', '-c', gate],
                                    env={**os.environ, 'RUNNER_ENVIRONMENT': 'github-hosted'},
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0)

    def test_codesign_failure_cannot_echo_error_shaped_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'tools').mkdir()
            shutil.copyfile(Path(__file__).with_name('ios_failure_summary.py'),
                            root / 'tools/ios_failure_summary.py')
            bindir = root / 'bin'
            bindir.mkdir()
            stub = bindir / 'codesign'
            stub.write_text("#!/bin/sh\nprintf 'CSSMERR_SYNTHETIC_CANARY errSecSyntheticCanary errSecInternalComponent\\n' >&2\nexit 1\n")
            stub.chmod(0o700)
            (bindir / 'python3').symlink_to(sys.executable)
            temp = root / 'temp'
            temp.mkdir()
            (temp / 'order.txt').write_text(str(temp / 'Example.framework') + '\n')
            result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                script_for('sign', 'Sign nested code, then the app')], cwd=root,
                env={**os.environ, 'RUNNER_TEMP': str(temp), 'FAKE_ID': 'fictional',
                     'FAKE_KEYCHAIN': str(temp / 'fictional.keychain-db'),
                     'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Signing nested code failed.', result.stdout)
            self.assertIn('iOS failure category: keychain-access-denied', result.stdout)
            self.assertNotIn('SYNTHETIC_CANARY', result.stdout + result.stderr)
            self.assertNotIn('errSecSyntheticCanary', result.stdout + result.stderr)

    def test_cleanup_targets_exact_certificate_without_exported_identity(self):
        identity_step = script_for('sign', 'Create a throwaway signing identity')
        self.assertLess(identity_step.index('> "$d/cert-sha1"'),
                        identity_step.index('security add-trusted-cert'))
        for fingerprint, failure in (('a' * 40, False), ('INVALID_SYNTHETIC_HASH', False), ('b' * 40, True)):
            with self.subTest(valid=len(fingerprint) == 40, failure=failure), tempfile.TemporaryDirectory(prefix='ios cleanup ') as temporary:
                root = Path(temporary)
                bindir = root / 'bin'
                bindir.mkdir()
                (root / 'tools').mkdir()
                shutil.copyfile(Path(__file__).with_name('bounded_command.py'), root / 'tools/bounded_command.py')
                (bindir / 'python3').symlink_to(sys.executable)
                logger = bindir / 'security'
                logger.write_text('#!' + sys.executable + '\nimport json,os,sys\n'
                    'with open(os.environ["CALL_LOG"], "a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                    'if os.environ["FAIL_CLEANUP"] == "1":\n'
                    ' print("SYNTHETIC_CLEANUP_CANARY", file=sys.stderr)\n'
                    ' sys.exit(7)\n')
                logger.chmod(0o700)
                sudo = bindir / 'sudo'
                sudo.write_text('#!/bin/sh\nif [ "$1" = -n ]; then shift; fi\nexec "$@"\n')
                sudo.chmod(0o700)
                temp = root / 'temp'
                identity = temp / 'fake-id'
                identity.mkdir(parents=True)
                (identity / 'cert.pem').write_text('fictional')
                (identity / 'cert-sha1').write_text(fingerprint + '\n')
                log = root / 'calls.jsonl'
                env = {k: v for k, v in os.environ.items() if k not in ('FAKE_ID', 'FAKE_KEYCHAIN')}
                env.update(RUNNER_TEMP=str(temp), GITHUB_WORKSPACE=str(root), CALL_LOG=str(log),
                           FAIL_CLEANUP='1' if failure else '0',
                           PATH=str(bindir) + os.pathsep + os.environ['PATH'])
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                    script_for('sign', 'Remove temporary signing material')], cwd=root,
                    env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 1 if failure else 0, result.stderr)
                self.assertNotIn('SYNTHETIC_CLEANUP_CANARY', result.stdout + result.stderr)
                if failure:
                    self.assertEqual(result.stdout.splitlines(), [
                        'Cleanup: keychain removal failed.',
                        'Cleanup: certificate removal failed.',
                        'Cleanup scope: temporary material only; fictional trust relies on hosted runner disposal.'])
                calls = [json.loads(row) for row in log.read_text().splitlines()]
                self.assertEqual([call[0] for call in calls],
                    ['delete-keychain', 'delete-certificate']
                    if len(fingerprint) == 40 else ['delete-keychain'])
                deletions = [call for call in calls if call[0] == 'delete-certificate']
                expected = [['delete-certificate', '-Z', fingerprint,
                             '/Library/Keychains/System.keychain']] if len(fingerprint) == 40 else []
                self.assertEqual(deletions, expected)
                self.assertFalse(identity.exists())


if __name__ == '__main__':
    unittest.main()
