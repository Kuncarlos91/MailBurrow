import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from compatibility import open_archiver_contracts as p

class CandidateTests(unittest.TestCase):
    def test_fixed_pair_retains_review_and_never_promotes_live_compatibility(self):
        result=p.review()
        self.assertEqual(result['comparison']['counts'], {'additive':10,'review_required':9,'potential_breaking':0})
        self.assertEqual(result['comparison']['status'],'review_required')
        self.assertEqual(result['compatibility'],'untested')
        self.assertIs(result['candidate_version_tested'],False)
        self.assertIs(result['raw_source_rechecked'],False)
        self.assertEqual(result['comparison']['candidate_provenance'],'local_unverified')

    def test_identity_type_extra_field_commit_and_digest_drift_refused(self):
        original=p.c.metadata.load_json
        for key,value in [('release_id',True),('source_commit','0'*40),('source_digest','sha256:'+'0'*64),('extra',True)]:
            changed={**p.EXPECTED,key:value}
            def load(path): return changed if path==p.CONFIG else original(path)
            with patch.object(p.c.metadata,'load_json',side_effect=load),self.assertRaises(ValueError):p.review()

    def test_snapshot_bytes_cannot_be_changed_even_with_valid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'snapshot.json';path.write_bytes(p.SNAPSHOT.read_bytes()+b' ')
            with patch.object(p,'SNAPSHOT',path),self.assertRaises(ValueError):p.review()

    def test_optional_raw_input_missing_truncated_oversize_and_malformed_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'source.json'
            for raw in (b'{}', b'{', b'x'*(p.c.metadata.MAX_BYTES+1)):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):p.review(path)
            with self.assertRaises(OSError):p.review(Path(tmp)/'absent')

    def test_cli_keeps_review_nonzero_and_fixed_failure_diagnostics(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:self.assertEqual(p.main([]),1)
        self.assertEqual(json.loads(output.getvalue())['comparison']['status'],'review_required')
        with patch.object(p,'review',side_effect=ValueError('fixture-private')),contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(p.main([]),2)
        self.assertNotIn('fixture-private',err.getvalue())

if __name__=='__main__':unittest.main()
