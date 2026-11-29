#!/usr/bin/env python3
"""Check decoded provisioning-profile fields and derive signing entitlements.

Used by the iOS TestFlight workflow's signing job. ``validate`` reads the
plist decoded from a profile (``security cms -D``), refuses anything but an
unexpired App Store profile for this app and team, and writes the profile
UUID, its single developer certificate and the entitlements to sign with.
``check-signed`` compares a signed app's entitlements with its embedded
profile. Output is fixed text only; team, UUID and certificate values are
never printed. This checks plist fields, not CMS authenticity or Apple trust.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import plistlib
import re
import sys
from pathlib import Path

BUNDLE_ID = "com.kuncarlos91.mailburrow"
TEAM_RE = re.compile(r"[A-Z0-9]{10}")
UUID_RE = re.compile(r"[A-Fa-f0-9]{8}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12}")
MAX_PLIST_BYTES = 256 * 1024


class ProfileError(Exception):
    """A fixed, non-sensitive refusal reason."""


def _load(path: Path) -> dict:
    with path.open("rb") as source:
        data = source.read(MAX_PLIST_BYTES + 1)
    if len(data) > MAX_PLIST_BYTES:
        raise ProfileError("profile data too large")
    try:
        value = plistlib.loads(data)
    except Exception as error:  # noqa: BLE001 - any parse failure is a refusal
        raise ProfileError("profile data unreadable") from error
    if not isinstance(value, dict):
        raise ProfileError("profile data unreadable")
    return value


def _group_allowed(group: str, allowed: list) -> bool:
    for pattern in allowed:
        if not isinstance(pattern, str):
            continue
        if group == pattern or (pattern.endswith("*") and group.startswith(pattern[:-1])):
            return True
    return False


def derive_entitlements(profile: dict, team: str, *, now: datetime.datetime | None = None) -> dict:
    """Check ``profile`` and return the entitlements to sign the app with."""
    if not isinstance(team, str) or not TEAM_RE.fullmatch(team):
        raise ProfileError("team identifier missing or malformed")
    if not isinstance(profile, dict):
        raise ProfileError("profile data unreadable")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    ent = profile.get("Entitlements")
    if not isinstance(ent, dict):
        raise ProfileError("profile has no entitlements")
    if profile.get("TeamIdentifier") != [team] or ent.get("com.apple.developer.team-identifier") != team:
        raise ProfileError("profile is for another team")
    app_id = f"{team}.{BUNDLE_ID}"
    if ent.get("application-identifier") != app_id:
        raise ProfileError("profile is for another app")
    if ent.get("get-task-allow") is not False:
        raise ProfileError("profile allows debugging")
    if "ProvisionedDevices" in profile or profile.get("ProvisionsAllDevices", False) is not False:
        raise ProfileError("profile is not an App Store profile")
    expiry = profile.get("ExpirationDate")
    if not isinstance(expiry, datetime.datetime):
        raise ProfileError("profile expiry missing")
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=datetime.timezone.utc)
    if expiry <= now:
        raise ProfileError("profile has expired")
    certs = profile.get("DeveloperCertificates")
    if not isinstance(certs, list) or len(certs) != 1 or not isinstance(certs[0], bytes) or not certs[0]:
        raise ProfileError("profile must contain exactly one certificate")
    if not isinstance(profile.get("UUID"), str) or not UUID_RE.fullmatch(profile["UUID"]):
        raise ProfileError("profile identifier malformed")

    signed = {
        "application-identifier": app_id,
        "com.apple.developer.team-identifier": team,
        "get-task-allow": False,
    }
    groups = ent.get("keychain-access-groups", [])
    if not isinstance(groups, list) or any(not isinstance(g, str) or not g for g in groups):
        raise ProfileError("profile keychain groups malformed")
    if "beta-reports-active" in ent and type(ent["beta-reports-active"]) is not bool:
        raise ProfileError("profile beta reporting malformed")
    if _group_allowed(app_id, groups):
        signed["keychain-access-groups"] = [app_id]
    if ent.get("beta-reports-active") is True:
        signed["beta-reports-active"] = True
    return signed


def check_signed(signed: dict, embedded: dict, team: str) -> None:
    """Recheck embedded fields and require exactly the minimal entitlements."""
    expected = derive_entitlements(embedded, team)
    if not isinstance(signed, dict) or set(signed) != set(expected):
        raise ProfileError("signed entitlements differ from profile")
    for key, value in expected.items():
        # Python considers False == 0; signed plist types must also match.
        if type(signed[key]) is not type(value) or signed[key] != value:
            raise ProfileError("signed entitlements differ from profile")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    val = sub.add_parser("validate")
    val.add_argument("profile_plist", type=Path)
    val.add_argument("out_dir", type=Path)
    val.add_argument("--team", required=True)
    chk = sub.add_parser("check-signed")
    chk.add_argument("entitlements_plist", type=Path)
    chk.add_argument("embedded_profile_plist", type=Path)
    chk.add_argument("--team", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            profile = _load(args.profile_plist)
            entitlements = derive_entitlements(profile, args.team)
            out = args.out_dir
            out.mkdir(mode=0o700, parents=True, exist_ok=True)
            (out / "profile-uuid").write_text(profile["UUID"] + "\n")
            cert = profile["DeveloperCertificates"][0]
            (out / "profile-cert-sha1").write_text(hashlib.sha1(cert).hexdigest().upper() + "\n")
            (out / "entitlements.plist").write_bytes(plistlib.dumps(entitlements))
            print("Decoded profile fields checked; CMS authenticity is not established.")
        else:
            check_signed(_load(args.entitlements_plist), _load(args.embedded_profile_plist), args.team)
            print("Signed entitlements match the embedded profile.")
    except (ProfileError, OSError) as error:
        reason = error if isinstance(error, ProfileError) else "profile data unavailable"
        print(f"Refused: {reason}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
