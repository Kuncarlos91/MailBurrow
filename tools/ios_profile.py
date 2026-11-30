#!/usr/bin/env python3
"""Authenticate provisioning profiles and derive signing entitlements.

Used by the iOS TestFlight workflow's signing job. ``verify-cms`` checks the
profile's CMS signature with OpenSSL 3 against Apple Root CA only (selected
from a PEM bundle by its pinned SHA-256 fingerprint, with every default trust
store disabled) and requires the single signer to be Apple's profile-signing
certificate, issued by Apple iPhone Certification Authority. Only then does
it write the signed plist. ``validate`` reads that plist, refuses anything but
an unexpired App Store profile for this app and team, and writes the profile
UUID, its single developer certificate and the entitlements to sign with.
``check-signed`` compares a signed app's entitlements with its embedded
profile. Output is fixed text only; team, UUID and certificate values are
never printed.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime
import hashlib
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BUNDLE_ID = "com.kuncarlos91.mailburrow"
TEAM_RE = re.compile(r"[A-Z0-9]{10}")
UUID_RE = re.compile(r"[A-Fa-f0-9]{8}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12}")
MAX_PLIST_BYTES = 256 * 1024
MAX_PROFILE_BYTES = 1024 * 1024
MAX_ROOTS_BYTES = 1024 * 1024

# Apple Root CA (C=US, O=Apple Inc., OU=Apple Certification Authority),
# as published at apple.com/certificateauthority: SHA-256 of the DER form.
APPLE_ROOT_SHA256 = "b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024"
PROFILE_SIGNER = "C=US,O=Apple Inc.,CN=Apple iPhone OS Provisioning Profile Signing"
PROFILE_SIGNER_ISSUER = "C=US,O=Apple Inc.,OU=Certification Authority,CN=Apple iPhone Certification Authority"
PEM_CERT = re.compile(rb"-----BEGIN CERTIFICATE-----\r?\n([A-Za-z0-9+/=\r\n]+?)-----END CERTIFICATE-----")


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


def _read_limited(path: Path, limit: int, reason: str) -> bytes:
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ProfileError(reason)
    return data


def select_root(bundle: bytes, fingerprint: str) -> bytes:
    """Return the PEM certificate in ``bundle`` whose DER SHA-256 is ``fingerprint``."""
    for match in PEM_CERT.finditer(bundle):
        try:
            der = base64.b64decode(re.sub(rb"\s", b"", match[1]), validate=True)
        except (binascii.Error, ValueError):
            continue
        if hashlib.sha256(der).hexdigest() == fingerprint:
            body = base64.encodebytes(der).replace(b"\n", b"")
            lines = b"\n".join(body[i:i + 64] for i in range(0, len(body), 64))
            return b"-----BEGIN CERTIFICATE-----\n" + lines + b"\n-----END CERTIFICATE-----\n"
    raise ProfileError("Apple root certificate not available")


def _name(openssl: str, cert: Path, field: str) -> str:
    result = subprocess.run([openssl, "x509", "-in", str(cert), "-noout", f"-{field}", "-nameopt", "RFC2253"],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    prefix = f"{field}=".encode()
    if result.returncode != 0 or not result.stdout.startswith(prefix):
        raise ProfileError("profile signer unreadable")
    return result.stdout[len(prefix):].strip().decode("utf-8", "replace")


def verify_cms(profile: Path, roots: Path, out: Path, *, openssl: str,
               root_sha256: str | None = None, signer: str | None = None,
               issuer: str | None = None) -> None:
    """Write the profile's plist to ``out`` only if Apple's profile signer signed it."""
    root_sha256 = root_sha256 or APPLE_ROOT_SHA256
    signer = signer or PROFILE_SIGNER
    issuer = issuer or PROFILE_SIGNER_ISSUER
    try:
        out.unlink()
    except FileNotFoundError:
        pass
    if not _read_limited(profile, MAX_PROFILE_BYTES, "profile too large"):
        raise ProfileError("profile data unavailable")
    root_pem = select_root(_read_limited(roots, MAX_ROOTS_BYTES, "root bundle too large"), root_sha256)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        root_file, signer_file, content = work / "root.pem", work / "signer.pem", work / "profile.plist"
        root_file.write_bytes(root_pem)
        result = subprocess.run(
            [openssl, "cms", "-verify", "-binary", "-inform", "DER", "-in", str(profile),
             "-CAfile", str(root_file), "-no-CApath", "-no-CAstore", "-purpose", "any",
             "-signer", str(signer_file), "-out", str(content)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            env={**os.environ, "OPENSSL_CONF": os.devnull})
        if result.returncode != 0 or not content.is_file() or not signer_file.is_file():
            raise ProfileError("profile signature is not from Apple")
        if len(PEM_CERT.findall(signer_file.read_bytes())) != 1:
            raise ProfileError("profile must have exactly one signer")
        if _name(openssl, signer_file, "subject") != signer or _name(openssl, signer_file, "issuer") != issuer:
            raise ProfileError("profile was not signed by Apple profile signing")
        data = _read_limited(content, MAX_PLIST_BYTES, "profile data too large")
        out.write_bytes(data)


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
    cms = sub.add_parser("verify-cms")
    cms.add_argument("profile", type=Path)
    cms.add_argument("roots_pem", type=Path)
    cms.add_argument("out_plist", type=Path)
    cms.add_argument("--openssl", required=True)
    chk = sub.add_parser("check-signed")
    chk.add_argument("entitlements_plist", type=Path)
    chk.add_argument("embedded_profile_plist", type=Path)
    chk.add_argument("--team", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "verify-cms":
            verify_cms(args.profile, args.roots_pem, args.out_plist, openssl=args.openssl)
            print("Profile signature verified: Apple Root CA, Apple profile signing.")
        elif args.command == "validate":
            profile = _load(args.profile_plist)
            entitlements = derive_entitlements(profile, args.team)
            out = args.out_dir
            out.mkdir(mode=0o700, parents=True, exist_ok=True)
            (out / "profile-uuid").write_text(profile["UUID"] + "\n")
            cert = profile["DeveloperCertificates"][0]
            # macOS names signing identities by the certificate's SHA-1 fingerprint
            # (security find-identity, codesign -s). It selects the identity the
            # authenticated profile lists; it is not a security digest.
            fingerprint = hashlib.new("sha1", cert, usedforsecurity=False).hexdigest().upper()
            (out / "profile-cert-sha1").write_text(fingerprint + "\n")
            (out / "entitlements.plist").write_bytes(plistlib.dumps(entitlements))
            print("Profile fields checked.")
        else:
            check_signed(_load(args.entitlements_plist), _load(args.embedded_profile_plist), args.team)
            print("Signed entitlements match the embedded profile.")
    except (ProfileError, OSError, subprocess.SubprocessError) as error:
        reason = error if isinstance(error, ProfileError) else "profile data unavailable"
        print(f"Refused: {reason}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
