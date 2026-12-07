import contextlib
import io
import json
import unittest
from unittest.mock import patch
from compatibility import open_archiver_recipe as p

class CandidateTests(unittest.TestCase):
    def test_closed_profile_keeps_dependencies_and_changes_only_reviewed_app_inputs(self):
        baseline=p.preflight.config();selected=p.selected_settings(baseline,'0.7.0')
        self.assertEqual(selected['version'],'0.7.0');self.assertEqual(selected['migration_count'],48)
        self.assertEqual(selected['images']['app']['version'],'22.23.5')
        for role in ('database','cache','search','transport'):self.assertEqual(selected['images'][role],baseline['images'][role])
        with self.assertRaises(p.runtime.RecipeError):p.preflight.Sandbox(None,selected)
        p.preflight.Sandbox(None,selected,allow_candidate=True)
        selected['images']['app']['image']='fixture-other'
        with self.assertRaises(p.runtime.RecipeError):p.preflight.Sandbox(None,selected,allow_candidate=True)
        for value in ('latest','0.7.1','fixture-image'):
            with self.assertRaises(p.runtime.RecipeError):p.selected_settings(baseline,value)

    def test_explicit_candidate_preview_never_touches_docker(self):
        with patch.object(p.runtime,'Docker') as docker,contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(p.main(['--candidate','0.7.0']),0)
        docker.assert_not_called();value=json.loads(out.getvalue());self.assertFalse(value['candidate_version_tested']);self.assertEqual(value['candidate_version'],'0.7.0')

    def test_real_pair_must_return_version_specific_receipts_and_keeps_structural_review(self):
        def phase(docker,flutter,settings):return p.phase_receipt(settings)
        with patch.object(p.preflight,'images'),patch.object(p,'phase',side_effect=phase) as run:
            value=p.run('fixture-flutter',p.preflight.config(),'0.7.0')
        self.assertEqual(run.call_count,2);self.assertEqual(value['phases']['candidate']['server_version'],'0.7.0')
        self.assertTrue(value['candidate_version_tested']);self.assertEqual(value['compatibility'],'untested')
        self.assertEqual(value['structural_review']['counts'],{'additive':10,'review_required':9,'potential_breaking':0})

    def test_baseline_receipt_cannot_satisfy_candidate(self):
        with patch.object(p.preflight,'images'),patch.object(p,'phase',return_value=p.PHASE_RECEIPT):
            with self.assertRaises(p.runtime.RunFailure) as failure:p.run('fixture-flutter',p.preflight.config(),'0.7.0')
        self.assertEqual(failure.exception.phase_name,'candidate');self.assertTrue(failure.exception.baseline_passed)

if __name__=='__main__':unittest.main()
