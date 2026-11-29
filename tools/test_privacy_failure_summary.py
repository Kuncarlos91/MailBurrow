import ast
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from privacy_failure_summary import CATEGORIES, categories, main


class PrivacyFailureSummaryTests(unittest.TestCase):
    def test_reports_only_known_categories(self):
        text = 'Finding 1: provider-token-shaped, email-address-review; values and filenames withheld.\n'
        self.assertEqual(categories(text), ['email-address-review', 'provider-token-shaped'])

    def test_error_shaped_unknown_names_and_values_are_withheld(self):
        text = ('Finding 1: lowercase-synthetic-canary; values and filenames withheld.\n'
                'Finding 2: UPPER_CANARY; values and filenames withheld.\n'
                'Finding 3: person@synthetic.example; values and filenames withheld.\n'
                'Finding 4: code-signature-metadata; values and filenames withheld.\n'
                'Finding 5: private-key-material, lowercase-synthetic-canary; values and filenames withheld.\n')
        self.assertEqual(categories(text), ['private-key-material'])

    def test_malformed_lines_are_ignored(self):
        self.assertEqual(categories('prefix Finding 1: private-key-material; values and filenames withheld.'), [])
        self.assertEqual(categories('Finding 1: private-key-material; RAW_CANARY'), [])

    def test_io_and_size_errors_are_fixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'SYNTHETIC_PATH_CANARY'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([str(path)]), 2)
                path.write_text('SYNTHETIC_DATA_CANARY')
                with patch('privacy_failure_summary.MAX_LOG_BYTES', 1):
                    self.assertEqual(main([str(path)]), 2)
            self.assertNotIn('CANARY', output.getvalue())

    def test_registry_tracks_scanner_finding_labels(self):
        tree = ast.parse(Path(__file__).with_name('privacy_check.py').read_text())
        actual = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'findings' and node.func.attr == 'add'
                    and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)):
                actual.add(node.args[0].value)
        self.assertEqual(actual | {'oversize-entry-unscanned'}, CATEGORIES)


if __name__ == '__main__':
    unittest.main()
