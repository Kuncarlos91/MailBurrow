import contextlib,copy,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from compatibility import results as r

PAIRS=[('bichon','2.4.6'),('mail-archiver','2611.3'),('open-archiver','0.7.0')]
class ResultTests(unittest.TestCase):
    def test_all_backends_and_controls_have_exact_counts_without_support_promotion(self):
        for backend,mode in PAIRS:
            for choice in (mode,'baseline-control'):
                report=r.build_report(backend,choice,'a'*40,r.expected(backend,choice))
                self.assertEqual(report['compatibility'],'untested');self.assertEqual(report['status'],'sampled_checks_passed')
                self.assertFalse(report['matrix_proposal']['support_change']);self.assertFalse(report['issue_proposal']['published'])
                self.assertEqual(len(report['phases']),2);self.assertLess(len(r.markdown(report).encode()),4096)
                self.assertEqual(report['provenance'],'receipt_validation_only')
                baseline={'bichon':'2.4.2','mail-archiver':'2611.2','open-archiver':'0.6.2'}[backend]
                self.assertEqual([p['version'] for p in report['phases']],[baseline,baseline if choice=='baseline-control' else mode])
                counts=(9,13,5) if backend=='bichon' else (11,14,0)
                for phase in report['phases']:
                    self.assertEqual((phase['live_groups'],phase['fault_cases'],phase['authorization_probes']),counts)

    def test_missing_evidence_gets_no_counts_or_regression_claim(self):
        for backend,mode in PAIRS:
            report=r.build_report(backend,mode,'a'*40)
            self.assertEqual(report['status'],'evidence_incomplete');self.assertFalse(report['receipt_matched'])
            self.assertTrue(all(p['live_groups']==p['fault_cases']==p['authorization_probes']==0 for p in report['phases']))

    def test_partial_wrong_extra_cleanup_type_and_old_receipts_refused(self):
        for backend,mode in PAIRS:
            known=r.expected(backend,mode)
            for key,value in [('cleanup','failed'),('candidate_version_tested',1),('schema_version',True),('extra','fixture-sensitive')]:
                changed={**known,key:value}
                with self.assertRaises(ValueError):r.build_report(backend,mode,'a'*40,changed)
            changed=copy.deepcopy(known);changed['phases']['baseline']['checks'].pop()
            with self.assertRaises(ValueError):r.build_report(backend,mode,'a'*40,changed)

    def test_deduplication_ignores_source_only_changes_and_detects_outcome(self):
        for backend,mode in PAIRS:
            receipt=r.expected(backend,mode)
            a=r.build_report(backend,mode,'a'*40,receipt);b=r.build_report(backend,mode,'b'*40,receipt);failed=r.build_report(backend,mode,'a'*40)
            self.assertEqual(a['issue_proposal'],b['issue_proposal'])
            self.assertEqual(a['issue_proposal']['key'],failed['issue_proposal']['key'])
            self.assertNotEqual(a['issue_proposal']['fingerprint'],failed['issue_proposal']['fingerprint'])

    def test_modes_and_backend_have_distinct_issue_keys(self):
        keys={r.build_report(b,m,'a'*40)['issue_proposal']['key'] for b,m in PAIRS}
        self.assertEqual(len(keys),3)
        self.assertNotEqual(r.build_report('bichon','baseline-control','a'*40)['issue_proposal']['key'],r.build_report('bichon','2.4.6','a'*40)['issue_proposal']['key'])

    def test_unknown_source_modes_and_backends_refused(self):
        for b,m,s in [('fixture','0.7.0','a'*40),('bichon','latest','a'*40),('bichon','2.4.6','a'*39),('bichon','2.4.6','<fixture>')]:
            with self.assertRaises(ValueError):r.build_report(b,m,s)

    def test_renderer_rejects_injected_text_extra_fields_and_support_promotion(self):
        report=r.build_report('open-archiver','0.7.0','a'*40)
        for key,value in [('status','host_compatible'),('extra','fixture-sensitive'),('matrix_proposal',{'support_change':True})]:
            with self.assertRaises(ValueError):r.markdown({**report,key:value})

    def test_cli_missing_evidence_and_bad_json_have_fixed_diagnostics(self):
        args=['--backend','open-archiver','--mode','0.7.0','--source-sha','a'*40]
        with contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(r.main(args),0)
        self.assertEqual(json.loads(out.getvalue())['status'],'evidence_incomplete')
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'fixture.json';file.write_text('fixture-sensitive')
            with contextlib.redirect_stderr(io.StringIO()) as err:self.assertEqual(r.main(args+['--input',str(file)]),2)
        self.assertNotIn('fixture-sensitive',err.getvalue())
if __name__=='__main__':unittest.main()
