import plistlib
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from ios_bundle import BundleError, main, safe_extract, signing_plan

INFO = plistlib.dumps({
    "CFBundleIdentifier": "com.kuncarlos91.mailburrow",
    "CFBundleShortVersionString": "0.6.0",
    "CFBundleVersion": "1",
})


def _zip(path: Path, entries: list[tuple[str, bytes, int]]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return path


def _good_entries():
    reg = stat.S_IFREG | 0o644
    exe = stat.S_IFREG | 0o755
    return [
        ("Runner.app/Info.plist", INFO, reg),
        ("Runner.app/Runner", b"\xcf\xfa\xed\xfe", exe),
        ("Runner.app/Frameworks/App.framework/App", b"\xcf\xfa\xed\xfe", exe),
        ("Runner.app/Frameworks/App.framework/Info.plist", b"x", reg),
        ("Runner.app/Frameworks/Flutter.framework/Flutter", b"\xcf\xfa\xed\xfe", exe),
    ]


class SafeExtractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_extracts_and_keeps_exec_bit(self):
        archive = _zip(self.tmp / "a.zip", _good_entries())
        app = safe_extract(archive, self.tmp / "out")
        self.assertTrue((app / "Runner").stat().st_mode & 0o100)
        self.assertFalse((app / "Info.plist").stat().st_mode & 0o100)

    def test_refuses_unsafe_entries(self):
        reg = stat.S_IFREG | 0o644
        cases = {
            "traversal": ("Runner.app/../evil", b"x", reg),
            "absolute": ("/Runner.app/x", b"x", reg),
            "backslash": ("Runner.app\\x", b"x", reg),
            "dot": ("Runner.app/./x", b"x", reg),
            "other top": ("Other.app/x", b"x", reg),
            "symlink": ("Runner.app/link", b"/etc/passwd", stat.S_IFLNK | 0o777),
            "fifo": ("Runner.app/pipe", b"", stat.S_IFIFO | 0o644),
        }
        for label, entry in cases.items():
            with self.subTest(label):
                archive = _zip(self.tmp / f"{label}.zip", _good_entries() + [entry])
                with self.assertRaises(BundleError):
                    safe_extract(archive, self.tmp / f"out-{label}")

    def test_refuses_case_duplicate(self):
        entries = _good_entries() + [("Runner.app/info.plist", INFO, stat.S_IFREG | 0o644)]
        with self.assertRaises(BundleError):
            safe_extract(_zip(self.tmp / "d.zip", entries), self.tmp / "out")

    def test_limits(self):
        archive = _zip(self.tmp / "a.zip", _good_entries())
        with self.assertRaises(BundleError):
            safe_extract(archive, self.tmp / "o1", max_files=2)
        with self.assertRaises(BundleError):
            safe_extract(archive, self.tmp / "o2", max_total_bytes=10)

    def test_refuses_non_empty_destination(self):
        out = self.tmp / "out"
        out.mkdir()
        (out / "x").write_text("x")
        with self.assertRaises(BundleError):
            safe_extract(_zip(self.tmp / "a.zip", _good_entries()), out)


class SigningPlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = safe_extract(_zip(self.tmp / "a.zip", _good_entries()), self.tmp / "out")

    def test_orders_nested_code_before_app(self):
        nested, summary = signing_plan(self.app, version="0.6.0")
        self.assertEqual([p.name for p in nested], ["App.framework", "Flutter.framework"])
        self.assertEqual(summary["bundle_id"], "com.kuncarlos91.mailburrow")
        self.assertFalse(summary["app_signed"])

    def test_deeper_code_first(self):
        deep = self.app / "Frameworks" / "Outer.framework" / "Frameworks" / "Inner.framework"
        deep.mkdir(parents=True)
        nested, _ = signing_plan(self.app)
        self.assertEqual(nested[0].name, "Inner.framework")

    def test_refusals(self):
        with self.assertRaises(BundleError):
            signing_plan(self.app, version="9.9.9")
        (self.app / "embedded.mobileprovision").write_bytes(b"x")
        with self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_wrong_bundle_id(self):
        (self.app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "other"}))
        with self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_cli_output_is_fixed(self):
        order = self.tmp / "order.txt"
        self.assertEqual(main(["plan", str(self.app), str(order)]), 0)
        self.assertEqual(len(order.read_text().splitlines()), 2)
        bad = _zip(self.tmp / "bad.zip", [("Runner.app/../x", b"x", stat.S_IFREG | 0o644)])
        self.assertEqual(main(["extract", str(bad), str(self.tmp / "o3")]), 1)


if __name__ == "__main__":
    unittest.main()
