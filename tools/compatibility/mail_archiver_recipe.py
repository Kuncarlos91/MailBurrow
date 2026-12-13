"""Fresh fictional Mail-Archiver baseline/control or reviewed candidate checks."""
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
from compatibility import mail_archiver_fixtures as fixtures, mail_archiver_preflight as preflight, mail_archiver_faults, consumer

runtime, contracts, metadata = preflight.runtime, preflight.contracts, preflight.metadata
MAX_WIRE = 2 * 1024 * 1024
TRANSPORT_IMAGE = 'curlimages/curl@sha256:3b8fde20978e330b401837f24b871ebe2c8d14ff7f07b87990bcd832588a1a75'
PROXY_NAMES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'FTP_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'all_proxy', 'ftp_proxy', 'no_proxy')
CHECKS = ['accounts', 'folders', 'browse', 'paging', 'search', 'message', 'attachment', 'stats', 'authentication', 'account_isolation', 'tls_verification']
SCOPE = 'baseline_and_identical_image_adapter_control'
CANDIDATE_SCOPE = 'baseline_and_reviewed_candidate_adapter_comparison'
RUN_LABEL = 'org.mailburrow.mail-archiver-run'
CANDIDATES = {'2611.3': {'version': '2611.3', 'release_id': 459216810, 'prerelease': False,
                       'source_commit': 'c9c3a9604810949f587472316476a2f38d9da5ee',
                       'image': 's1t5/mailarchiver@sha256:642fb37f25ef87778a3e69364993c0c8d639079c481560c4398df2fc04641211',
                       'image_config': 'sha256:e108449f0c09443912ba1394e276e711157cc7cb98c41b16bc4f9e313064e505', 'uid': 1654}}
CONTEXT = {'reader_token', 'expired_reader_token', 'revoked_reader_token', 'own_account', 'other_account', 'own_message', 'own_attachment',
           'own_attachment_bytes', 'other_message', 'other_attachment', 'server', 'ca_file', 'receipt', 'server_version'}


def require(condition, code): preflight.require(condition, code)


class Docker(runtime.Docker):
    def __init__(self):
        super().__init__()
        self.run_scope = os.environ.get('MAILBURROW_MA_RUN_SCOPE')
        require(self.run_scope is None or re.fullmatch('[0-9a-f]{32}', self.run_scope) is not None, 'adapter_run_scope_refused')

    def call(self, *args, **options):
        if args[:2] == ('container', 'create') and self.run_scope is not None:
            args = (*args[:2], '--label', RUN_LABEL + '=' + self.run_scope, *args[2:])
        return super().call(*args, **options)


def candidates():
    value = metadata.load_json(metadata.ROOT / 'config/mail-archiver-adapter-candidates.json')
    expected = {'schema_version': 1, 'backend_id': 'mail-archiver', 'candidates': CANDIDATES}
    require(contracts.digest(value) == contracts.digest(expected), 'adapter_candidate_identity_refused')
    return value


def version_settings(baseline, version):
    require(contracts.digest(baseline) == contracts.digest(preflight.config()), 'adapter_profile_refused')
    reviewed = candidates()['candidates']
    require(version == baseline['version'] or version in reviewed, 'adapter_candidate_identity_refused')
    if version == baseline['version']: return baseline
    selected = reviewed[version]
    return {**baseline, 'version': version, 'source_commit': selected['source_commit'], 'scope': CANDIDATE_SCOPE,
            'app': {key: selected[key] for key in ('image', 'image_config', 'uid')}}


def validate_settings(settings):
    baseline = preflight.config()
    require(any(contracts.digest(settings) == contracts.digest(version_settings(baseline, version))
                for version in (baseline['version'], *CANDIDATES)), 'adapter_profile_refused')


def receipt(version):
    require(version in ('2611.2', *CANDIDATES), 'adapter_profile_refused')
    return {'schema_version': 4, 'expired_reader_refused': True, 'server_version': version, 'checks': CHECKS, 'fault_checks': mail_archiver_faults.CHECKS}


def phase_receipt(settings):
    return {'status': 'adapter_checks_passed', 'server_version': settings['version'], 'checks': CHECKS, 'fault_checks': mail_archiver_faults.CHECKS,
            'expired_reader_refused': True, 'fixture_accounts': 2, 'fixture_messages': 60, 'fixture_attachments': 9}


def transport_config():
    value = metadata.load_json(metadata.ROOT / 'config/mail-archiver-adapter-transport.json')
    expected = {'schema_version': 1, 'image': TRANSPORT_IMAGE, 'image_config': 'sha256:08dd5420892159260217f973364bd3df88e44ef92df38aa7b489ff2c78d3fe77',
                'platform': 'linux/amd64', 'version': '8.23.0', 'uid': 100, 'gid': 101, 'source': 'https://github.com/curl/curl-container'}
    require(contracts.digest(value) == contracts.digest(expected), 'adapter_transport_identity_refused')
    return value


def prepare_images(docker, settings):
    validate_settings(settings)
    preflight.images(docker, preflight.config())
    if settings['version'] != '2611.2':
        identity = settings['app']
        docker.call('pull', '--platform', settings['platform'], identity['image'], timeout=180)
        value = docker.inspect('image', identity['image'])
        require(value['Os'] == 'linux' and value['Architecture'] == 'amd64' and value['Id'] == identity['image_config'] and
                value['Config'].get('Labels', {}).get('org.opencontainers.image.revision') == settings['source_commit'] and
                value['Config'].get('Labels', {}).get('org.opencontainers.image.source') == 'https://github.com/s1t5/mail-archiver', 'adapter_candidate_identity_refused')
    transport = transport_config()
    docker.call('pull', '--platform', 'linux/amd64', TRANSPORT_IMAGE, timeout=180)
    image = docker.inspect('image', TRANSPORT_IMAGE)
    require(image['Os'] == 'linux' and image['Architecture'] == 'amd64' and image['Id'] == transport['image_config'] and
            image['Config']['Labels'].get('version') == transport['version'] and image['Config']['Labels'].get('org.opencontainers.image.source') == transport['source'], 'adapter_transport_identity_refused')


class AdapterSandbox(preflight.Sandbox):
    def __init__(self, docker, settings):
        validate_settings(settings)
        # The empty preflight stays baseline-only. Its initializer allocates only
        # ownership names; select an exact reviewed profile before provisioning.
        super().__init__(docker, preflight.config())
        self.settings = settings
        self.transport = transport_config()
        self.transport_name = 'mailburrow-ma-' + self.nonce + '-transport'
        self.transport_started = False

    def create(self, role, network, environment, mounts, command=()):
        # Override Docker client proxy defaults before any untrusted process starts.
        if role == 'app':
            environment = {**environment, 'Metrics__Enabled': 'false', 'RawMessages__FileSystem__OrphanCleanupEnabled': 'false'}
        return super().create(role, network, {**environment, **{name: '' for name in PROXY_NAMES}}, mounts, command)

    def start(self):
        super().start()
        self.transport_started = True
        environment = [value for name in PROXY_NAMES for value in ('--env', name + '=')]
        self.docker.call('container', 'create', '--name', self.transport_name, '--label', preflight.LABEL + '=' + self.nonce,
                         '--platform', 'linux/amd64', '--pull', 'never', '--network', 'container:' + self.ids['database'],
                         '--user', '100:101', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                         '--no-healthcheck', '--log-driver', 'none', '--memory', '64m', '--cpus', '0.25', '--pids-limit', '64',
                         '--ulimit', 'core=0', *environment, '--entrypoint', 'sleep', TRANSPORT_IMAGE, '600')
        self.docker.call('container', 'start', self.transport_name)
        value = self.docker.inspect('container', self.transport_name); host = value['HostConfig']
        require(re.fullmatch('[0-9a-f]{64}', value['Id']) is not None and value['Config']['Labels'].get(preflight.LABEL) == self.nonce and
                value['Image'] == self.transport['image_config'] and value['Config']['Image'] == TRANSPORT_IMAGE and value['Config']['User'] == '100:101' and
                host['NetworkMode'] == 'container:' + self.ids['database'] and not host['PortBindings'] and host['ReadonlyRootfs'] and
                not host['Privileged'] and not host['Binds'] and host['CapDrop'] == ['ALL'] and not host['CapAdd'] and
                'no-new-privileges' in host['SecurityOpt'] and not value['Mounts'], 'adapter_transport_isolation_refused')
        self.ids['transport'] = value['Id']
        version = self.docker.call('exec', self.ids['transport'], 'curl', '--version').decode().splitlines()[0]
        require(version.startswith('curl ' + self.transport['version'] + ' '), 'adapter_transport_identity_refused')

    def cleanup(self):
        failed = False
        try:
            if self.transport_started and self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + self.transport_name + '$').strip():
                value = self.docker.inspect('container', self.transport_name)
                require(value['Config']['Labels'].get(preflight.LABEL) == self.nonce and value['Config']['Image'] == TRANSPORT_IMAGE and
                        value['Name'] == '/' + self.transport_name and re.fullmatch('[0-9a-f]{64}', value['Id']) is not None, 'adapter_transport_cleanup_refused')
                self.docker.call('container', 'rm', '--force', '--volumes', value['Id'])
                require(not self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + self.transport_name + '$').strip(), 'adapter_transport_cleanup_refused')
        except (runtime.RecipeError, ValueError, TypeError, KeyError): failed = True
        try: super().cleanup()
        except (runtime.RecipeError, ValueError, TypeError, KeyError): failed = True
        require(not failed, 'adapter_transport_cleanup_refused')


def allowed_read(method, target):
    if method != 'GET' or not isinstance(target, str) or len(target) > 2048 or any(ord(c) < 32 for c in target) or re.search(r'%(?![0-9a-fA-F]{2})', target): return False
    try: parsed = urlsplit(target)
    except ValueError: return False
    if parsed.scheme or parsed.netloc or parsed.fragment: return False
    number = r'[1-9][0-9]{0,8}'
    if parsed.path in ('/api/v1/accounts', '/api/v1/stats') or re.fullmatch(r'/api/v1/(?:accounts/' + number + r'/folders|emails/' + number + r'(?:/attachments/' + number + r')?)', parsed.path):
        return not parsed.query
    if parsed.path != '/api/v1/emails': return False
    # Dart serializes an empty query value as the bare key (q, not q=).
    if any(not part or '=' not in part and part not in ('q', 'folder') for part in parsed.query.split('&')): return False
    try: pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=False, errors='strict')
    except (ValueError, UnicodeError): return False
    query = dict(pairs)
    if len(query) != len(pairs) or not {'q', 'page', 'pageSize'} <= set(query) or set(query) - {'accountId', 'q', 'page', 'pageSize', 'folder', 'from', 'to', 'direction', 'sortBy', 'sortOrder'}: return False
    if not re.fullmatch(r'[1-9][0-9]?', query['page']) or query['pageSize'] != '25': return False
    if 'accountId' in query and not re.fullmatch(number, query['accountId']): return False
    if len(query['q']) > 256 or len(query.get('folder', '')) > 256 or any(ord(c) < 32 for value in query.values() for c in value): return False
    if query.get('direction', '') not in ('', 'incoming', 'outgoing') or query.get('sortBy', 'sentDate') not in ('sentDate', 'receivedDate', 'subject', 'from', 'to') or query.get('sortOrder', 'desc') not in ('asc', 'desc'): return False
    try:
        for key in ('from', 'to'):
            if key in query:
                if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', query[key]): return False
                date.fromisoformat(query[key])
    except ValueError: return False
    return True


class Api:
    def __init__(self, sandbox): self.sandbox = sandbox

    def raw(self, method, target, token):
        require(allowed_read(method, target) and isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{11,100}', token), 'adapter_bridge_request_refused')
        header = f'header = "Authorization: Bearer {token}"\n'.encode()
        raw = self.sandbox.docker.call('exec', '-i', self.sandbox.ids['transport'], 'curl', '--disable', '--silent', '--show-error',
                                      '--noproxy', '*', '--proto', '=http', '--max-time', '10', '--max-filesize', str(MAX_WIRE),
                                      '--max-redirs', '0', '--request', 'GET', '--config', '-', '--write-out', '\n%{http_code}',
                                      'http://127.0.0.1:5000' + target, data=header)
        require(len(raw) <= MAX_WIRE + 4 and len(raw) >= 4 and raw[-4:-3] == b'\n' and raw[-3:].isdigit(), 'adapter_bridge_response_refused')
        return int(raw[-3:]), raw[:-4]


@contextlib.contextmanager
def tls_bridge(api, directory, tokens, *, faults=None):
    require(len(tokens) == 4 and all(re.fullmatch('[A-Za-z0-9_-]{11,100}', token) for token in tokens), 'adapter_context_refused')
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
                authorization = self.headers.get_all('Authorization', [])
                token = authorization[0].removeprefix('Bearer ') if len(authorization) == 1 and authorization[0].startswith('Bearer ') else None
                if self.headers.get('Transfer-Encoding') is not None or self.headers.get('Content-Length', '0') != '0' or not allowed_read(self.command, self.path):
                    self.send_error(403); return
                case = faults.case(token) if faults is not None else None
                if case is not None:
                    if faults.respond(self, case, api): return
                    token = faults.reader
                if token not in tokens:
                    self.send_error(403); return
                status, body = api.raw('GET', self.path, token)
                self.send_response(status)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Content-Type', 'application/octet-stream' if '/attachments/' in self.path else 'application/json')
                self.end_headers(); self.wfile.write(body)
            except (OSError, ValueError, http.client.HTTPException, runtime.RecipeError): self.close_connection = True
    reserved = {22, 8000, 8001, 8080, 8081, 8082, 8083, 8085, 9222, 31460, 50002}
    for _ in range(8):
        server = Server(('127.0.0.1', 0), Proxy)
        if server.server_port not in reserved: break
        server.server_close()
    else: raise runtime.RecipeError('adapter_bridge_port_refused')
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key); server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try: yield 'https://127.0.0.1:' + str(server.server_port), cert
        finally: server.shutdown(); thread.join(timeout=5)
    finally: server.server_close()


def expiry_probe(sandbox, api, credentials):
    """Let a separate fictional key expire on the real database clock."""
    token = 'ma_' + secrets.token_urlsafe(32)
    require(token not in credentials.values() and re.fullmatch('ma_[A-Za-z0-9_-]{11,90}', token),
            'expiry_identity_refused')
    digest = hashlib.sha256(token.encode()).hexdigest()
    owner = hashlib.sha256(credentials['reader'].encode()).hexdigest()
    created = sandbox.sql(f"""INSERT INTO mail_archiver."ApiKeys"
        ("UserId","Name","KeyPrefix","KeyHash","CreatedAt","ExpiresAt")
        SELECT "UserId",'fixture-expiry','{token[:11]}','{digest}',NOW(),NOW()+INTERVAL '15 seconds'
        FROM mail_archiver."ApiKeys" WHERE "KeyHash"='{owner}' AND "Name"='fixture-reader'
        AND "RevokedAt" IS NULL AND "ExpiresAt">NOW() RETURNING "Id";""").strip()
    require(created.isdigit(), 'expiry_fixture_refused')
    status, raw = api.raw('GET', '/api/v1/accounts', token)
    require(status == 200, 'expiry_positive_control_failed')
    accounts = metadata.decode_json(raw)
    require(isinstance(accounts, list) and len(accounts) == 1 and str(accounts[0]['id']) == '1',
            'expiry_scope_refused')
    # A missing, revoked or replaced key must never satisfy the expiry test.
    state = f"""SELECT CASE WHEN "ExpiresAt" > clock_timestamp() THEN 'live' ELSE 'expired' END
        FROM mail_archiver."ApiKeys" WHERE "KeyHash"='{digest}' AND "Id"={int(created)}
        AND "RevokedAt" IS NULL AND "ExpiresAt"="CreatedAt"+INTERVAL '15 seconds';"""
    require(sandbox.sql(state).strip() == b'live', 'expiry_window_missed')
    deadline = time.monotonic() + 25
    while True:
        time.sleep(1)
        observed = sandbox.sql(state).strip()
        require(observed in (b'live', b'expired') and time.monotonic() <= deadline, 'expiry_unverified')
        if observed == b'expired':
            break
    require(api.raw('GET', '/api/v1/accounts', token)[0] == 401
            and api.raw('GET', '/api/v1/accounts', credentials['reader'])[0] == 200
            and sandbox.sql(state).strip() == b'expired', 'expiry_refusal_unverified')
    return token


def seed(sandbox, value):
    credentials = {role: 'ma_' + secrets.token_urlsafe(32) for role in ('reader', 'other', 'revoked')}
    counts = metadata.decode_json(sandbox.sql(fixtures.seed_sql(value, credentials, version=sandbox.settings['version'])))
    require(contracts.digest(counts) == contracts.digest({'accounts': 2, 'messages': 60, 'attachments': 9, 'memberships': 2, 'keys': 3}), 'adapter_fixture_readiness_refused')
    api = Api(sandbox)
    for role, account, count, attachment_count in (('reader', '1', 40, 6), ('other', '2', 20, 3), ('revoked', '1', 40, 6)):
        status, raw = api.raw('GET', '/api/v1/accounts', credentials[role])
        accounts = metadata.decode_json(raw)
        require(status == 200 and isinstance(accounts, list) and len(accounts) == 1 and str(accounts[0]['id']) == account, 'adapter_fixture_readiness_refused')
        status, raw = api.raw('GET', '/api/v1/stats', credentials[role]); stats = metadata.decode_json(raw)
        require(status == 200 and all(type(stats[key]) is int and stats[key] == expected for key, expected in (('emails', count), ('accounts', 1), ('attachments', attachment_count))), 'adapter_fixture_readiness_refused')
    status, raw = api.raw('GET', '/api/v1/accounts/2/folders', credentials['other'])
    folders = metadata.decode_json(raw)
    require(status == 200 and isinstance(folders, list) and bool(folders), 'adapter_positive_control_refused')
    status, raw = api.raw('GET', '/api/v1/emails?accountId=2&q&page=1&pageSize=25', credentials['other'])
    page = metadata.decode_json(raw)
    require(status == 200 and type(page['totalItems']) is int and page['totalItems'] == 20 and isinstance(page['items'], list) and
            all(type(row['id']) is int for row in page['items']) and {row['id'] for row in page['items']} == set(range(41, 61)), 'adapter_positive_control_refused')
    own, own_content = fixtures.sample(value, 1); other, other_content = fixtures.sample(value, 2)
    for attachment, content, token in ((own, own_content, credentials['reader']), (other, other_content, credentials['other'])):
        target = f"/api/v1/emails/{attachment['message_id']}"
        require(api.raw('GET', target, token)[0] == 200, 'adapter_positive_control_refused')
        status, raw = api.raw('GET', target + f"/attachments/{attachment['id']}", token)
        require(status == 200 and raw == base64.b64decode(content['content']), 'adapter_positive_control_refused')
    digest = hashlib.sha256(credentials['revoked'].encode()).hexdigest()
    require(sandbox.sql('UPDATE mail_archiver."ApiKeys" SET "RevokedAt"=NOW() WHERE "KeyHash"=\'' + digest + '\' RETURNING "Id";').strip().isdigit(), 'adapter_revocation_refused')
    require(api.raw('GET', '/api/v1/accounts', credentials['revoked'])[0] == 401, 'adapter_revocation_refused')
    expired = expiry_probe(sandbox, api, credentials)
    return {'expired_reader_token': expired, 'server_version': sandbox.settings['version'], 'reader_token': credentials['reader'], 'revoked_reader_token': credentials['revoked'], 'own_account': '1', 'other_account': '2',
            'own_message': str(own['message_id']), 'own_attachment': str(own['id']), 'own_attachment_bytes': own_content['content'],
            'other_message': str(other['message_id']), 'other_attachment': str(other['id'])}


def execution_inputs(settings, candidate=None):
    selected = version_settings(settings, candidate if candidate is not None else settings['version'])
    source, _ = consumer.load_contracts()
    return {'bootstrap': preflight.inputs(settings), 'selected_profile': contracts.digest(selected), 'candidates': contracts.digest(candidates()),
            'fault_catalog': contracts.digest(mail_archiver_faults.CATALOG),
            'transport': contracts.digest(transport_config()), 'fixture': contracts.digest(fixtures.data()),
            'adapter_sources': contracts.digest(source['adapter_sources']),
            'code': contracts.digest({name: contracts.byte_digest(path.read_bytes()) for name, path in
                                     {'recipe': Path(__file__), 'fixtures': Path(fixtures.__file__),
                                      'faults': Path(mail_archiver_faults.__file__),
                                      'fault_harness': metadata.ROOT / 'test/integration/backends/mail_archiver_fault_checks.dart',
                                      'harness': metadata.ROOT / 'test/integration/backends/mail_archiver_live_test.dart'}.items()})}


def check_adapter(sandbox, context, flutter):
    settings = sandbox.settings
    context = dict(context)
    require(set(context) == CONTEXT - {'server', 'ca_file', 'receipt'}, 'adapter_context_refused')
    faults = mail_archiver_faults.Faults(context['reader_token'], context['own_account'], context['own_message'], context['own_attachment'])
    with tempfile.TemporaryDirectory(prefix='mailburrow-ma-adapter-') as temporary:
        directory = Path(temporary)
        with tls_bridge(Api(sandbox), directory, {context['reader_token'], context['revoked_reader_token'], context['expired_reader_token'], 'fixture-invalid-reader'}, faults=faults) as (url, cert):
            context.update(server=url, ca_file=str(cert), receipt=str(directory / 'receipt.json'))
            require(set(context) == CONTEXT, 'adapter_context_refused')
            path = directory / 'context.json'; path.write_text(json.dumps(context)); path.chmod(0o600)
            environment = runtime.adapter_environment(); environment['MAILBURROW_MA_CONTEXT'] = str(path)
            runtime.execute([flutter, 'test', '--no-pub', 'test/integration/backends/mail_archiver_live_test.dart'], timeout=240, env=environment, cwd=metadata.ROOT)
            require(contracts.digest(metadata.load_json(directory / 'receipt.json')) == contracts.digest(receipt(settings['version'])), 'adapter_receipt_missing_or_invalid')
            faults.verify()
    return phase_receipt(settings)


def phase(docker, flutter, settings):
    sandbox = AdapterSandbox(docker, settings)
    try:
        sandbox.start(); context = seed(sandbox, fixtures.data())
        return check_adapter(sandbox, context, flutter)
    finally: sandbox.cleanup()


def run(flutter, settings, candidate=None):
    inputs = execution_inputs(settings, candidate); docker = Docker()
    selected = version_settings(settings, candidate if candidate is not None else settings['version'])
    profiles = {'baseline': settings, 'candidate' if candidate is not None else 'identical_image_control': selected}
    for profile in profiles.values(): prepare_images(docker, profile)
    phases = {}
    for name, profile in profiles.items():
        stage = 'inputs'
        try:
            require(execution_inputs(settings, candidate) == inputs, 'adapter_inputs_changed')
            stage = 'execution'; value = phase(docker, flutter, profile)
            require(contracts.digest(value) == contracts.digest(phase_receipt(profile)), 'adapter_receipt_missing_or_invalid')
            stage = 'inputs'; require(execution_inputs(settings, candidate) == inputs, 'adapter_inputs_changed')
            phases[name] = value
        except (runtime.RecipeError, ValueError, OSError, TypeError, KeyError, StopIteration, http.client.HTTPException):
            raise runtime.RunFailure('mail_archiver_adapter_failed', name, stage, 'baseline' in phases) from None
    return {'schema_version': 4, 'backend_id': 'mail-archiver', 'scope': CANDIDATE_SCOPE if candidate is not None else SCOPE, 'version': settings['version'],
            'candidate_version': candidate, 'inputs': inputs, 'phases': phases, 'cleanup': 'completed',
            'compatibility': 'untested', 'candidate_version_tested': candidate is not None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--run', action='store_true'); parser.add_argument('--flutter', default='flutter')
    parser.add_argument('--candidate', choices=tuple(CANDIDATES))
    args = parser.parse_args(argv); previous = {}
    try:
        settings = preflight.config()
        version_settings(settings, args.candidate if args.candidate is not None else settings['version'])
        if not args.run:
            print(json.dumps({'scope': CANDIDATE_SCOPE if args.candidate is not None else SCOPE, 'candidate_version': args.candidate,
                              'candidate_version_tested': False, 'status': 'not_executed', 'compatibility': 'untested'})); return 0
        flutter = shutil.which(args.flutter); require(flutter is not None, 'flutter_unavailable')
        def interrupted(signum, frame): raise runtime.RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        print(json.dumps(run(flutter, settings, args.candidate), sort_keys=True)); return 0
    except (runtime.RecipeError, ValueError, OSError, TypeError, KeyError, http.client.HTTPException) as error:
        detail = {'phase': error.phase_name, 'stage': error.stage, 'baseline_passed': error.baseline_passed} if isinstance(error, runtime.RunFailure) else {}
        print(json.dumps({'status': 'infrastructure_failed', 'error': 'mail_archiver_adapter_failed', 'compatibility': 'untested', **detail})); return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
