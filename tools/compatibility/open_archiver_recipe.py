"""Explicit fictional Open Archiver adapter baseline and identical-image control."""
from __future__ import annotations

import argparse
import base64
import contextlib
from datetime import date
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import ssl
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlsplit

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import open_archiver_preflight as preflight, open_archiver_fixtures as fixtures, consumer, open_archiver_image, open_archiver_contracts, open_archiver_faults

runtime, contracts, metadata = preflight.runtime, preflight.contracts, preflight.metadata
require = preflight.require
MAX_WIRE = 2 * 1024 * 1024
CHECKS = ['sources', 'browse', 'paging', 'search', 'date_and_sort', 'message', 'attachment',
          'authentication', 'source_isolation', 'tls_verification', 'capability_refusals']
SCOPE = 'baseline_and_identical_image_adapter_control'
RECEIPT = {'schema_version': 3, 'expired_reader_refused': True, 'fault_checks': open_archiver_faults.CHECKS, 'server_version': '0.6.2', 'checks': CHECKS}
PHASE_RECEIPT = {'status': 'adapter_checks_passed', **RECEIPT, 'fixture_sources': 2, 'fixture_messages': 60, 'fixture_attachments': 9}
CONTEXT = {'reader_token', 'expired_reader_token', 'revoked_reader_token', 'own_source', 'other_source', 'own_message', 'own_attachment',
           'own_attachment_bytes', 'other_message', 'other_attachment_path', 'clockwork_message', 'oldest_message',
           'own_messages', 'server', 'ca_file', 'receipt', 'server_version'}
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'


CANDIDATE_SCOPE = 'baseline_and_reviewed_candidate_adapter_comparison'


RUN_LABEL = 'org.mailburrow.open-archiver-run'


class Docker(runtime.Docker):
    def __init__(self):
        super().__init__()
        self.run_scope = os.environ.get('MAILBURROW_OA_RUN_SCOPE')
        require(self.run_scope is None or re.fullmatch('[0-9a-f]{32}', self.run_scope) is not None, 'open_archiver_run_scope_refused')

    def call(self, *args, **options):
        if args[:2] == ('container', 'create') and self.run_scope is not None:
            args = (*args[:2], '--label', RUN_LABEL + '=' + self.run_scope, *args[2:])
        return super().call(*args, **options)


def selected_settings(settings, candidate):
    preflight.validate_settings(settings)
    require(candidate in (None, '0.7.0'), 'open_archiver_candidate_refused')
    return settings if candidate is None else preflight.candidate_settings()


def receipt(settings): return {**RECEIPT, 'server_version': settings['version']}


def phase_receipt(settings): return {**PHASE_RECEIPT, 'server_version': settings['version']}


def token_ok(token):
    return isinstance(token, str) and (re.fullmatch('[0-9a-f]{64}', token) is not None or token == 'fixture-invalid-reader')


def allowed_read(method, target):
    if method != 'GET' or not isinstance(target, str) or len(target) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in target) or re.search(r'%(?![0-9a-fA-F]{2})', target): return False
    try:
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or parsed.fragment or not target.startswith('/api/v1/'): return False
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=8)
        query = dict(pairs)
        if len(pairs) != len(query): return False
        path = parsed.path.removeprefix('/api/v1/')
        if path == 'ingestion-sources' or re.fullmatch('archived-emails/' + UUID, path): return not query
        if path == 'storage/download':
            return set(query) == {'path'} and re.fullmatch(r'fixture/attachments/' + UUID + r'\.bin', query['path']) is not None
        if re.fullmatch('archived-emails/ingestion-source/' + UUID, path):
            return set(query) == {'page', 'limit'} and query['page'] in {'1', '2', '3'} and query['limit'] == '25'
        if path != 'search' or not {'keywords', 'sources', 'page', 'limit', 'sort'} <= set(query) or set(query) - {'keywords', 'sources', 'page', 'limit', 'sort', 'dateFrom', 'dateTo'}: return False
        if re.fullmatch(UUID, query['sources']) is None or query['page'] not in {'1', '2', '3'} or query['limit'] != '25' or query['sort'] not in {'date_asc', 'date_desc'} or len(query['keywords']) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in query['keywords']): return False
        for key in ('dateFrom', 'dateTo'):
            if key in query and date.fromisoformat(query[key]).isoformat() != query[key]: return False
        return True
    except (ValueError, TypeError): return False


class Api:
    def __init__(self, sandbox): self.sandbox = sandbox

    def raw(self, target, token):
        require(allowed_read('GET', target) and token_ok(token), 'open_archiver_request_refused')
        raw = self.sandbox.docker.call('exec', '-i', self.sandbox.ids['transport'], 'curl', '--disable', '--silent', '--show-error',
            '--noproxy', '*', '--proto', '=http', '--max-time', '10', '--max-filesize', str(MAX_WIRE), '--max-redirs', '0',
            '--request', 'GET', '--config', '-', '--write-out', '\n%{http_code}', 'http://127.0.0.1:3000' + target,
            data=f'header = "X-API-KEY: {token}"\n'.encode())
        require(4 <= len(raw) <= MAX_WIRE + 4 and raw[-4:-3] == b'\n' and raw[-3:].isdigit(), 'open_archiver_response_refused')
        return int(raw[-3:]), raw[:-4]


@contextlib.contextmanager
def tls_bridge(api, directory, tokens, *, faults=None):
    require(len(tokens) == 4 and all(token_ok(token) for token in tokens), 'open_archiver_context_refused')
    cert, key, config = directory / 'ca.pem', directory / 'tls-key.pem', directory / 'openssl.cnf'
    config.write_text('[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=localhost\n[v3]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyEncipherment,keyCertSign,cRLSign\n')
    runtime.execute(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-config', str(config), '-keyout', str(key), '-out', str(cert)])
    key.chmod(0o600)
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        def handle_error(self, request, client_address): pass
    class Proxy(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args): pass
        def setup(self):
            super().setup(); self.connection.settimeout(15)
        def do_GET(self):
            try:
                keys = self.headers.get_all('X-API-KEY', [])
                if len(keys) != 1 or self.headers.get('Transfer-Encoding') is not None or self.headers.get('Content-Length', '0') != '0' or not allowed_read(self.command, self.path):
                    self.send_error(403); return
                token = keys[0]
                case = faults.case(token) if faults is not None else None
                if case is not None:
                    if faults.respond(self, case, api): return
                    token = faults.reader
                if token not in tokens:
                    self.send_error(403); return
                status, body = api.raw(self.path, token)
                self.send_response(status)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Content-Type', 'application/octet-stream' if '/storage/download?' in self.path else 'application/json')
                self.end_headers(); self.wfile.write(body)
            except (OSError, ValueError, http.client.HTTPException, runtime.RecipeError): self.close_connection = True
    reserved = {22, 8000, 8001, 8080, 8081, 8082, 8083, 8085, 9222, 31460, 50002}
    for _ in range(8):
        server = Server(('127.0.0.1', 0), Proxy)
        if server.server_port not in reserved: break
        server.server_close()
    else: raise runtime.RecipeError('open_archiver_bridge_port_refused')
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key); server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try: yield 'https://127.0.0.1:' + str(server.server_port), cert
        finally: server.shutdown(); thread.join(timeout=5)
    finally: server.server_close()


def expiry_probe(sandbox, api, credentials, reader):
    """Set a short future deadline on a separate fixture, then let PostgreSQL time advance."""
    token = credentials['expiry']
    digest = hashlib.sha256(token.encode()).hexdigest()
    require(reader['id'] == fixtures.identifier('reader', 1), 'open_archiver_expiry_owner_refused')
    where = f"name='fixture-expiry' AND user_id='{reader['id']}' AND key_hash='{digest}'"
    # Bind the observation to both row identity and the original expiry timestamp.
    identity = "id::text || '/' || extract(epoch from expires_at)::text"
    record = sandbox.sql(f"UPDATE public.api_keys SET expires_at=NOW()+INTERVAL '15 seconds' "
                         f"WHERE {where} AND expires_at>NOW() RETURNING {identity};").strip()
    require(re.fullmatch(rb'[0-9a-f-]+/[0-9]+(?:\.[0-9]+)?', record), 'open_archiver_expiry_fixture_refused')
    path = '/api/v1/ingestion-sources'
    status, body = api.raw(path, token)
    require(status == 200, 'open_archiver_expiry_positive_failed')
    sources = metadata.decode_json(body)
    require(isinstance(sources, list) and len(sources) == 1 and sources[0]['id'] == reader['source'],
            'open_archiver_expiry_scope_refused')
    query = (f"SELECT {identity} || CASE WHEN expires_at > clock_timestamp() THEN '/live' ELSE '/expired' END "
             f"FROM public.api_keys WHERE {where};")
    live, expired = record + b'/live', record + b'/expired'
    require(sandbox.sql(query).strip() == live, 'open_archiver_expiry_window_missed')
    deadline = time.monotonic() + 25
    while True:
        time.sleep(1)
        observed = sandbox.sql(query).strip()
        require(observed in (live, expired) and time.monotonic() <= deadline, 'open_archiver_expiry_unverified')
        if observed == expired:
            break
    # Allow for server timestamp rounding. Never retry or accept a successful expired read.
    time.sleep(2)
    require(api.raw(path, token)[0] == 401 and api.raw(path, credentials['reader'])[0] == 200
            and sandbox.sql(query).strip() == expired, 'open_archiver_expiry_refused')


def seed(sandbox, value):
    require(contracts.digest(value) == contracts.digest(fixtures.data()), 'open_archiver_fixture_refused')
    credentials = {role: secrets.token_hex(32) for role in ('reader', 'other', 'revoked', 'expiry')}
    require(len(set(credentials.values())) == 4, 'open_archiver_credentials_refused')
    readers = [{'id': fixtures.identifier('reader', n), 'name': 'fixture-reader-' + str(n), 'source': fixtures.identifier('source', n)} for n in (1, 2)]
    script = Path(__file__).with_name('open_archiver_seed.cjs').read_text()
    result = metadata.decode_json(sandbox.docker.call('exec', '-i', sandbox.ids['app'], 'node', '-e', script,
        data=json.dumps({'value': value, 'credentials': credentials, 'readers': readers}).encode(), timeout=60))
    require(contracts.digest(result) == contracts.digest({'sources': 2, 'messages': 60, 'attachments': 9, 'files': 69, 'readers': 2, 'keys': 4, 'documents': 60}), 'open_archiver_seed_refused')
    api = Api(sandbox)
    for role, n, count in (('reader', 1, 40), ('other', 2, 20), ('revoked', 1, 40)):
        source = fixtures.identifier('source', n)
        status, body = api.raw('/api/v1/ingestion-sources', credentials[role]); sources = metadata.decode_json(body)
        require(status == 200 and isinstance(sources, list) and len(sources) == 1 and sources[0]['id'] == source and sources[0]['preserveOriginalFile'] is False, 'open_archiver_reader_refused')
        status, body = api.raw('/api/v1/archived-emails/ingestion-source/' + source + '?page=1&limit=25', credentials[role]); page = metadata.decode_json(body)
        expected_ids = {m['id'] for m in value['messages'] if m['source'] == source}
        require(status == 200 and type(page['total']) is int and page['total'] == count and len(page['items']) == min(25, count) and all(m['id'] in expected_ids for m in page['items']), 'open_archiver_positive_control_refused')
        attachment, file = fixtures.sample(value, n)
        require(api.raw('/api/v1/archived-emails/' + attachment['message'], credentials[role])[0] == 200, 'open_archiver_positive_control_refused')
        status, body = api.raw('/api/v1/storage/download?path=' + attachment['path'], credentials[role])
        require(status == 200 and body == base64.b64decode(file['content']), 'open_archiver_positive_control_refused')
        status, body = api.raw('/api/v1/search?keywords=&sources=' + source + '&page=1&limit=25&sort=date_desc', credentials[role]); page = metadata.decode_json(body)
        require(status == 200 and type(page['total']) is int and page['total'] == count and len(page['hits']) == min(25, count) and all(m['id'] in expected_ids for m in page['hits']), 'open_archiver_positive_control_refused')
        if role == 'other':
            status, body = api.raw('/api/v1/search?keywords=wholesale&sources=' + source + '&page=1&limit=25&sort=date_desc', credentials[role]); page = metadata.decode_json(body)
            require(status == 200 and page['total'] > 0 and bool(page['hits']) and all(m['id'] in expected_ids for m in page['hits']), 'open_archiver_positive_control_refused')
    expiry_probe(sandbox, api, credentials, readers[0])
    digest = hashlib.sha256(credentials['revoked'].encode()).hexdigest()
    require(sandbox.sql("DELETE FROM public.api_keys WHERE key_hash='" + digest + "' RETURNING name;") == b'fixture-revoked\n', 'open_archiver_revocation_refused')
    require(api.raw('/api/v1/ingestion-sources', credentials['revoked'])[0] == 401, 'open_archiver_revocation_refused')
    own, own_file = fixtures.sample(value, 1); other, _ = fixtures.sample(value, 2)
    return {'server_version': sandbox.settings['version'], 'reader_token': credentials['reader'], 'expired_reader_token': credentials['expiry'], 'revoked_reader_token': credentials['revoked'], 'own_source': readers[0]['source'], 'other_source': readers[1]['source'],
            'own_message': own['message'], 'own_attachment': own['id'], 'own_attachment_bytes': own_file['content'],
            'other_message': other['message'], 'other_attachment_path': other['path'], 'clockwork_message': fixtures.identifier('message', 23),
            'oldest_message': fixtures.identifier('message', 16), 'own_messages': [fixtures.identifier('message', n) for n in range(1, 41)]}


def execution_inputs(settings, candidate=None):
    source, _ = consumer.load_contracts()
    files = [Path(__file__), Path(fixtures.__file__), Path(fixtures.demo.__file__), metadata.ROOT / 'tools/export_demo_eml.py',
             Path(__file__).with_name('open_archiver_seed.cjs'), metadata.ROOT / 'test/integration/backends/open_archiver_live_test.dart',
             Path(open_archiver_faults.__file__), metadata.ROOT / 'test/integration/backends/open_archiver_fault_checks.dart',
             Path(open_archiver_image.__file__), Path(open_archiver_contracts.__file__),
             open_archiver_image.CONFIG, open_archiver_contracts.CONFIG, open_archiver_contracts.SNAPSHOT,
             metadata.ROOT / 'pubspec.yaml', metadata.ROOT / 'pubspec.lock', *sorted((metadata.ROOT / 'lib').rglob('*.dart'))]
    require(all(not path.is_symlink() and path.resolve().is_relative_to(metadata.ROOT.resolve()) for path in files), 'open_archiver_input_refused')
    return contracts.digest({'bootstrap': preflight.inputs(settings), 'selected_profile': selected_settings(settings, candidate), 'fault_catalog': open_archiver_faults.CATALOG, 'fixture': fixtures.data(), 'adapter_sources': source['adapter_sources'],
                             'code': {str(path.relative_to(metadata.ROOT)): contracts.byte_digest(path.read_bytes()) for path in files}})


def check_adapter(sandbox, context, flutter):
    settings = sandbox.settings
    context = dict(context)
    require(set(context) == CONTEXT - {'server', 'ca_file', 'receipt'}, 'open_archiver_context_refused')
    faults = open_archiver_faults.Faults(context['reader_token'], context['own_source'], context['own_message'], context['own_attachment'])
    with tempfile.TemporaryDirectory(prefix='mailburrow-oa-adapter-') as temporary:
        directory = Path(temporary)
        with tls_bridge(Api(sandbox), directory, {context['reader_token'], context['revoked_reader_token'], context['expired_reader_token'], 'fixture-invalid-reader'}, faults=faults) as (url, cert):
            context.update(server=url, ca_file=str(cert), receipt=str(directory / 'receipt.json'))
            require(set(context) == CONTEXT, 'open_archiver_context_refused')
            path = directory / 'context.json'; path.write_text(json.dumps(context)); path.chmod(0o600)
            environment = runtime.adapter_environment(); environment['MAILBURROW_OA_CONTEXT'] = str(path)
            runtime.execute([flutter, 'test', '--no-pub', 'test/integration/backends/open_archiver_live_test.dart'], timeout=240, env=environment, cwd=metadata.ROOT)
            require(contracts.digest(metadata.load_json(directory / 'receipt.json')) == contracts.digest(receipt(settings)), 'open_archiver_receipt_refused')
            faults.verify()
    return phase_receipt(settings)


def phase(docker, flutter, settings):
    sandbox = preflight.Sandbox(docker, settings, allow_candidate=settings['version'] == '0.7.0')
    try:
        stage = 'startup'
        sandbox.start()
        stage = 'fixture'
        context = seed(sandbox, fixtures.data())
        stage = 'adapter'
        return check_adapter(sandbox, context, flutter)
    except runtime.RecipeError as error:
        if error.code.startswith('open_archiver_expiry_'):
            stage = 'expiry'
        raise runtime.RunFailure('open_archiver_adapter_failed', 'local', stage, False) from None
    finally:
        sandbox.cleanup()


def run(flutter, settings, candidate=None):
    selected = selected_settings(settings, candidate)
    fingerprint = execution_inputs(settings, candidate); docker = Docker(); preflight.images(docker, settings)
    if candidate is not None: preflight.images(docker, selected, allow_candidate=True)
    phases = {}
    for name, profile in (('baseline', settings), ('candidate' if candidate is not None else 'identical_image_control', selected)):
        stage = 'inputs'
        try:
            require(execution_inputs(preflight.config(), candidate) == fingerprint, 'open_archiver_inputs_changed')
            stage = 'execution'; result = phase(docker, flutter, profile)
            require(contracts.digest(result) == contracts.digest(phase_receipt(profile)), 'open_archiver_receipt_refused')
            stage = 'inputs'; require(execution_inputs(preflight.config(), candidate) == fingerprint, 'open_archiver_inputs_changed')
            phases[name] = result
        except (runtime.RecipeError, OSError, KeyError, ValueError, TypeError, StopIteration, http.client.HTTPException) as error:
            if isinstance(error, runtime.RunFailure):
                stage = error.stage
            raise runtime.RunFailure('open_archiver_adapter_failed', name, stage, 'baseline' in phases) from None
    return {'schema_version': 3, 'backend_id': 'open-archiver', 'version': settings['version'], 'scope': CANDIDATE_SCOPE if candidate else SCOPE, 'candidate_version': candidate,
            'structural_review': open_archiver_contracts.review()['comparison'] if candidate else None,
            'status': 'adapter_checks_passed', 'inputs_digest': fingerprint, 'phases': phases, 'cleanup': 'completed',
            'compatibility': 'untested', 'candidate_version_tested': candidate is not None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--run', action='store_true'); parser.add_argument('--flutter', default='flutter')
    parser.add_argument('--candidate', choices=['0.7.0'])
    args = parser.parse_args(argv); previous = {}
    try:
        settings = preflight.config()
        selected_settings(settings, args.candidate)
        if not args.run:
            print(json.dumps({'status': 'not_executed', 'scope': CANDIDATE_SCOPE if args.candidate else SCOPE, 'candidate_version': args.candidate, 'compatibility': 'untested', 'candidate_version_tested': False})); return 0
        flutter = shutil.which(args.flutter); require(flutter is not None, 'flutter_unavailable')
        def interrupted(signum, frame): raise runtime.RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        print(json.dumps(run(flutter, settings, args.candidate), sort_keys=True)); return 0
    except (runtime.RecipeError, metadata.ValidationError, OSError, KeyError, ValueError, TypeError, http.client.HTTPException) as error:
        detail = {'phase': error.phase_name, 'stage': error.stage, 'baseline_passed': error.baseline_passed} if isinstance(error, runtime.RunFailure) else {}
        print(json.dumps({'status': 'infrastructure_failed', 'error': 'open_archiver_adapter_failed', 'compatibility': 'untested', **detail})); return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
