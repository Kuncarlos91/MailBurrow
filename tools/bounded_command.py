"""Supervise a cleanup command with a deadline; never emit command output."""
import argparse
import math
import os
import signal
import subprocess
import sys
import time

TIMED_OUT = 124
UNAVAILABLE = 125


def _group_members(pgid):
    try:
        result = subprocess.run(['pgrep', '-g', str(pgid)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode not in (0, 1):
        return None
    members = []
    for row in result.stdout.split():
        if row.isdigit():
            members.append(int(row))
    return members


def _signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
        return
    except ProcessLookupError:
        return
    except PermissionError:
        # macOS refuses killpg once the group leader is an unreaped zombie,
        # even while descendants are alive. Signal the members one by one.
        pass
    members = _group_members(process.pid)
    if members is None:
        raise PermissionError('process group members unavailable')
    for pid in members:
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass
        except PermissionError:
            if pid != process.pid:
                raise


def run(command, seconds=20, grace=2):
    if os.name != 'posix' or not command or not math.isfinite(seconds) or not 0 < seconds <= 60:
        return UNAVAILABLE
    try:
        process = subprocess.Popen(command, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return UNAVAILABLE
    try:
        code = process.wait(timeout=seconds)
        return code if code in (0, TIMED_OUT) else 1
    except subprocess.TimeoutExpired:
        # The timer lives in this supervisor, so the command cannot cancel it.
        # Run the supervisor with the same privilege as its child command.
        try:
            _signal_group(process, signal.SIGTERM)
            # Keep the group leader unreaped until the final signal, avoiding
            # PID reuse while also allowing descendants a short grace period.
            time.sleep(grace)
            # Also stop descendants if the parent exited after SIGTERM.
            _signal_group(process, signal.SIGKILL)
            process.wait(timeout=grace)
        except (OSError, subprocess.TimeoutExpired):
            return UNAVAILABLE
        return TIMED_OUT


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=20)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    options = parser.parse_args(args)
    command = options.command
    if command[:1] == ['--']:
        command = command[1:]
    return run(command, options.seconds)


if __name__ == '__main__':
    sys.exit(main())
