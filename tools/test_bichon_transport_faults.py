"""Fixed fault emitter and receipt gates; no upstream container is executed."""
import contextlib
import io
import json
from pathlib import Path
import socket
import ssl
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from compatibility import bichon_faults as faults, bichon_recipe as recipe
from test_bichon_disposable_recipe import FakeDocker


class Connection:
    def __init__(self, result=b''): self.result = result
    def settimeout(self, seconds): self.timeout = seconds
    def recv(self, count):
        if isinstance(self.result, Exception): raise self.result
        return self.result


class Handler:
    def __init__(self, case, result=b''):
        self.path = ('/api/v1/download-attachment/1/fixture?content_hash=fixture123' if case.startswith('attachment_') else
                     '/api/v1/envelope/1/fixture' if case == 'message_cancellation' else
                     '/api/v1/search-messages' if case == 'search_cancellation' else
                     '/api/v1/minimal-account-list')
        self.wfile = io.BytesIO(); self.headers = {}; self.connection = Connection(result)
    def send_response(self, status): self.status = status
    def send_header(self, name, value): self.headers[name] = value
    def end_headers(self): pass


class Api:
    def __init__(self, status=200, data=b'fixture attachment bytes'):
        self.calls = []; self.status = status; self.data = data
    def raw(self, *args, **kwargs):
        self.calls.append((args, kwargs)); return self.status, self.data


class FaultTests(unittest.TestCase):
    def test_closed_case_catalog_never_intercepts_real_or_unknown_credentials(self):
        value = faults.Faults('fixture-reader')
        for case in faults.CHECKS: self.assertEqual(value.case(faults.PREFIX + case), case)
        for token in (None, 'fixture-reader', 'fixture-other'): self.assertIsNone(value.case(token))
        for case in ('unknown', '../fixture', 'malformed_json\nfixture'):
            with self.assertRaises(ValueError): value.case(faults.PREFIX + case)

    def test_malformed_json_utf8_and_declared_limits_are_fixed_without_upstream_reads(self):
        for case, payload, length in [('malformed_json', b'{', 1), ('malformed_shape', b'{}', 2), ('invalid_utf8', b'\xff', 1), ('oversized_declared', b'', faults.MAX_BYTES + 1), ('truncated_response', b'[', 128)]:
            layer = faults.Faults('fixture-reader'); handler = Handler(case); api = Api()
            self.assertTrue(layer.respond(handler, case, api))
            self.assertEqual(handler.status, 200); self.assertTrue(handler.close_connection)
            self.assertEqual(handler.headers['Connection'], 'close')
            self.assertEqual(handler.headers['Content-Length'], str(length))
            self.assertEqual(handler.wfile.getvalue(), payload); self.assertEqual(api.calls, [])

    def test_chunked_limit_crosses_the_real_eight_mib_boundary_with_bounded_chunks(self):
        layer = faults.Faults('fixture-reader'); handler = Handler('oversized_chunked')
        layer.respond(handler, 'oversized_chunked', Api())
        self.assertEqual(handler.headers['Transfer-Encoding'], 'chunked')
        self.assertNotIn('Content-Length', handler.headers)
        stream = handler.wfile; stream.seek(0); total = 0
        while True:
            length = int(stream.readline().strip(), 16)
            if length == 0: break
            self.assertLessEqual(length, faults.CHUNK_BYTES)
            self.assertEqual(stream.read(length), b' ' * length)
            self.assertEqual(stream.read(2), b'\r\n'); total += length
        self.assertEqual(total, faults.MAX_BYTES + 1)

    def test_attachment_faults_read_only_real_reader_control_then_truncate_or_change_length(self):
        for case in (case for case in faults.CHECKS if case.startswith('attachment_')):
            layer = faults.Faults('fixture-reader'); handler = Handler(case); api = Api()
            layer.respond(handler, case, api)
            self.assertEqual(api.calls, [(('GET', handler.path), {'token': 'fixture-reader'})])
            self.assertEqual(handler.wfile.getvalue(), api.data[:1])
            self.assertEqual(int(handler.headers['Content-Length']), len(api.data) + (case == 'attachment_limit'))
        for status, data in ((403, b'fixture'), (200, b'x')):
            with self.assertRaises(ValueError): faults.Faults('fixture-reader').respond(Handler('attachment_timeout'), 'attachment_timeout', Api(status, data))

    def test_stalled_cases_require_eof_or_reset_rather_than_only_a_returned_future(self):
        for result, disconnected in ((b'', True), (ConnectionResetError(), True), (ssl.SSLEOFError(), True), (socket.timeout(), False), (b'fixture-data', False)):
            for case in faults.STALLED:
                layer = faults.Faults('fixture-reader'); handler = Handler(case, result)
                layer.respond(handler, case, Api())
                self.assertEqual(layer.disconnected[case].is_set(), disconnected)
                self.assertEqual(handler.connection.timeout, faults.STALL_SECONDS)

    def test_case_target_does_not_replace_unrelated_real_reader_reads(self):
        for case in faults.CHECKS:
            layer = faults.Faults('fixture-reader'); handler = Handler(case)
            handler.path = '/api/v1/list-mailboxes/1'
            self.assertFalse(layer.respond(handler, case, Api()))
            self.assertEqual(sum(layer.issued.values()), 0)

    def test_complete_unique_coverage_and_disconnects_gate_fault_success(self):
        layer = faults.Faults('fixture-reader')
        with self.assertRaises(ValueError): layer.verify()
        for case in faults.CHECKS: layer.respond(Handler(case), case, Api())
        layer.verify()
        with self.assertRaises(ValueError): layer.respond(Handler('malformed_json'), 'malformed_json', Api())
        with self.assertRaises(ValueError): layer.verify()
        layer = faults.Faults('fixture-reader'); layer.issued = dict.fromkeys(faults.CHECKS, 1)
        with patch.object(faults, 'STALL_SECONDS', 0), self.assertRaises(ValueError): layer.verify()

    def test_live_bridge_keeps_read_allowlist_and_never_forwards_fault_tokens(self):
        class ReaderApi(Api):
            def raw(self, method, path, body=None, token=None):
                self.calls.append(((method, path), {'token': token}))
                return 200, b'[]'
        api = ReaderApi(); layer = faults.Faults('fixture-reader')
        with tempfile.TemporaryDirectory() as temporary:
            with recipe.tls_proxy(api, Path(temporary), faults=layer) as (url, cert):
                context = ssl.create_default_context(cafile=str(cert))
                request = Request(url + '/api/v1/minimal-account-list', headers={'Authorization': 'Bearer fixture-fault-search_cancellation'})
                with urlopen(request, context=context, timeout=3) as response: self.assertEqual(response.read(), b'[]')
                self.assertEqual(api.calls, [(('GET', '/api/v1/minimal-account-list'), {'token': 'fixture-reader'})])
                for path in ('/api/v1/users', '/api/auth/password/change', '/api/v1/list-mailboxes/1?remote=true'):
                    request = Request(url + path, headers={'Authorization': 'Bearer fixture-fault-malformed_json'})
                    with self.assertRaises(HTTPError) as error: urlopen(request, context=context, timeout=3)
                    self.assertIn(error.exception.code, (400, 403))
                self.assertEqual(sum(layer.issued.values()), 0)
                self.assertEqual(len(api.calls), 1)

    def test_missing_fault_receipts_or_unproven_disconnect_cannot_pass_and_always_cleanup(self):
        @contextlib.contextmanager
        def proxy(api, directory, **kwargs): yield 'https://127.0.0.1:9443', directory / 'ca.pem'
        for value in ({'schema_version': 1, 'checks': recipe.CHECKS}, {'schema_version': 2, 'checks': recipe.CHECKS, 'fault_checks': faults.CHECKS[:-1]}, {'schema_version': 3, 'checks': recipe.CHECKS, 'fault_checks': faults.CHECKS, 'revoked_reader_refused': True}):
            docker = FakeDocker()
            def execute(args, **kwargs):
                path = Path(kwargs['env']['MAILBURROW_DISPOSABLE_CONTEXT'])
                context = json.loads(path.read_text()); Path(context['receipt']).write_text(json.dumps(value))
            with patch.object(recipe, 'bootstrap', return_value={'reader_token': 'fixture-reader', 'revoked_reader_token': 'fixture-revoked', 'own_account': '1', 'other_account': '2', 'other_message': '2:fixture'}), patch.object(recipe, 'capture_contract', return_value=recipe.bichon_contracts.expected(recipe.IMAGE)), patch.object(recipe, 'tls_proxy', side_effect=proxy), patch.object(recipe, 'execute', side_effect=execute), self.assertRaises((recipe.RecipeError, ValueError)):
                recipe.phase(docker, 'flutter', recipe.config())
            self.assertFalse(docker.exists)

    def test_fault_catalog_changes_invalidate_execution_inputs(self):
        before = recipe.execution_inputs(recipe.config())
        with patch.object(faults, 'CATALOG', {**faults.CATALOG, 'max_bytes': 123}): after = recipe.execution_inputs(recipe.config())
        self.assertNotEqual(before['transport_fault_digest'], after['transport_fault_digest'])
        self.assertEqual(before['fixture_digest'], after['fixture_digest'])


if __name__ == '__main__': unittest.main()
