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

from compatibility import mail_archiver_faults as faults, mail_archiver_recipe as recipe
from test_mail_archiver_recipe import Sandbox, context

def new_faults(): return faults.Faults('fixture-reader', '1', '3', '1')


class Connection:
    def __init__(self, result=b''): self.result = result
    def settimeout(self, seconds): self.timeout = seconds
    def recv(self, count):
        if isinstance(self.result, Exception): raise self.result
        return self.result


class Handler:
    def __init__(self, case, result=b''):
        self.path = ('/api/v1/emails/3/attachments/1' if case.startswith('attachment_') else
                     '/api/v1/emails/3' if case == 'message_cancellation' else
                     '/api/v1/emails?accountId=1&q=clockwork&page=1&pageSize=25' if case == 'search_cancellation' else
                     '/api/v1/accounts')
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
    def test_injection_is_scoped_to_own_fixture_and_cannot_mask_foreign_denials(self):
        for case in faults.CHECKS:
            layer = new_faults()
            for path in ('/api/v1/emails/43', '/api/v1/emails/43/attachments/7',
                         '/api/v1/emails?accountId=2&q=clockwork&page=1&pageSize=25',
                         '/api/v1/emails?accountId=1&q=clockwork&page=1&pageSize=25&fixture=unknown',
                         '/api/v1/emails?accountId=1&accountId=2&q=clockwork&page=1&pageSize=25'):
                handler = Handler(case); handler.path = path; api = Api()
                self.assertFalse(layer.respond(handler, case, api))
                self.assertEqual(api.calls, [])
            self.assertEqual(sum(layer.issued.values()), 0)
        for value in ('../fixture', '', '0', '1/2'):
            with self.assertRaises(ValueError): faults.Faults('fixture-reader', value, '3', '1')

    def test_chunked_attachment_overflow_has_no_declared_length_and_crosses_small_live_limit(self):
        api = Api(); handler = Handler('attachment_stream_limit')
        new_faults().respond(handler, 'attachment_stream_limit', api)
        self.assertEqual(handler.headers['Transfer-Encoding'], 'chunked')
        self.assertNotIn('Content-Length', handler.headers)
        stream = handler.wfile; stream.seek(0)
        size = int(stream.readline().strip(), 16)
        self.assertEqual(size, len(api.data) + 1)
        self.assertEqual(stream.read(size), api.data + b'!')
        self.assertEqual(stream.read(), b'\r\n0\r\n\r\n')

    def test_closed_case_catalog_never_intercepts_real_or_unknown_credentials(self):
        value = new_faults()
        for case in faults.CHECKS: self.assertEqual(value.case(faults.PREFIX + case), case)
        for token in (None, 'fixture-reader', 'fixture-other'): self.assertIsNone(value.case(token))
        for case in ('unknown', '../fixture', 'malformed_json\nfixture'):
            with self.assertRaises(ValueError): value.case(faults.PREFIX + case)

    def test_malformed_json_utf8_and_declared_limits_are_fixed_without_upstream_reads(self):
        for case, payload, length in [('malformed_json', b'{', 1), ('malformed_shape', b'{}', 2), ('invalid_utf8', b'\xff', 1), ('oversized_declared', b'', faults.MAX_BYTES + 1), ('truncated_response', b'[', 128)]:
            layer = new_faults(); handler = Handler(case); api = Api()
            self.assertTrue(layer.respond(handler, case, api))
            self.assertEqual(handler.status, 200); self.assertTrue(handler.close_connection)
            self.assertEqual(handler.headers['Connection'], 'close')
            self.assertEqual(handler.headers['Content-Length'], str(length))
            self.assertEqual(handler.wfile.getvalue(), payload); self.assertEqual(api.calls, [])

    def test_chunked_limit_crosses_the_real_eight_mib_boundary_with_bounded_chunks(self):
        layer = new_faults(); handler = Handler('oversized_chunked')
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
            layer = new_faults(); handler = Handler(case); api = Api()
            layer.respond(handler, case, api)
            self.assertEqual(api.calls, [(('GET', handler.path), {'token': 'fixture-reader'})])
            if case == 'attachment_stream_limit':
                self.assertEqual(handler.headers['Transfer-Encoding'], 'chunked')
                self.assertNotIn('Content-Length', handler.headers)
                self.assertIn(api.data + b'!', handler.wfile.getvalue())
            else:
                self.assertEqual(handler.wfile.getvalue(), api.data[:1])
                self.assertEqual(int(handler.headers['Content-Length']), len(api.data) + (case == 'attachment_limit'))
        for status, data in ((403, b'fixture'), (200, b'x')):
            with self.assertRaises(ValueError): new_faults().respond(Handler('attachment_timeout'), 'attachment_timeout', Api(status, data))

    def test_stalled_cases_require_eof_or_reset_rather_than_only_a_returned_future(self):
        for result, disconnected in ((b'', True), (ConnectionResetError(), True), (ssl.SSLEOFError(), True), (socket.timeout(), False), (b'fixture-data', False)):
            for case in faults.STALLED:
                layer = new_faults(); handler = Handler(case, result)
                layer.respond(handler, case, Api())
                self.assertEqual(layer.disconnected[case].is_set(), disconnected)
                self.assertEqual(handler.connection.timeout, faults.STALL_SECONDS)

    def test_case_target_does_not_replace_unrelated_real_reader_reads(self):
        for case in faults.CHECKS:
            layer = new_faults(); handler = Handler(case)
            handler.path = '/api/v1/accounts/1/folders'
            self.assertFalse(layer.respond(handler, case, Api()))
            self.assertEqual(sum(layer.issued.values()), 0)

    def test_complete_unique_coverage_and_disconnects_gate_fault_success(self):
        layer = new_faults()
        with self.assertRaises(ValueError): layer.verify()
        for case in faults.CHECKS: layer.respond(Handler(case), case, Api())
        layer.verify()
        with self.assertRaises(ValueError): layer.respond(Handler('malformed_json'), 'malformed_json', Api())
        with self.assertRaises(ValueError): layer.verify()
        layer = new_faults(); layer.issued = dict.fromkeys(faults.CHECKS, 1)
        with patch.object(faults, 'STALL_SECONDS', 0), self.assertRaises(ValueError): layer.verify()

    def test_live_bridge_keeps_read_allowlist_and_never_forwards_fault_tokens(self):
        class ReaderApi(Api):
            def raw(self, method, path, token):
                self.calls.append(((method, path), {'token': token}))
                return 200, b'[]'
        api = ReaderApi(); layer = new_faults()
        with tempfile.TemporaryDirectory() as temporary:
            with recipe.tls_bridge(api, Path(temporary), {'fixture-reader', 'fixture-revoked', 'fixture-expired', 'fixture-invalid'}, faults=layer) as (url, cert):
                context = ssl.create_default_context(cafile=str(cert))
                request = Request(url + '/api/v1/accounts', headers={'Authorization': 'Bearer fixture-fault-search_cancellation'})
                with urlopen(request, context=context, timeout=3) as response: self.assertEqual(response.read(), b'[]')
                self.assertEqual(api.calls, [(('GET', '/api/v1/accounts'), {'token': 'fixture-reader'})])
                for path in ('/api/v1/users', '/api/auth/password/change', '/api/v1/emails/3/raw'):
                    request = Request(url + path, headers={'Authorization': 'Bearer fixture-fault-malformed_json'})
                    with self.assertRaises(HTTPError) as error: urlopen(request, context=context, timeout=3)
                    self.assertIn(error.exception.code, (400, 403))
                self.assertEqual(sum(layer.issued.values()), 0)
                self.assertEqual(len(api.calls), 1)

    def test_missing_fault_receipts_or_unproven_disconnect_cannot_pass_and_always_cleanup(self):
        @contextlib.contextmanager
        def bridge(api, directory, tokens, **kwargs):
            yield 'https://127.0.0.1:9443', directory / 'ca.pem'
        correct = recipe.receipt('2611.2')
        for receipt, ledger in ((correct, False), ({key: value for key,value in correct.items() if key != 'fault_checks'}, True),
                                ({**correct, 'fault_checks': faults.CHECKS[:-1]}, True), ({**correct, 'schema_version': 2}, True)):
            sandbox = Sandbox(); layer = new_faults()
            if ledger:
                layer.issued = dict.fromkeys(faults.CHECKS, 1)
                for event in layer.disconnected.values(): event.set()
            def execute(args, **kwargs):
                value = json.loads(Path(kwargs['env']['MAILBURROW_MA_CONTEXT']).read_text())
                Path(value['receipt']).write_text(json.dumps(receipt))
            with patch.object(recipe, 'AdapterSandbox', return_value=sandbox), patch.object(recipe, 'seed', return_value=context()), patch.object(recipe.mail_archiver_faults, 'Faults', return_value=layer), patch.object(recipe, 'tls_bridge', side_effect=bridge), patch.object(recipe.runtime, 'execute', side_effect=execute), self.assertRaises((recipe.runtime.RecipeError, ValueError)):
                recipe.phase(None, 'fixture-flutter', recipe.preflight.config())
            self.assertTrue(sandbox.cleaned)

    def test_fault_catalog_changes_invalidate_execution_inputs(self):
        before = recipe.execution_inputs(recipe.preflight.config())
        with patch.object(faults, 'CATALOG', {**faults.CATALOG, 'max_bytes': 123}): after = recipe.execution_inputs(recipe.preflight.config())
        self.assertNotEqual(before['fault_catalog'], after['fault_catalog'])
        self.assertEqual(before['fixture'], after['fixture'])


if __name__ == '__main__': unittest.main()
