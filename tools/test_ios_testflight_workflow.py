"""Structural and behavioural checks for the public iOS TestFlight workflow."""
import os
import re
import subprocess
import sys
import shlex
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_TEXT = (ROOT / '.github/workflows/ios-testflight.yml').read_text()
JOBS = dict(re.findall(r'^  ([a-z_]+):\n(.*?)(?=^  [a-z_]+:\n|\Z)',
                       WORKFLOW_TEXT.split('\njobs:\n', 1)[1], re.M | re.S))
OWNER = {
    'event_name': 'workflow_dispatch', 'repository_id': '1451770492',
    'repository_owner_id': '42720570', 'actor_id': '42720570',
    'triggering_actor': 'Kuncarlos91', 'repository_owner': 'Kuncarlos91',
    'ref': 'refs/heads/main', 'run_attempt': '1',
}


def accepts(job, context):
    match = re.search(r'^    if: >-\n((?:^      [^\n]*\n)+)', JOBS[job], re.M)
    if not match:
        raise AssertionError(f'{job} has no authorization expression')
    expression = ' '.join(match[1].split())
    results = []
    for clause in expression.split('&&'):
        comparison = re.fullmatch(r"\s*github\.([a-z_]+)\s*==\s*(?:'([^']*)'|github\.([a-z_]+))\s*", clause)
        if not comparison:
            raise AssertionError('Authorization expression needs review')
        left, literal, right = comparison.groups()
        results.append(context.get(left) == (context.get(right) if right else literal))
    return all(results)


def steps(job):
    return dict(re.findall(r'^      - name: ([^\n]+)\n(.*?)(?=^      - name: |\Z)', JOBS[job], re.M | re.S))


def step(job, name):
    found = steps(job)
    if name not in found:
        raise AssertionError(f'missing step {name}')
    return found[name]


def script(job, name):
    block = step(job, name)
    match = re.search(r'^        run: \|\n((?:^(?:          [^\n]*|)\n)+)', block, re.M)
    if not match:
        raise AssertionError(f'{name} has no run script')
    return textwrap.dedent(match[1])


def step_env(job, name):
    match = re.search(r'^        env:\n((?:^          [^\n]*\n)+)', step(job, name), re.M)
    return match[1] if match else ''


def timeouts(job):
    return [int(v) for v in re.findall(r'^        timeout-minutes: ([0-9]+)', JOBS[job], re.M)]


class TestflightWorkflowTests(unittest.TestCase):
    def test_manual_only_with_read_permissions(self):
        self.assertRegex(WORKFLOW_TEXT, r'(?m)^on:\n  workflow_dispatch:\n')
        self.assertNotRegex(WORKFLOW_TEXT, r'(?m)^  (push|pull_request|pull_request_target|schedule|workflow_run):')
        self.assertRegex(WORKFLOW_TEXT, r'(?m)^permissions:\n  contents: read\n\n')

    def test_every_job_requires_first_owner_dispatch_on_main(self):
        for job in JOBS:
            with self.subTest(job=job):
                self.assertTrue(accepts(job, OWNER))
                for key, value in (('actor_id', '1'), ('triggering_actor', 'someone-else'),
                                   ('ref', 'refs/heads/feature'), ('run_attempt', '2'),
                                   ('event_name', 'push'), ('repository_id', '1')):
                    self.assertFalse(accepts(job, {**OWNER, key: value}), key)

    def test_secrets_only_in_the_approved_signing_job(self):
        self.assertNotIn('secrets.', JOBS['preflight'] + JOBS['build'])
        self.assertIn('\n    environment: ios-testflight\n', JOBS['sign'])
        self.assertNotIn('environment:', JOBS['build'] + JOBS['preflight'])
        self.assertEqual(WORKFLOW_TEXT.count('secrets.'), sum(step_env('sign', n).count('secrets.') for n in steps('sign')))
        holders = {name for name in steps('sign') if 'secrets.' in step_env('sign', name)}
        self.assertEqual(holders, {
            'Decrypt the bundle with the environment key',
            'Import the distribution identity and check the profile',
            'Sign nested code, then the app',
            'Upload to App Store Connect',
        })

    def test_upload_is_opt_in_and_default_off(self):
        self.assertTrue(step('sign', 'Upload to App Store Connect').startswith('        if: inputs.upload == true\n'))
        upload = re.search(r'(?ms)^      upload:\n(.*?)(?=^permissions:)', WORKFLOW_TEXT)[1]
        self.assertIn('default: false', upload)
        self.assertIn('type: boolean', upload)

    def test_no_expressions_inside_shell_scripts(self):
        for job in JOBS:
            for name, block in steps(job).items():
                if '        run: |' in block:
                    self.assertNotIn('${{', script(job, name), name)

    def test_signing_job_uses_only_reviewed_helpers(self):
        checkout = step('sign', 'Check out signing helpers only')
        self.assertIn('sparse-checkout-cone-mode: false', checkout)
        paths = re.search(r'(?ms)sparse-checkout: \|\n(.*?)\n          sparse-checkout-cone-mode', checkout)[1].split()
        self.assertTrue(paths)
        for path in paths:
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertTrue(path.startswith('tools/') and path.endswith('.py'), path)
        self.assertNotIn('flutter', JOBS['sign'].lower())
        self.assertNotIn('pub get', JOBS['sign'])

    def test_job_timeouts_leave_headroom(self):
        for job in ('build', 'sign'):
            limit = int(re.search(r'(?m)^    timeout-minutes: ([0-9]+)', JOBS[job])[1])
            self.assertGreaterEqual(limit - sum(timeouts(job)), 3, job)

    def test_disabled_until_recipient_is_configured(self):
        self.assertRegex(WORKFLOW_TEXT, r"(?m)^  SIGNING_ENABLED: '(true|false)'$")
        result = self._preflight(SIGNING_ENABLED='false')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, 'Signing is switched off by SIGNING_ENABLED.\n')
        pin = re.search(r'(?m)^  TRANSFER_RECIPIENT_SHA256: (\S+)$', WORKFLOW_TEXT)[1]
        recipient = ROOT / 'tools/ios_transfer/testflight-recipient.crt'
        if pin == 'PENDING_OWNER_CERTIFICATE':
            self.assertFalse(recipient.exists())
        else:
            self.assertRegex(pin, r'^[a-f0-9]{64}$')
            self.assertTrue(recipient.exists())

    def _preflight(self, **overrides):
        body = script('preflight', 'Validate inputs')
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'pubspec.yaml').write_text('name: x\nversion: 0.6.0+33\n')
            env = {**os.environ, 'SIGNING_ENABLED': 'true', 'TRANSFER_RECIPIENT_SHA256': 'a' * 64,
                   'INPUT_VERSION': '0.6.0', 'INPUT_BUILD': '36',
                   'INPUT_COMMIT': 'b' * 40, 'RUN_COMMIT': 'b' * 40}
            env.update(overrides)
            return subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', body], cwd=tmp,
                                  env=env, text=True, capture_output=True)

    def test_input_validation(self):
        self.assertEqual(self._preflight().returncode, 0)
        refusals = {
            'Transfer recipient certificate is not configured.': {'TRANSFER_RECIPIENT_SHA256': 'PENDING_OWNER_CERTIFICATE'},
            'Version is malformed.': {'INPUT_VERSION': '0.6.0; echo injected'},
            'Version does not match pubspec.yaml.': {'INPUT_VERSION': '0.7.0'},
            'Build number is malformed.': {'INPUT_BUILD': '36 || true'},
            'Build number is malformed. (leading zero)': {'INPUT_BUILD': '036'},
            'Reviewed commit does not match this run.': {'INPUT_COMMIT': 'c' * 40},
        }
        for message, change in refusals.items():
            with self.subTest(message):
                result = self._preflight(**change)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message.split(' (')[0], result.stdout)
                self.assertNotIn('injected', result.stdout + result.stderr)

    def test_logged_openssl_version_is_shape_checked(self):
        body = script('sign', 'Check Apple signing tools')
        self.assertIn("grep -qE '^OpenSSL 3[.]'", body)
        self.assertIn('Hosted-image OpenSSL $version selected.', body)
        self.assertNotIn('secrets.', step('sign', 'Check Apple signing tools'))

    def test_profile_is_authenticated_before_its_fields_are_used(self):
        body = script('sign', 'Import the distribution identity and check the profile')
        self.assertNotIn('security cms', WORKFLOW_TEXT)
        verify = body.index('tools/ios_profile.py verify-cms "$d/profile.mobileprovision"')
        self.assertLess(body.index('/System/Library/Keychains/SystemRootCertificates.keychain'), verify)
        self.assertLess(verify, body.index('tools/ios_profile.py validate "$d/profile.plist"'))
        self.assertLess(verify, body.index('security import'))
        signing = script('sign', 'Sign nested code, then the app')
        self.assertLess(signing.index('cmp -s "$d/profile.mobileprovision" "$app/embedded.mobileprovision"'),
                        signing.index('check-signed "$d/signed-entitlements.plist" "$d/profile.plist"'))

    def test_apple_tools_checked_before_any_secret_step(self):
        names = list(steps('sign'))
        tools_step = names.index('Check Apple signing tools')
        self.assertIn('python3 tools/ios_tools_check.py --xcode-version 26.2', script('sign', 'Check Apple signing tools'))
        self.assertIn('DEVELOPER_DIR: /Applications/Xcode_26.2.app/Contents/Developer', JOBS['sign'])
        for index, name in enumerate(names):
            if 'secrets.' in step('sign', name):
                self.assertLess(tools_step, index, name)

    def test_source_rechecked_before_secret_use_and_upload(self):
        names = list(steps('sign'))
        self.assertLess(names.index('Recheck reviewed source after approval'), names.index('Decrypt the bundle with the environment key'))
        for name in ('Import the distribution identity and check the profile', 'Upload to App Store Connect'):
            body = script('sign', name)
            self.assertLess(body.index('ios_workflow_context.py'), body.index("printf '%s'"))
        self.assertEqual(WORKFLOW_TEXT.count('ref: ${{ github.sha }}'), 3)

    def test_account_metadata_never_uses_unmasked_variables_or_job_exports(self):
        self.assertNotIn('vars.', JOBS['sign'])
        self.assertNotIn('GITHUB_ENV', JOBS['sign'])
        self.assertNotIn('decision I10', WORKFLOW_TEXT)
        self.assertNotRegex(WORKFLOW_TEXT, r'https://(?:chatgpt|claude)[.]')

    def test_secret_prefixes_remove_values_before_child_processes(self):
        cases = {
            'Decrypt the bundle with the environment key': ('cms=', ['TESTFLIGHT_TRANSFER_KEY', 'transfer_key']),
            'Import the distribution identity and check the profile': ('python3 tools/ios_workflow_context.py', ['P12_BASE64', 'P12_PASSWORD', 'PROFILE_BASE64', 'APPLE_TEAM_ID', 'p12_data', 'p12_password', 'profile_data', 'team_id', 'kcpass']),
            'Sign nested code, then the app': ('fail_signing()', ['APPLE_TEAM_ID', 'team_id']),
            'Upload to App Store Connect': ('python3 tools/ios_workflow_context.py', ['ASC_KEY_BASE64', 'ASC_KEY_ID', 'ASC_ISSUER_ID', 'asc_key', 'asc_id', 'asc_issuer']),
        }
        for name, (marker, variables) in cases.items():
            with self.subTest(step=name):
                prefix = script('sign', name).split(marker, 1)[0]
                probe = 'import os; print("inherited=" + str(any(k in os.environ for k in ' + repr(variables) + ')))'
                env = {**os.environ, **dict.fromkeys(variables, "SYNTHETIC_SECRET'CANARY")}
                result = subprocess.run(['bash', '-x', '-a', '-e', '-c', prefix + shlex.quote(sys.executable) + ' -c ' + shlex.quote(probe)], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, 'inherited=False\n')
                self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
                self.assertNotIn('CANARY', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
