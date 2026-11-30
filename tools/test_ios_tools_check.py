import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import ios_tools_check
from ios_tools_check import SYSTEM_TOOLS, ToolError, check

VERSION = '26.2'
DEV = f'/Applications/Xcode_{VERSION}.app/Contents/Developer'
XCODE = str(Path(DEV).parent.parent)
SHARED_ALTOOL = f'{XCODE}/Contents/SharedFrameworks/ContentDelivery.framework/Support/altool'


def fake_run(version_line=f'Xcode {VERSION}', altool=SHARED_ALTOOL):
    def run(args, timeout=60):
        out = {'-version': version_line + '\nBuild version 17C52\n', '--find': altool + '\n'}[args[1]]
        return subprocess.CompletedProcess(args, 0, out, '')
    return run


class CheckTest(unittest.TestCase):
    def check(self, **overrides):
        options = dict(environ={'DEVELOPER_DIR': DEV}, apple_signed=lambda p: True, run=fake_run(),
                       which=lambda t: f'/usr/bin/{t}')
        options.update(overrides)
        with mock.patch.object(Path, 'is_dir', return_value=True), \
                mock.patch.object(Path, 'resolve', lambda self: self):
            check(VERSION, **options)

    def refusal(self, **overrides):
        with self.assertRaises(ToolError) as caught:
            self.check(**overrides)
        return str(caught.exception)

    def test_expected_tools_pass(self):
        self.check()

    def test_altool_can_live_outside_developer_in_selected_xcode(self):
        for path in (SHARED_ALTOOL, f'{DEV}/usr/bin/altool'):
            with self.subTest(path=path):
                self.check(run=fake_run(altool=path))

    def test_altool_outside_exact_app_bundle_is_refused(self):
        for path in ('/Applications/Xcode_26.1.app/Contents/SharedFrameworks/altool',
                     f'{XCODE}.other/Contents/SharedFrameworks/altool',
                     '/usr/local/bin/altool', 'relative/altool'):
            with self.subTest(path=path):
                self.assertEqual(self.refusal(run=fake_run(altool=path)),
                                 'altool is not inside the expected Xcode')

    def test_altool_symlink_cannot_escape_selected_app(self):
        def resolve(path, *args, **kwargs):
            if str(path) == SHARED_ALTOOL:
                return Path('/tmp/untrusted/altool')
            return path
        with mock.patch.object(Path, 'is_dir', return_value=True), \
                mock.patch.object(Path, 'resolve', resolve):
            with self.assertRaisesRegex(ToolError, 'altool is not inside the expected Xcode'):
                check(VERSION, environ={'DEVELOPER_DIR': DEV}, apple_signed=lambda p: True,
                      run=fake_run(), which=lambda t: f'/usr/bin/{t}')

    def test_refusals(self):
        self.assertEqual(self.refusal(environ={}), 'DEVELOPER_DIR is not the expected Xcode')
        self.assertEqual(self.refusal(environ={'DEVELOPER_DIR': '/Applications/Xcode.app/Contents/Developer'}),
                         'DEVELOPER_DIR is not the expected Xcode')
        self.assertEqual(self.refusal(which=lambda t: f'/opt/homebrew/bin/{t}' if t == 'zip' else f'/usr/bin/{t}'),
                         'zip does not resolve to /usr/bin/zip')
        self.assertEqual(self.refusal(apple_signed=lambda p: p != '/usr/bin/codesign'), 'codesign is not Apple-signed')
        self.assertEqual(self.refusal(run=fake_run(version_line='Xcode 26.1')), 'Xcode version differs')
        self.assertEqual(self.refusal(run=fake_run(altool='/tmp/altool')), 'altool is not inside the expected Xcode')
        self.assertEqual(self.refusal(apple_signed=lambda p: not p.endswith('altool')), 'altool is not Apple-signed')

    def test_malformed_version_and_missing_xcode(self):
        with self.assertRaises(ToolError):
            check('26.2; true', environ={'DEVELOPER_DIR': DEV})
        with mock.patch.object(Path, 'is_dir', return_value=False):
            with self.assertRaises(ToolError) as caught:
                check(VERSION, environ={'DEVELOPER_DIR': DEV})
        self.assertEqual(str(caught.exception), 'expected Xcode is not installed')

    def test_cli_output_is_fixed(self):
        out = io.StringIO()
        with mock.patch.object(ios_tools_check, 'check', side_effect=ToolError('Xcode version differs')), \
                contextlib.redirect_stdout(out):
            self.assertEqual(ios_tools_check.main(['--xcode-version', VERSION]), 1)
        self.assertEqual(out.getvalue(), 'Refused: Xcode version differs.\n')

    def test_tools_cover_every_system_command_in_the_signing_job(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/ios-testflight.yml').read_text()
        sign = workflow.split('\n  sign:\n', 1)[1].split('\n  upload:\n', 1)[0] if '\n  upload:\n' in workflow \
            else workflow.split('\n  sign:\n', 1)[1]
        for tool in ('codesign', 'security', 'ditto', 'zip', 'xcrun'):
            if tool in sign:
                self.assertIn(tool, SYSTEM_TOOLS)

    @unittest.skipUnless(sys.platform == 'darwin' and Path(DEV).is_dir(), 'macOS runner with Xcode 26.2 only')
    def test_real_runner_tools(self):
        check(VERSION, environ={'DEVELOPER_DIR': DEV})


if __name__ == '__main__':
    unittest.main()
