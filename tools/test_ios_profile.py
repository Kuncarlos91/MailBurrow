import datetime
import io
import contextlib
import plistlib
import tempfile
import unittest
from pathlib import Path

from ios_profile import ProfileError, check_signed, derive_entitlements, main

TEAM = "ABCDE12345"
APP = f"{TEAM}.com.kuncarlos91.mailburrow"
NOW = datetime.datetime(2026, 11, 29, tzinfo=datetime.timezone.utc)


def profile(**changes):
    value = {
        "TeamIdentifier": [TEAM],
        "UUID": "12345678-1234-1234-1234-123456789ABC",
        "ExpirationDate": datetime.datetime(2027, 6, 1),
        "DeveloperCertificates": [b"synthetic-certificate"],
        "Entitlements": {
            "application-identifier": APP,
            "com.apple.developer.team-identifier": TEAM,
            "get-task-allow": False,
            "keychain-access-groups": [f"{TEAM}.*", "com.apple.token"],
            "beta-reports-active": True,
            "aps-environment": "production",
        },
    }
    value.update(changes)
    return value


class DeriveTest(unittest.TestCase):
    def test_minimal_entitlements_from_valid_profile(self):
        ent = derive_entitlements(profile(), TEAM, now=NOW)
        self.assertEqual(ent, {
            "application-identifier": APP,
            "com.apple.developer.team-identifier": TEAM,
            "get-task-allow": False,
            "keychain-access-groups": [APP],
            "beta-reports-active": True,
        })
        self.assertNotIn("aps-environment", ent)

    def test_refusals(self):
        def ent(**e):
            base = profile()["Entitlements"]
            base.update(e)
            return base
        cases = {
            "team": profile(TeamIdentifier=["ZZZZZ99999"]),
            "app": profile(Entitlements=ent(**{"application-identifier": f"{TEAM}.other"})),
            "debug": profile(Entitlements=ent(**{"get-task-allow": True})),
            "devices": profile(ProvisionedDevices=["synthetic"]),
            "all devices": profile(ProvisionsAllDevices=True),
            "expired": profile(ExpirationDate=datetime.datetime(2026, 1, 1)),
            "two certs": profile(DeveloperCertificates=[b"a", b"b"]),
            "uuid": profile(UUID="not-a-uuid"),
            "no entitlements": profile(Entitlements="x"),
        }
        for label, value in cases.items():
            with self.subTest(label):
                with self.assertRaises(ProfileError):
                    derive_entitlements(value, TEAM, now=NOW)
        with self.assertRaises(ProfileError):
            derive_entitlements(profile(), "bad team", now=NOW)

    def test_optional_entitlements_follow_profile(self):
        e = profile()["Entitlements"]
        del e["keychain-access-groups"]
        e["beta-reports-active"] = False
        ent = derive_entitlements(profile(Entitlements=e), TEAM, now=NOW)
        self.assertNotIn("keychain-access-groups", ent)
        self.assertNotIn("beta-reports-active", ent)


class CheckSignedTest(unittest.TestCase):
    def test_accepts_derived(self):
        check_signed(derive_entitlements(profile(), TEAM, now=NOW), profile(), TEAM)

    def test_refuses_extra_or_wider(self):
        good = derive_entitlements(profile(), TEAM, now=NOW)
        for label, change in {
            "extra": {"aps-environment": "production"},
            "debug": {"get-task-allow": True},
            "group": {"keychain-access-groups": ["OTHER.group"]},
            "app": {"application-identifier": f"{TEAM}.other"},
        }.items():
            with self.subTest(label):
                with self.assertRaises(ProfileError):
                    check_signed({**good, **change}, profile(), TEAM)


class CliTest(unittest.TestCase):
    def test_validate_writes_outputs_without_printing_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "profile.plist"
            src.write_bytes(plistlib.dumps(profile(ExpirationDate=datetime.datetime(2099, 1, 1))))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["validate", str(src), str(root / "out"), "--team", TEAM]), 0)
            text = out.getvalue()
            for value in (TEAM, "12345678-1234", "synthetic-certificate"):
                self.assertNotIn(value, text)
            self.assertEqual((root / "out/profile-uuid").read_text().strip(), "12345678-1234-1234-1234-123456789ABC")
            self.assertRegex((root / "out/profile-cert-sha1").read_text().strip(), r"^[A-F0-9]{40}$")
            ent = plistlib.loads((root / "out/entitlements.plist").read_bytes())
            self.assertEqual(ent["application-identifier"], APP)

    def test_refusal_is_fixed_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "profile.plist"
            src.write_bytes(b"SYNTHETIC_PROFILE_CANARY not a plist")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["validate", str(src), str(root / "out"), "--team", TEAM]), 1)
            self.assertEqual(out.getvalue(), "Refused: profile data unreadable.\n")


if __name__ == "__main__":
    unittest.main()
