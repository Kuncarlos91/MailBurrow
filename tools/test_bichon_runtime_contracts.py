"""Fictional capture/receipt regressions; no upstream image or workflow runs."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compatibility import bichon_contracts as schema, bichon_recipe as recipe, contracts
from test_backend_contracts import synthetic_document
from test_bichon_disposable_recipe import FakeDocker, phase_receipt


class RuntimeContractTests(unittest.TestCase):
    def setUp(self):
        config, self.manifest = contracts.profiles()
        self.profile, self.backend = copy.deepcopy(config['backends'][2]), self.manifest['backends'][2]
        sources = self.profile.pop('generated_sources')
        self.profile['source_digest'] = None
        self.raw, documents = {}, {}
        for row in sources['inputs']:
            document = synthetic_document(self.profile, self.backend)
            document['info'] = {'title': 'fixture-schema-' + row['version']}
            raw = json.dumps(document).encode()
            row.update(source_digest=contracts.byte_digest(raw), source_bytes=len(raw),
                       projection_digest=contracts.project(document, contracts.byte_digest(raw), self.profile, self.backend, self.manifest)['projection_digest'])
            self.raw[row['image']], documents[row['image']] = raw, document
        self.profile['generated_sources'] = sources
        self.profile['source_digest'] = sources['inputs'][0]['source_digest']
        self.snapshots = {row['image']: (row, contracts.project(documents[row['image']], row['source_digest'], self.profile, self.backend, self.manifest)) for row in sources['inputs']}
        self.material = self.profile, self.backend, self.manifest, self.snapshots

    def verify(self, raw, image=recipe.IMAGE):
        with patch.object(schema, 'reviewed', return_value=self.material): return schema.verify(raw, image)

    def test_both_exact_captures_match_expected_records_and_do_not_claim_compatibility(self):
        for image, raw in self.raw.items():
            observed = self.verify(raw, image)
            with patch.object(schema, 'reviewed', return_value=self.material): self.assertEqual(observed, schema.expected(image))
            self.assertEqual(observed['compatibility'], 'untested')
            self.assertEqual(observed['operation_count'], 7)
            self.assertEqual(observed['source_bytes'], len(raw))
            self.assertNotIn('fixture-schema-', json.dumps(observed))

    def test_actual_pinned_comparison_keeps_nine_review_signals_for_both_modes(self):
        for image in (recipe.IMAGE, recipe.CANDIDATES['2.4.6']['image']):
            value = schema.comparison(image)
            self.assertEqual(value['status'], 'review_required')
            self.assertEqual(value['counts'], {'review_required': 9, 'potential_breaking': 0, 'additive': 0})
            self.assertTrue(value['requires_live_tests'])
            self.assertEqual(schema.expected(image)['coverage_status'], 'review_required')

    def test_wrong_image_or_changed_export_cannot_fall_back_to_committed_facts(self):
        with self.assertRaises(ValueError): self.verify(self.raw[recipe.IMAGE], 'fixture/image:latest')
        for raw in (self.raw[recipe.IMAGE] + b'\n', self.raw[recipe.CANDIDATES['2.4.6']['image']]):
            with self.assertRaisesRegex(schema.CaptureError, '^contract_source_drift$'): self.verify(raw)

    def test_unsafe_malformed_oversized_duplicate_or_external_schema_is_refused(self):
        external = {'openapi': '3.0.0', 'paths': {}, 'components': {'schemas': {'Fixture': {'$ref': 'https://example.invalid/fixture'}}}}
        for raw in (b'{', b'{}', b'{"openapi":"3.0.0","openapi":"fixture-secret"}', json.dumps(external).encode(), b'\xff'):
            with self.assertRaisesRegex(schema.CaptureError, '^contract_input_refused$'): self.verify(raw)
        with self.assertRaisesRegex(schema.CaptureError, '^contract_response_limit$'): self.verify(b' ' * (schema.metadata.MAX_BYTES + 1))

    def test_schema_pin_checks_include_documented_structure_and_not_just_raw_digest(self):
        image = recipe.IMAGE
        changed = copy.deepcopy(self.snapshots[image][1])
        changed['operations'][0]['facts']['auth/app_available'] = False
        self.snapshots[image] = self.snapshots[image][0], changed
        with self.assertRaisesRegex(schema.CaptureError, '^contract_projection_drift$'): self.verify(self.raw[image])

    def test_capture_command_is_fixed_bounded_unauthenticated_and_not_in_app_bridge(self):
        docker = FakeDocker()
        sandbox = SimpleNamespace(docker=docker, container='fixture-container', image=recipe.IMAGE)
        with patch.object(docker, 'call', return_value=b'fixture-schema\n200') as call, patch.object(schema, 'verify', return_value={'fixture': True}) as verify:
            self.assertEqual(recipe.capture_contract(sandbox), {'fixture': True})
        args = call.call_args.args
        self.assertEqual(args[:3], ('exec', 'fixture-container', 'curl'))
        self.assertEqual(args[-1], 'http://127.0.0.1:15630/api-docs/spec.json')
        self.assertEqual(args[args.index('--max-filesize') + 1], str(schema.metadata.MAX_BYTES))
        self.assertEqual(args[args.index('--max-redirs') + 1], '0')
        self.assertFalse(any(arg in args for arg in ('-L', '--location', '--header', '--data-binary')))
        verify.assert_called_once_with(b'fixture-schema', recipe.IMAGE)
        operations = contracts.profiles()[1]['backends'][2]['contract']['operations']
        self.assertFalse(recipe.allowed_read('GET', schema.ENDPOINT, operations))

    def test_missing_redirect_failed_http_or_oversized_capture_cannot_verify(self):
        sandbox = SimpleNamespace(docker=FakeDocker(), container='fixture-container', image=recipe.IMAGE)
        for raw in (b'fixture-sensitive', b'fixture-sensitive\n302', b'fixture-sensitive\n503', b' ' * (schema.metadata.MAX_BYTES + 1) + b'\n200'):
            with patch.object(sandbox.docker, 'call', return_value=raw), patch.object(schema, 'verify', side_effect=AssertionError('must not verify')), self.assertRaises(schema.CaptureError) as error:
                recipe.capture_contract(sandbox)
            self.assertNotIn('fixture-sensitive', str(error.exception))
        with patch.object(sandbox.docker, 'call', side_effect=recipe.RecipeError('command_failed')), self.assertRaisesRegex(schema.CaptureError, '^contract_capture_failed$'):
            recipe.capture_contract(sandbox)

    def test_capture_failure_and_interruption_clean_up_before_adapter_can_start(self):
        context = {'reader_token': 'fixture-reader', 'revoked_reader_token': 'fixture-revoked', 'own_account': '1', 'other_account': '2', 'other_message': '2:fixture'}
        for error in (schema.CaptureError('contract_capture_failed'), recipe.RecipeError('interrupted')):
            docker = FakeDocker()
            with patch.object(recipe, 'bootstrap', return_value=context), patch.object(recipe, 'capture_contract', side_effect=error), patch.object(recipe, 'tls_proxy', side_effect=AssertionError('must not start adapter')), self.assertRaises(type(error)):
                recipe.phase(docker, 'fixture-flutter', recipe.config())
            self.assertFalse(docker.exists)

    def test_baseline_capture_failure_stops_candidate_and_candidate_drift_needs_review(self):
        for code in ('contract_source_drift', 'contract_capture_failed', 'contract_input_refused', 'contract_response_limit', 'contract_projection_drift'):
            for candidate in (False, True):
                failure = schema.CaptureError(code)
                results = [phase_receipt(), failure] if candidate else [failure]
                with patch.object(recipe, 'Docker', return_value=FakeDocker()), patch.object(recipe, 'phase', side_effect=results) as phase, self.assertRaises(recipe.RunFailure) as error:
                    recipe.run('fixture-flutter', recipe.config(), candidate='2.4.6')
                self.assertEqual(phase.call_count, 2 if candidate else 1)
                self.assertEqual(error.exception.stage, 'contract')
                self.assertEqual(error.exception.baseline_passed, candidate)
                self.assertEqual(error.exception.status, 'review_required' if candidate and code == 'contract_source_drift' else 'infrastructure_failed')

    def test_missing_or_modified_contract_receipt_refuses_even_after_adapter_pass(self):
        for kind in ('missing', 'digest', 'type', 'extra'):
            value = phase_receipt()
            if kind == 'missing': del value['contract']
            elif kind == 'digest': value['contract']['input_digest'] = 'sha256:' + 'a' * 64
            elif kind == 'type': value['contract']['schema_version'] = True
            else: value['contract']['fixture-secret'] = 'fixture-sensitive'
            with patch.object(recipe, 'Docker', return_value=FakeDocker()), patch.object(recipe, 'phase', return_value=value), self.assertRaises(recipe.RunFailure) as error:
                recipe.run('fixture-flutter', recipe.config(), candidate='2.4.6')
            self.assertEqual(error.exception.code, 'contract_receipt_missing_or_invalid')
            self.assertEqual(error.exception.status, 'infrastructure_failed')

    def test_projector_or_capture_code_changes_invalidate_execution_inputs(self):
        original = schema.inputs()
        read = Path.read_bytes
        for changed in ('contracts.py', 'bichon_contracts.py', 'validate.py'):
            with patch.object(Path, 'read_bytes', lambda path: read(path) + b'\n# fixture-change\n' if path.name == changed else read(path)):
                self.assertNotEqual(schema.inputs(), original)


if __name__ == '__main__': unittest.main()
