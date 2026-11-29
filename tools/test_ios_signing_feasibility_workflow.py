"""Check job authorization independently of a cached successful preflight."""
import re
import os
import subprocess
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
                block = re.search(r'^      - name: ' + re.escape(step) +
                                  r'\n(.*?)(?=^      - name:|\Z)', JOBS[job], re.M | re.S)[1]
                rows = block.splitlines()
                start = rows.index('        run: |') + 1
                script = '\n'.join(row[10:] for row in rows[start:]) + '\n'
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script],
                    cwd=root, env={**os.environ, 'RUNNER_TEMP': str(temp),
                                   'PATH': str(bindir) + os.pathsep + os.environ['PATH']},
                    text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('artifact privacy scan failed.', result.stdout)
                self.assertNotIn('SYNTHETIC_SCAN_CANARY', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
