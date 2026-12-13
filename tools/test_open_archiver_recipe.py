"""Boundary and exact-result regressions for the populated Open Archiver recipe."""
import base64
import contextlib
import http.client
import io
import json
from pathlib import Path
import tempfile
import ssl
import unittest
from unittest.mock import Mock, patch

from compatibility import open_archiver_recipe as p


class RecipeTests(unittest.TestCase):
    def probe(self, *, initial=200, final=401, active=200, source='own', replace=None):
        sandbox, api = Mock(), Mock()
        credentials = dict(expiry='c'*64, reader='a'*64)
        reader = dict(id=p.fixtures.identifier('reader', 1), source='own')
        body = json.dumps([{'id': source}]).encode()
        api.raw.side_effect = [(initial, body), (final, b''), (active, body)]
        states = [b'1/123.0', b'1/123.0/live', b'1/123.0/live', b'1/123.0/expired', b'1/123.0/expired']
        if replace:
            states[replace[0]] = replace[1]
        sandbox.sql.side_effect = states
        with patch.object(p.time, 'sleep'):
            p.expiry_probe(sandbox, api, credentials, reader)
        self.assertEqual([call.args[1] for call in api.raw.call_args_list], ['c'*64, 'c'*64, 'a'*64])
        self.assertNotIn('c'*64, str(sandbox.sql.call_args_list))

    def test_expiry_waits_for_same_row_and_keeps_active_reader(self):
        self.probe()

    def test_expiry_rejects_wrong_scope_early_refusal_and_changed_records(self):
        for kwargs in [dict(initial=401), dict(final=200), dict(active=401), dict(source='foreign'),
                       dict(replace=(0, b'')), dict(replace=(1, b'1/123.0/expired')),
                       dict(replace=(3, b'2/123.0/expired')), dict(replace=(4, b'')),
                       dict(replace=(4, b'1/124.0/expired'))]:
            with self.subTest(kwargs=kwargs), self.assertRaises(p.runtime.RecipeError):
                self.probe(**kwargs)

    def test_expiry_timeout_does_not_pass(self):
        with patch.object(p.time, 'monotonic', side_effect=[0, 26]), self.assertRaises(p.runtime.RecipeError):
            self.probe()

    def test_fixture_relations_and_raw_do_not_embed_attachments(self):
        value = p.fixtures.data()
        self.assertEqual(len(value['messages']), 60)
        self.assertEqual(len(value['attachments']), 9)
        self.assertEqual(len(value['files']), 69)
        for n, expected in ((1, 40), (2, 20)):
            source = p.fixtures.identifier('source', n)
            self.assertEqual(sum(m['source'] == source for m in value['messages']), expected)
        for message in value['messages']:
            raw = base64.b64decode(next(f['content'] for f in value['files'] if f['path'] == message['storage_path']))
            self.assertNotIn(b'Content-Disposition: attachment', raw)
            self.assertEqual(len(raw), message['size'])
        self.assertEqual(value, p.fixtures.data())

    def test_allowlist_accepts_only_reviewed_get_shapes(self):
        source = p.fixtures.identifier('source', 1)
        message = p.fixtures.identifier('message', 1)
        for target in ('/api/v1/ingestion-sources', '/api/v1/archived-emails/' + message,
                       '/api/v1/archived-emails/ingestion-source/' + source + '?page=1&limit=25',
                       '/api/v1/search?keywords=clockwork&sources=' + source + '&page=1&limit=25&sort=date_asc&dateFrom=2026-10-28',
                       '/api/v1/storage/download?path=fixture/attachments/' + message + '.bin'):
            self.assertTrue(p.allowed_read('GET', target), target)
            for method in ('POST', 'PUT', 'DELETE', 'PATCH', 'HEAD'): self.assertFalse(p.allowed_read(method, target))

    def test_allowlist_refuses_escapes_extra_duplicate_and_invalid_fields(self):
        source = p.fixtures.identifier('source', 1)
        search = '/api/v1/search?keywords=&sources=' + source + '&page=1&limit=25&sort=date_desc'
        for target in ('https://fixture.example/api/v1/ingestion-sources', '//fixture.example/api/v1/ingestion-sources',
                       '/api/v1/ingestion-sources#fragment', '/api/v1/ingestion-sources?x=1', '/api/v1/users',
                       '/api/v1/archived-emails/../users', '/api/v1/archived-emails/%2e%2e', '/api/v1/ingestion-sources\n',
                       search + '&page=2', search + '&extra=1', search + '&dateFrom=2026-02-30',
                       search.replace('page=1', 'page=100'), search.replace('limit=25', 'limit=9999'),
                       search.replace('keywords=', 'keywords=%0a'), search + '&dateFrom=%xx',
                       '/api/v1/storage/download?path=../../etc/passwd',
                       '/api/v1/storage/download?path=fixture/messages/' + source + '.eml'):
            self.assertFalse(p.allowed_read('GET', target), target)

    def test_api_uses_fixed_internal_origin_stdin_key_and_bounded_no_redirect_curl(self):
        class Docker:
            def call(self, *args, **kw): self.args, self.options = args, kw; return b'[]\n200'
        class Sandbox: pass
        sandbox = Sandbox(); sandbox.docker = Docker(); sandbox.ids = {'transport': 'fixture-id'}
        token = 'a' * 64
        self.assertEqual(p.Api(sandbox).raw('/api/v1/ingestion-sources', token), (200, b'[]'))
        self.assertNotIn(token, ' '.join(sandbox.docker.args))
        self.assertIn(token.encode(), sandbox.docker.options['data'])
        self.assertEqual(sandbox.docker.args[-1], 'http://127.0.0.1:3000/api/v1/ingestion-sources')
        self.assertIn('--disable', sandbox.docker.args); self.assertIn('--max-filesize', sandbox.docker.args)
        self.assertNotIn('--location', sandbox.docker.args)
        for invalid in ('fixture-key\nheader', '"', '', 'g' * 64):
            with self.assertRaises(p.runtime.RecipeError): p.Api(sandbox).raw('/api/v1/ingestion-sources', invalid)

    def test_bad_wire_trailer_and_oversize_fail(self):
        from unittest.mock import Mock
        sandbox = Mock(); sandbox.ids = {'transport': 'fixture-id'}
        for raw in (b'[]', b'[]\n20x', b'[]x200', b'x' * (p.MAX_WIRE + 1) + b'\n200'):
            sandbox.docker.call.return_value = raw
            with self.assertRaises(p.runtime.RecipeError): p.Api(sandbox).raw('/api/v1/ingestion-sources', 'a' * 64)

    def test_real_tls_bridge_refuses_body_duplicate_key_and_mutation_without_forwarding(self):
        from unittest.mock import Mock
        api = Mock(); api.raw.return_value = (200, b'[]')
        token = 'a' * 64
        with tempfile.TemporaryDirectory() as tmp:
            with p.tls_bridge(api, Path(tmp), {token, 'b' * 64, 'c' * 64, 'fixture-invalid-reader'}) as (url, cert):
                parsed = p.urlsplit(url)
                def request(method, target, headers=None, body=None):
                    connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, context=ssl.create_default_context(cafile=str(cert)), timeout=10)
                    try:
                        connection.request(method, target, headers=headers or {'X-API-KEY': token}, body=body)
                        response = connection.getresponse(); response.read(); return response.status
                    finally: connection.close()
                self.assertEqual(request('GET', '/api/v1/ingestion-sources'), 200)
                api.raw.assert_called_once_with('/api/v1/ingestion-sources', token); api.raw.reset_mock()
                self.assertEqual(request('GET', '/api/v1/ingestion-sources', body=b'fixture-body'), 403)
                self.assertEqual(request('GET', '/api/v1/users'), 403)
                self.assertEqual(request('DELETE', '/api/v1/ingestion-sources'), 501)
                self.assertEqual(request('GET', '/api/v1/ingestion-sources', {'X-API-KEY': 'd' * 64}), 403)
                connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, context=ssl.create_default_context(cafile=str(cert)), timeout=10)
                try:
                    connection.putrequest('GET', '/api/v1/ingestion-sources')
                    connection.putheader('X-API-KEY', token); connection.putheader('X-API-KEY', token); connection.endheaders()
                    response = connection.getresponse(); response.read(); self.assertEqual(response.status, 403)
                finally: connection.close()
                api.raw.assert_not_called()

    def test_preview_is_offline_and_has_no_pass_claim(self):
        with patch.object(p.runtime, 'Docker') as docker, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(p.main([]), 0)
        docker.assert_not_called()
        result = json.loads(output.getvalue()); self.assertEqual(result['status'], 'not_executed')
        self.assertFalse(result['candidate_version_tested']); self.assertEqual(result['compatibility'], 'untested')

    def test_two_fresh_phases_exact_receipts_and_post_execution_guards(self):
        with patch.object(p.preflight, 'images'), patch.object(p, 'phase', return_value=p.PHASE_RECEIPT) as phase:
            result = p.run('fixture-flutter', p.preflight.config())
        self.assertEqual(phase.call_count, 2)
        self.assertEqual(list(result['phases']), ['baseline', 'identical_image_control'])
        self.assertEqual(result['compatibility'], 'untested'); self.assertFalse(result['candidate_version_tested'])

    def test_baseline_failure_or_bad_receipt_stops_control(self):
        for result in ({}, {**p.PHASE_RECEIPT, 'checks': p.CHECKS[:-1]}, {**p.PHASE_RECEIPT, 'extra': True}, {**p.PHASE_RECEIPT, 'fixture_sources': True}):
            with patch.object(p.preflight, 'images'), patch.object(p, 'phase', return_value=result) as phase:
                with self.assertRaises(p.runtime.RunFailure) as failure: p.run('fixture-flutter', p.preflight.config())
            self.assertFalse(failure.exception.baseline_passed); self.assertEqual(phase.call_count, 1)

    def test_input_drift_stops_before_control(self):
        with patch.object(p.preflight, 'images'), patch.object(p, 'execution_inputs', side_effect=['fixture-a', 'fixture-a', 'fixture-b']), patch.object(p, 'phase', return_value=p.PHASE_RECEIPT) as phase:
            with self.assertRaises(p.runtime.RunFailure): p.run('fixture-flutter', p.preflight.config())
        self.assertEqual(phase.call_count, 1)

    def test_candidate_failure_keeps_verified_baseline_without_passing(self):
        with patch.object(p.preflight, 'images'), patch.object(p, 'phase', side_effect=[p.PHASE_RECEIPT, p.runtime.RecipeError('fixture-error')]):
            with self.assertRaises(p.runtime.RunFailure) as failure: p.run('fixture-flutter', p.preflight.config())
        self.assertTrue(failure.exception.baseline_passed)
        self.assertEqual(failure.exception.phase_name, 'identical_image_control')

    def test_cleanup_runs_on_start_seed_and_child_failures(self):
        from unittest.mock import Mock
        for stage in ('start', 'seed'):
            sandbox = Mock()
            if stage == 'start': sandbox.start.side_effect = p.runtime.RecipeError('fixture-failure')
            with patch.object(p.preflight, 'Sandbox', return_value=sandbox), patch.object(p, 'seed', side_effect=p.runtime.RecipeError('fixture-failure')):
                with self.assertRaises(p.runtime.RecipeError): p.phase(None, 'fixture-flutter', p.preflight.config())
            sandbox.cleanup.assert_called_once()

    def phase_context(self):
        context = {key: 'fixture-value' for key in p.CONTEXT - {'server', 'ca_file', 'receipt'}}
        context.update(reader_token='a' * 64, revoked_reader_token='b' * 64, expired_reader_token='c' * 64, own_source=p.fixtures.identifier('source',1), own_message=p.fixtures.identifier('message',1), own_attachment=p.fixtures.identifier('attachment',1))
        return context

    def bridge_context(self, api, directory, tokens, **options):
        @contextlib.contextmanager
        def bridge(): yield 'https://127.0.0.1:12345', directory / 'ca.pem'
        return bridge()

    def test_child_context_is_private_closed_and_filtered_cleanup_on_failure(self):
        from unittest.mock import Mock
        sandbox = Mock()
        def execute(args, **options):
            env = options['env']
            self.assertNotIn('GITHUB_TOKEN', env); self.assertNotIn('FIXTURE_PRIVATE_SECRET', env)
            path = Path(env['MAILBURROW_OA_CONTEXT'])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(set(json.loads(path.read_text())), p.CONTEXT)
            raise p.runtime.RecipeError('fixture-child-failure')
        with patch.dict('os.environ', {'GITHUB_TOKEN': 'fixture-private', 'FIXTURE_PRIVATE_SECRET': 'fixture-private'}), patch.object(p.preflight, 'Sandbox', return_value=sandbox), patch.object(p, 'seed', return_value=self.phase_context()), patch.object(p, 'tls_bridge', side_effect=self.bridge_context), patch.object(p.runtime, 'execute', side_effect=execute):
            with self.assertRaises(p.runtime.RecipeError): p.phase(None, 'fixture-flutter', p.preflight.config())
        sandbox.cleanup.assert_called_once()

    def test_skipped_child_missing_wrong_receipt_and_cleanup_failure_cannot_pass(self):
        from unittest.mock import Mock
        for receipt in (None, {}, {**p.RECEIPT, 'checks': []}, p.RECEIPT):
            sandbox = Mock(settings=p.preflight.config())
            if receipt == p.RECEIPT: sandbox.cleanup.side_effect = p.runtime.RecipeError('fixture-cleanup-failed')
            def execute(args, **options):
                context = json.loads(Path(options['env']['MAILBURROW_OA_CONTEXT']).read_text())
                if receipt is not None: Path(context['receipt']).write_text(json.dumps(receipt))
            with patch.object(p.preflight, 'Sandbox', return_value=sandbox), patch.object(p, 'seed', return_value=self.phase_context()), patch.object(p, 'tls_bridge', side_effect=self.bridge_context), patch.object(p.runtime, 'execute', side_effect=execute):
                with self.assertRaises((p.runtime.RecipeError, OSError, p.metadata.ValidationError)): p.phase(None, 'fixture-flutter', p.preflight.config())
            sandbox.cleanup.assert_called_once()

    def test_seed_refuses_changed_fixture_before_running_docker(self):
        from unittest.mock import Mock
        sandbox = Mock()
        value = p.fixtures.data(); value['sources'][0]['name'] = 'fixture-altered'
        with self.assertRaises(p.runtime.RecipeError): p.seed(sandbox, value)
        sandbox.docker.call.assert_not_called()

    def test_cli_failure_discards_raw_error(self):
        with patch.object(p.shutil, 'which', return_value='fixture-flutter'), patch.object(p, 'run', side_effect=p.runtime.RecipeError('fixture-secret-error')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(p.main(['--run']), 1)
        self.assertNotIn('fixture-secret-error', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['error'], 'open_archiver_adapter_failed')


if __name__ == '__main__': unittest.main()
