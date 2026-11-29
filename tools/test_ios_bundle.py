import plistlib
import contextlib
import io
import shutil
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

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
        self.addCleanup(shutil.rmtree, self.tmp)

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

    def test_refuses_control_characters_before_writing(self):
        for index, control in enumerate(('\n', '\r', '\t', '\x7f', '\u2028', '\u202e')):
            entries = _good_entries() + [
                (f"Runner.app/Frameworks/A{control}B.framework/member", b"x", stat.S_IFREG | 0o644)]
            out = self.tmp / f"out-{index}"
            with self.subTest(index=index), self.assertRaises(BundleError):
                safe_extract(_zip(self.tmp / f"{index}.zip", entries), out)
            self.assertEqual(list(out.iterdir()), [])

    def test_refuses_nul_hidden_by_zipinfo(self):
        archive = _zip(self.tmp / 'nul.zip', _good_entries() + [
            ('Runner.app/hiddenX', b'x', stat.S_IFREG | 0o644)])
        archive.write_bytes(archive.read_bytes().replace(
            b'Runner.app/hiddenX', b'Runner.app/hidden\x00'))
        with self.assertRaises(BundleError):
            safe_extract(archive, self.tmp / 'out')

    def test_refuses_unicode_and_implicit_directory_aliases(self):
        for index, extra in enumerate([
            [('Runner.app/assets/\u00e9.txt', b'a', stat.S_IFREG | 0o644),
             ('Runner.app/assets/e\u0301.txt', b'b', stat.S_IFREG | 0o644)],
            [('Runner.app/frameworks/Other.framework/file', b'x', stat.S_IFREG | 0o644)],
        ]):
            with self.subTest(index=index), self.assertRaises(BundleError):
                safe_extract(_zip(self.tmp / f'{index}.zip', _good_entries() + extra),
                             self.tmp / f'out-{index}')

    def test_rejects_large_zip_before_loading_directory(self):
        archive = _zip(self.tmp / 'a.zip', _good_entries())
        with patch('ios_bundle.MAX_ARCHIVE_BYTES', archive.stat().st_size - 1), \
                patch('ios_bundle.zipfile.ZipFile') as opened:
            with self.assertRaises(BundleError):
                safe_extract(archive, self.tmp / 'out')
            opened.assert_not_called()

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
        self.addCleanup(shutil.rmtree, self.tmp)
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
        with self.assertRaisesRegex(BundleError, "unexpected build number"):
            signing_plan(self.app, build_number="999")
        _, summary = signing_plan(self.app, build_number="1")
        self.assertEqual(summary["build"], "1")
        (self.app / "embedded.mobileprovision").write_bytes(b"x")
        with self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_wrong_bundle_id(self):
        (self.app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "other"}))
        with self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_refuses_control_paths_even_without_extract(self):
        (self.app / 'Frameworks' / 'Bad\nName.framework').mkdir()
        with self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_untrusted_metadata_cannot_reach_output(self):
        canary = 'SYNTHETIC_METADATA\n::warning::SYNTHETIC_ONLY'
        cases = [('CFBundleVersion', canary), ('CFBundleVersion', ['SYNTHETIC_METADATA']),
                 ('CFBundleVersion', 33), ('CFBundleShortVersionString', canary)]
        for field, value in cases:
            (self.app / 'Info.plist').write_bytes(plistlib.dumps({**plistlib.loads(INFO), field: value}))
            output = io.StringIO()
            with self.subTest(field=field, value_type=type(value).__name__), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(main(['plan', str(self.app), str(self.tmp / 'order')]), 1)
            self.assertNotIn('SYNTHETIC_METADATA', output.getvalue())
            self.assertNotIn('::warning::', output.getvalue())
            self.assertLess(len(output.getvalue()), 100)

    def test_malformed_plist_is_a_fixed_failure(self):
        for data in (b'bad plist SYNTHETIC_METADATA', plistlib.dumps(['SYNTHETIC_METADATA'])):
            (self.app / 'Info.plist').write_bytes(data)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(['plan', str(self.app), str(self.tmp / 'order')]), 1)
            self.assertNotIn('SYNTHETIC_METADATA', output.getvalue())

    def test_io_error_does_not_echo_path(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(['extract', str(self.tmp / 'SYNTHETIC_MISSING_FILE'),
                                   str(self.tmp / 'out-missing')]), 1)
        self.assertNotIn('SYNTHETIC_MISSING_FILE', output.getvalue())
        self.assertEqual(output.getvalue(), 'Refused: bundle processing failed.\n')

    def test_plist_read_is_bounded(self):
        with patch('ios_bundle.MAX_INFO_BYTES', 8), self.assertRaises(BundleError):
            signing_plan(self.app)

    def test_cli_output_is_fixed(self):
        order = self.tmp / "order.txt"
        self.assertEqual(main(["plan", str(self.app), str(order)]), 0)
        self.assertEqual(len(order.read_text().splitlines()), 2)
        bad = _zip(self.tmp / "bad.zip", [("Runner.app/../x", b"x", stat.S_IFREG | 0o644)])
        self.assertEqual(main(["extract", str(bad), str(self.tmp / "o3")]), 1)


if __name__ == "__main__":
    unittest.main()
