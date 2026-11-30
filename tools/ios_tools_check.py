#!/usr/bin/env python3
"""Check the Apple tools the iOS TestFlight signing job relies on.

Run on the signing runner before any secret is read. It refuses unless:
- ``DEVELOPER_DIR`` is the expected ``/Applications/Xcode_<version>.app``
  developer directory and ``xcodebuild -version`` reports that version;
- each system tool the job calls resolves on ``PATH`` to ``/usr/bin`` and
  carries a valid Apple code signature (``codesign -R "anchor apple"``);
- ``xcrun --find altool`` resolves inside that exact Xcode app bundle and is
  Apple-signed. Xcode can keep it in shared frameworks outside Developer.
Output is fixed text only. This confirms the hosted image's tools are Apple's
own; it does not prove Apple accepts the resulting IPA.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SYSTEM_TOOLS = ("codesign", "security", "ditto", "zip", "file", "find", "xcrun", "xcodebuild")
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}")


class ToolError(Exception):
    """A fixed, non-sensitive refusal reason."""


def _run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def _apple_signed(path: str) -> bool:
    result = _run(["/usr/bin/codesign", "--verify", "--strict", "-R=anchor apple", path])
    return result.returncode == 0


def check(version: str, *, environ: dict | None = None, apple_signed=_apple_signed, run=_run,
          which=shutil.which) -> None:
    environ = os.environ if environ is None else environ
    if not VERSION_RE.fullmatch(version):
        raise ToolError("expected Xcode version malformed")
    xcode = Path(f"/Applications/Xcode_{version}.app")
    developer = xcode / "Contents" / "Developer"
    if environ.get("DEVELOPER_DIR") != str(developer):
        raise ToolError("DEVELOPER_DIR is not the expected Xcode")
    if not developer.is_dir() or developer.resolve() != developer:
        raise ToolError("expected Xcode is not installed")
    for tool in SYSTEM_TOOLS:
        expected = f"/usr/bin/{tool}"
        if which(tool) != expected:
            raise ToolError(f"{tool} does not resolve to {expected}")
        if not apple_signed(expected):
            raise ToolError(f"{tool} is not Apple-signed")
    reported = run(["/usr/bin/xcodebuild", "-version"])
    first = reported.stdout.splitlines()[0].strip() if reported.returncode == 0 and reported.stdout else ""
    if first != f"Xcode {version}":
        raise ToolError("Xcode version differs")
    found = run(["/usr/bin/xcrun", "--find", "altool"])
    altool = Path(found.stdout.strip()) if found.returncode == 0 else None
    if altool is None or not altool.is_absolute() or xcode not in altool.resolve().parents:
        raise ToolError("altool is not inside the expected Xcode")
    if not apple_signed(str(altool.resolve())):
        raise ToolError("altool is not Apple-signed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xcode-version", required=True)
    args = parser.parse_args(argv)
    try:
        check(args.xcode_version)
    except (ToolError, OSError, subprocess.SubprocessError, IndexError) as error:
        reason = error if isinstance(error, ToolError) else "tool check failed"
        print(f"Refused: {reason}.")
        return 1
    print(f"Apple tools checked: Xcode {args.xcode_version}, system tools and altool are Apple-signed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
