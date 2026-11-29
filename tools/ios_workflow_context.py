#!/usr/bin/env python3
"""Refuse signing if the reviewed checkout is no longer the main tip."""
import argparse
import re
import subprocess

REPOSITORY = "https://github.com/Kuncarlos91/MailBurrow.git"
REF = "refs/heads/main"


def current_source(expected: str) -> bool:
    if not re.fullmatch(r"[a-f0-9]{40}", expected):
        return False
    try:
        def git(*args):
            return subprocess.run(["git", *args], check=True, capture_output=True,
                                  text=True, timeout=20).stdout.strip()
        return (git("rev-parse", "HEAD") == expected and
                git("ls-remote", "--exit-code", REPOSITORY, REF) == f"{expected}\t{REF}")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit")
    args = parser.parse_args(argv)
    if not current_source(args.commit):
        print("Reviewed source is no longer current or could not be verified.")
        return 1
    print("Reviewed source is current.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
