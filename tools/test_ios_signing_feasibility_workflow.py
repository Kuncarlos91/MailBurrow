"""Check job authorization independently of a cached successful preflight."""
import re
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
        self.assertNotIn('secrets.', WORKFLOW)
        self.assertNotRegex(WORKFLOW, r'\btail\s|\bcat\s+[^\n]*\.log')

    def test_signing_helpers_exist_in_the_sparse_checkout(self):
        sparse = re.search(r'^          sparse-checkout: \|\n((?:^            [^\n]*\n)+)',
                           JOBS['sign'], re.M)[1]
        checked_out = {row.strip() for row in sparse.splitlines()}
        used = set(re.findall(r'\bpython3 (tools/[a-z_]+\.py)\b', JOBS['sign']))
        self.assertLessEqual(used, checked_out)

    def test_failed_artifact_scans_cannot_print_tool_output(self):
        for job, step in [('build', 'Package and scan'),
                          ('sign', 'Package and scan the signed result')]:
            with self.subTest(job=job), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                bindir = root / 'bin'
                bindir.mkdir()
                # Mock only the packaging and scanner commands; no native
                # signing tools or real credentials are used by this test.
                for name, body in [('ditto', 'exit 0'), ('python3',
                        "printf 'SYNTHETIC_SCAN_CANARY\\n'; printf 'SYNTHETIC_SCAN_CANARY\\n' >&2; exit 9")]:
                    stub = bindir / name
                    stub.write_text('#!/bin/sh\n' + body + '\n')
                    stub.chmod(0o700)
                (root / 'build/ios/iphoneos/Runner.app').mkdir(parents=True)
                (root / 'pubspec.yaml').write_text('version: 0.6.0+1\n')
                temp = root / 'temp'
                temp.mkdir()
                script = script_for(job, step)
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script],
                    cwd=root, env={**os.environ, 'RUNNER_TEMP': str(temp),
                                   'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                    text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('artifact privacy scan failed.', result.stdout)
                self.assertNotIn('SYNTHETIC_SCAN_CANARY', result.stdout + result.stderr)

    def test_signed_scan_failure_prints_only_category_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bindir = root / 'bin'
            bindir.mkdir()
            scan = ("printf 'Examined 9 artifact entries.\\n"
                    "Finding 1: code-signature-metadata, email-address-review; values and filenames withheld.\\n"
                    "Finding 2: SYNTHETIC_SCAN_CANARY; values and filenames withheld.\\n"
                    "Finding 3: person@synthetic.example; values and filenames withheld.\\n'; exit 1")
            for name, body in [('ditto', 'exit 0'), ('python3', scan)]:
                stub = bindir / name
                stub.write_text('#!/bin/sh\n' + body + '\n')
                stub.chmod(0o700)
            temp = root / 'temp'
            temp.mkdir()
            result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                script_for('sign', 'Package and scan the signed result')], cwd=root,
                env={**os.environ, 'RUNNER_TEMP': str(temp),
                     'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Finding categories: code-signature-metadata email-address-review', result.stdout)
            for leaked in ('SYNTHETIC_SCAN_CANARY', 'person@', 'synthetic.example'):
                self.assertNotIn(leaked, result.stdout + result.stderr)

    def test_cleanup_commands_are_bounded(self):
        cleanup = script_for('sign', 'Remove temporary signing material')
        for command in ('security delete-keychain', 'sudo security remove-trusted-cert',
                        'sudo security delete-certificate'):
            with self.subTest(command=command):
                line = next(row for row in cleanup.splitlines() if command in row)
                self.assertIn('bounded ', line)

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
        for fingerprint in ('a' * 40, 'INVALID_SYNTHETIC_HASH'):
            with self.subTest(valid=len(fingerprint) == 40), tempfile.TemporaryDirectory(prefix='ios cleanup ') as temporary:
                root = Path(temporary)
                bindir = root / 'bin'
                bindir.mkdir()
                logger = bindir / 'security'
                logger.write_text('#!' + sys.executable + '\nimport json,os,sys\n'
                    'with open(os.environ["CALL_LOG"], "a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n')
                logger.chmod(0o700)
                sudo = bindir / 'sudo'
                sudo.write_text('#!/bin/sh\nexec "$@"\n')
                sudo.chmod(0o700)
                temp = root / 'temp'
                identity = temp / 'fake-id'
                identity.mkdir(parents=True)
                (identity / 'cert.pem').write_text('fictional')
                (identity / 'cert-sha1').write_text(fingerprint + '\n')
                log = root / 'calls.jsonl'
                env = {k: v for k, v in os.environ.items() if k not in ('FAKE_ID', 'FAKE_KEYCHAIN')}
                env.update(RUNNER_TEMP=str(temp), CALL_LOG=str(log),
                           PATH=str(bindir) + os.pathsep + os.environ['PATH'])
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c',
                    script_for('sign', 'Remove temporary signing material')], cwd=root,
                    env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [json.loads(row) for row in log.read_text().splitlines()]
                deletions = [call for call in calls if call[0] == 'delete-certificate']
                expected = [['delete-certificate', '-Z', fingerprint,
                             '/Library/Keychains/System.keychain']] if len(fingerprint) == 40 else []
                self.assertEqual(deletions, expected)
                self.assertFalse(identity.exists())


if __name__ == '__main__':
    unittest.main()
