"""Fixed fictional faults for the disposable loopback bridge, never app code."""
from __future__ import annotations

import socket
import ssl
import threading
import re
from urllib.parse import parse_qsl, urlsplit

PREFIX = 'fixture-fault-'
MAX_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
STALL_SECONDS = 5
CHECKS = [
    'malformed_json', 'malformed_shape', 'invalid_utf8',
    'oversized_declared', 'oversized_chunked', 'truncated_response',
    'response_timeout', 'search_cancellation', 'message_cancellation',
    'attachment_truncation', 'attachment_limit', 'attachment_stream_limit', 'attachment_timeout',
    'attachment_cancellation',
]
STALLED = {'response_timeout', 'search_cancellation', 'message_cancellation',
           'attachment_timeout', 'attachment_cancellation'}
CATALOG = {'schema_version': 1, 'checks': CHECKS, 'max_bytes': MAX_BYTES,
           'chunk_bytes': CHUNK_BYTES, 'stall_seconds': STALL_SECONDS,
           'scope': 'injected_loopback_bridge_faults'}


class Faults:
    def __init__(self, reader, account, message, attachment):
        if not all(isinstance(value, str) and re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', value) for value in (account, message, attachment)):
            raise ValueError('fault_target_refused')
        self.reader, self.account, self.message, self.attachment = reader, account, message, attachment
        self.issued = {case: 0 for case in CHECKS}
        self.disconnected = {case: threading.Event() for case in STALLED}
        self.lock = threading.Lock()

    def case(self, token):
        if not isinstance(token, str) or not token.startswith(PREFIX): return None
        case = token[len(PREFIX):]
        if case not in CHECKS: raise ValueError('fault_case_refused')
        return case

    def respond(self, handler, case, api):
        parsed = urlsplit(handler.path)
        if parsed.scheme or parsed.netloc or parsed.fragment: return False
        if case.startswith('attachment_'):
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            matches = parsed.path == '/api/v1/storage/download' and pairs == [('path', f'fixture/attachments/{self.attachment}.bin')]
        elif case == 'message_cancellation':
            matches = parsed.path == f'/api/v1/archived-emails/{self.message}' and not parsed.query
        elif case == 'search_cancellation':
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            query = dict(pairs)
            matches = parsed.path == '/api/v1/search' and len(query) == len(pairs) and set(query) == {'sources','keywords','page','limit','sort'} and all(query.get(key) == value for key,value in
                (('sources',self.account),('keywords','clockwork'),('page','1'),('limit','25'),('sort','date_desc')))
        else: matches = parsed.path == '/api/v1/ingestion-sources' and not parsed.query
        if not matches: return False
        with self.lock:
            self.issued[case] += 1
            if self.issued[case] != 1: raise ValueError('repeated_fault_refused')
        handler.close_connection = True
        payload = {'malformed_json': b'{', 'malformed_shape': b'{}', 'invalid_utf8': b'\xff'}.get(case, b'[')
        declared = len(payload)
        if case.startswith('attachment_'):
            status, data = api.raw(handler.path, self.reader)
            if status != 200 or not 2 < len(data) <= MAX_BYTES: raise ValueError('attachment_fault_control_refused')
            payload, declared = data[:1], len(data)
            if case == 'attachment_limit': declared += 1
        elif case in STALLED or case == 'truncated_response': declared = 128
        elif case == 'oversized_declared': declared = MAX_BYTES + 1
        handler.send_response(200)
        handler.send_header('Connection', 'close')
        handler.send_header('Content-Type', 'application/octet-stream' if case.startswith('attachment_') else 'application/json')
        if case in ('oversized_chunked', 'attachment_stream_limit'): handler.send_header('Transfer-Encoding', 'chunked')
        else: handler.send_header('Content-Length', str(declared))
        handler.end_headers()
        if case == 'oversized_chunked':
            remaining = MAX_BYTES + 1
            block = b' ' * CHUNK_BYTES
            while remaining:
                chunk = block[:min(remaining, CHUNK_BYTES)]
                handler.wfile.write(format(len(chunk), 'x').encode() + b'\r\n' + chunk + b'\r\n')
                handler.wfile.flush()
                remaining -= len(chunk)
            handler.wfile.write(b'0\r\n\r\n'); handler.wfile.flush()
        elif case == 'attachment_stream_limit':
            payload = data + b'!'
            handler.wfile.write(format(len(payload), 'x').encode() + b'\r\n' + payload + b'\r\n0\r\n\r\n'); handler.wfile.flush()
        elif case != 'oversized_declared':
            handler.wfile.write(payload); handler.wfile.flush()
        if case in STALLED:
            # The request body was already consumed. EOF/reset proves the
            # adapter stopped this live connection, rather than only a Future.
            handler.connection.settimeout(STALL_SECONDS)
            try:
                if handler.connection.recv(1) == b'': self.disconnected[case].set()
            except (ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
                self.disconnected[case].set()
            except (socket.timeout, ssl.SSLError): pass
        return True

    def verify(self):
        with self.lock:
            if any(count != 1 for count in self.issued.values()): raise ValueError('fault_coverage_incomplete')
        for event in self.disconnected.values():
            if not event.wait(STALL_SECONDS + 1): raise ValueError('fault_connection_not_stopped')
