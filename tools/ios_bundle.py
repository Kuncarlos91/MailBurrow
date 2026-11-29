#!/usr/bin/env python3
"""Safe handling of an unsigned iOS app bundle between build and signing.

Used by the iOS signing feasibility workflow. ``extract`` unpacks a zipped
``Runner.app`` with strict path, type and size limits; ``plan`` checks the
extracted bundle and writes the nested-code signing order (deepest first,
app last). Output is fixed text with counts and public bundle metadata only.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import stat
import sys
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from xml.parsers.expat import ExpatError

MAX_FILES = 5000
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_DEPTH = 16
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_INFO_BYTES = 1024 * 1024
APP_NAME = "Runner.app"
EXPECTED_BUNDLE_ID = "com.kuncarlos91.mailburrow"
CODE_DIR_SUFFIXES = (".framework", ".appex", ".dylib")


class BundleError(Exception):
    """A fixed, non-sensitive reason the bundle was refused."""


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp")
               for char in value)


def _path_key(value: str) -> str:
    return unicodedata.normalize("NFD", value).casefold()


def _check_member(info: zipfile.ZipInfo, seen: set[str],
                  aliases: dict[str, str]) -> PurePosixPath:
    name = info.filename
    # ZipInfo truncates its filename at NUL; inspect the original too.
    if info.orig_filename != name or _has_control(name) or "\\" in name or name.startswith("/"):
        raise BundleError("unsafe path")
    path = PurePosixPath(name)
    if "//" in name or any(part in (".", "..") for part in name.rstrip("/").split("/")):
        raise BundleError("unsafe path")
    if not path.parts or path.parts[0] != APP_NAME:
        raise BundleError("unexpected top-level entry")
    if len(path.parts) > MAX_DEPTH:
        raise BundleError("too deeply nested")
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise BundleError("links or special files are not allowed")
    if mode and stat.S_ISDIR(mode) != info.is_dir():
        raise BundleError("inconsistent entry type")
    # APFS can alias canonically equivalent names. Check every ancestor,
    # including implicit directories, before any bytes are extracted.
    for end in range(1, len(path.parts) + 1):
        prefix = "/".join(path.parts[:end])
        key = _path_key(prefix)
        if key in aliases and aliases[key] != prefix:
            raise BundleError("ambiguous path")
        aliases[key] = prefix
    key = _path_key(name.rstrip("/"))
    if key in seen:
        raise BundleError("duplicate entry")
    seen.add(key)
    return path


def safe_extract(archive: Path, destination: Path, *, max_files: int = MAX_FILES,
                 max_total_bytes: int = MAX_TOTAL_BYTES) -> Path:
    """Extract ``Runner.app`` from ``archive`` into an empty ``destination``."""
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise BundleError("archive size over limit")
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise BundleError("destination is not empty")
    root = destination.resolve()
    seen: set[str] = set()
    aliases: dict[str, str] = {}
    total = 0
    with zipfile.ZipFile(archive) as zf:
        members = zf.infolist()
        if len(members) > max_files:
            raise BundleError("too many entries")
        for info in members:
            _check_member(info, seen, aliases)
            total += info.file_size
            if total > max_total_bytes:
                raise BundleError("expanded size over limit")
        for info in members:
            target = (destination / info.filename).resolve()
            if root not in target.parents and target != root:
                raise BundleError("unsafe path")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with zf.open(info) as src, open(target, "wb") as dst:
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > info.file_size:
                        raise BundleError("entry larger than declared")
                    dst.write(chunk)
            mode = (info.external_attr >> 16) & 0o777
            os.chmod(target, 0o755 if mode & 0o111 else 0o644)
    app = destination / APP_NAME
    if not app.is_dir():
        raise BundleError("no app bundle")
    return app


def _code_dirs(app: Path) -> list[Path]:
    found = []
    for path in app.rglob("*"):
        if _has_control(str(path)):
            raise BundleError("unsafe path")
        if path.is_symlink():
            raise BundleError("links or special files are not allowed")
        if path.name.endswith(CODE_DIR_SUFFIXES) and path != app:
            found.append(path)
    # Deepest first, so nested code is signed before what contains it.
    return sorted(found, key=lambda p: (-len(p.relative_to(app).parts), str(p)))


def signing_plan(app: Path, *, version: str | None = None, build_number: str | None = None) -> tuple[list[Path], dict]:
    """Return (nested code in signing order, public summary)."""
    if _has_control(str(app)):
        raise BundleError("unsafe path")
    info_path = app / "Info.plist"
    if not info_path.is_file():
        raise BundleError("missing Info.plist")
    with open(info_path, "rb") as handle:
        data = handle.read(MAX_INFO_BYTES + 1)
    if len(data) > MAX_INFO_BYTES:
        raise BundleError("Info.plist size over limit")
    try:
        info = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, TypeError, OverflowError,
            RecursionError, ExpatError):
        raise BundleError("invalid Info.plist") from None
    if not isinstance(info, dict):
        raise BundleError("invalid Info.plist")
    if info.get("CFBundleIdentifier") != EXPECTED_BUNDLE_ID:
        raise BundleError("unexpected bundle identifier")
    if version is not None and info.get("CFBundleShortVersionString") != version:
        raise BundleError("unexpected version")
    app_version = info.get("CFBundleShortVersionString")
    build = info.get("CFBundleVersion")
    if (not isinstance(app_version, str) or len(app_version) > 32
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", app_version)):
        raise BundleError("invalid version")
    if not isinstance(build, str) or not re.fullmatch(r"[1-9][0-9]{0,7}", build):
        raise BundleError("invalid build number")
    if build_number is not None and build != build_number:
        raise BundleError("unexpected build number")
    if (app / "embedded.mobileprovision").exists():
        raise BundleError("bundle already contains a profile")
    nested = _code_dirs(app)
    summary = {
        "bundle_id": info.get("CFBundleIdentifier"),
        "version": info.get("CFBundleShortVersionString"),
        "build": info.get("CFBundleVersion"),
        "nested_code": len(nested),
        "app_signed": (app / "_CodeSignature").exists(),
        "nested_already_signed": sum((p / "_CodeSignature").exists() for p in nested if p.is_dir()),
    }
    return nested, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ext = sub.add_parser("extract")
    ext.add_argument("archive", type=Path)
    ext.add_argument("destination", type=Path)
    plan = sub.add_parser("plan")
    plan.add_argument("app", type=Path)
    plan.add_argument("order_file", type=Path)
    plan.add_argument("--version")
    plan.add_argument("--build-number")
    args = parser.parse_args(argv)
    try:
        if args.command == "extract":
            safe_extract(args.archive, args.destination)
            print("Bundle extracted within limits.")
        else:
            nested, summary = signing_plan(args.app, version=args.version, build_number=args.build_number)
            args.order_file.write_text("".join(f"{p}\n" for p in nested))
            for key, value in summary.items():
                print(f"{key}: {value}")
    except BundleError as error:
        print(f"Refused: {error}.")
        return 1
    except (OSError, zipfile.BadZipFile, ValueError, TypeError, OverflowError,
            RuntimeError, RecursionError):
        # Filesystem/ZIP/parser exception messages can contain artifact data.
        print("Refused: bundle processing failed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
