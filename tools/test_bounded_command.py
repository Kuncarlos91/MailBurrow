import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bounded_command import run, TIMED_OUT, UNAVAILABLE


@unittest.skipUnless(os.name == 'posix', 'POSIX runner process groups required')
class BoundedCommandTests(unittest.TestCase):
    def test_success_and_failure(self):
        self.assertEqual(run([sys.executable, '-c', 'pass']), 0)
        self.assertEqual(run([sys.executable, '-c', 'raise SystemExit(7)']), 1)

    def test_command_cannot_cancel_supervisor_timer(self):
        start = time.monotonic()
        code = run([sys.executable, '-c',
                    'import signal,time; signal.alarm(0); time.sleep(4)'], .15, .1)
        self.assertEqual(code, TIMED_OUT)
        self.assertLess(time.monotonic() - start, 3)

    def test_command_ignoring_term_is_still_stopped(self):
        code = run([sys.executable, '-c',
                    'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(4)'],
                   .2, .1)
        self.assertEqual(code, TIMED_OUT)

    def test_timeout_also_stops_descendants(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / 'descendant-survived'
            child = f'import time; from pathlib import Path; time.sleep(.8); Path({str(marker)!r}).touch()'
            parent = f'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",{child!r}]); time.sleep(4)'
            self.assertEqual(run([sys.executable, '-c', parent], .2, .1), TIMED_OUT)
            time.sleep(.8)
            self.assertFalse(marker.exists())

    def test_zombie_leader_group_refusal_falls_back_to_members(self):
        # macOS returns EPERM from killpg when the leader is an unreaped zombie;
        # simulate that on any POSIX host and check descendants still stop.
        real_killpg = os.killpg
        calls = []

        def refusing_killpg(pgid, signum):
            calls.append(signum)
            if len(calls) > 1:
                raise PermissionError('synthetic zombie-leader refusal')
            real_killpg(pgid, signum)

        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / 'descendant-survived'
            child = f'import signal,time; from pathlib import Path; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(.8); Path({str(marker)!r}).touch()'
            parent = f'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",{child!r}]); time.sleep(4)'
            with patch('bounded_command.os.killpg', refusing_killpg):
                self.assertEqual(run([sys.executable, '-c', parent], .3, .1), TIMED_OUT)
            time.sleep(1)
            self.assertFalse(marker.exists())
        self.assertGreaterEqual(len(calls), 2)

    def test_output_and_errors_are_withheld(self):
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.assertEqual(run([sys.executable, '-c',
                'import sys; print("SYNTHETIC_COMMAND_CANARY"); print("SYNTHETIC_COMMAND_CANARY",file=sys.stderr)']), 0)
            self.assertEqual(run(['/missing/SYNTHETIC_COMMAND_CANARY']), UNAVAILABLE)
        self.assertEqual(output.getvalue() + error.getvalue(), '')

    def test_invalid_deadline_or_empty_command_is_refused(self):
        for seconds in (0, -1, 61, float('nan'), float('inf')):
            self.assertEqual(run([sys.executable], seconds), UNAVAILABLE)
        self.assertEqual(run([]), UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
