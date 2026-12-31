"""Disposable fictional Bichon baseline, control and reviewed candidate checks.

No customer endpoint or arbitrary image is accepted. Only --run starts Docker.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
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
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlsplit
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import bichon_authorization, bichon_contracts, bichon_faults, consumer, contracts, validate as metadata
from bounded_command import _signal_group
import export_demo_eml

ROOT = metadata.ROOT
CONFIG = ROOT / 'config/bichon-disposable-recipe.json'
IMAGE = 'rustmailer/bichon@sha256:599ed8b5cf67188c0ac33cb10f4280cc1aa2fd3dd4e2fef3ed2ba94ebb5ba2be'
CANDIDATES = {'2.4.6': {'version': '2.4.6',
           'release_id': 463445748,
           'password_setup': 'ticket',
           'source_commit': '98b3af6b5730cbf816e5e265deb0c97db048e4af',
           'image': 'rustmailer/bichon@sha256:72d2d3b3927bc014492467d8afbb4d357215371e99ba07b2db8c452b81b84ec9'},
 '2.4.8': {'version': '2.4.8',
           'release_id': 472373168,
           'password_setup': 'ticket',
           'source_commit': '953d9e8ce537f38fb3256cda0cce99fc6286f392',
           'image': 'rustmailer/bichon@sha256:de01b2b23785923bb2f3f8b97c8fcedfb378420f5ea77d4f64f995d90bf4eca2'},
 '2.4.9': {'version': '2.4.9',
           'release_id': 478663375,
           'password_setup': 'ticket',
           'source_commit': '8474440662702d1766627a73ad7ae579957764b9',
           'image': 'rustmailer/bichon@sha256:a0e49412b7921094888360623a4680e3f1e4291bf9f2044c0147351fe7f1a735'},
 '2.5.0': {'version': '2.5.0',
           'release_id': 503523790,
           'password_setup': 'ticket',
           'source_commit': 'f931b8e14da0b077b068fca5e254528d309c51bc',
           'image': 'rustmailer/bichon@sha256:31a9bf169fe90236058978da1e06ed7168a2986f3d26dbd51e57d7755c093b28'}}
LABEL = 'org.mailburrow.disposable-recipe'
RUN_LABEL = 'org.mailburrow.disposable-run'
MAX_RESPONSE = 1024 * 1024
CHECKS = ['accounts', 'folders', 'paging', 'search', 'message', 'attachment', 'authentication', 'account_isolation', 'tls_verification']


class RecipeError(Exception):
    def __init__(self, code): self.code = code


class RunFailure(RecipeError):
    def __init__(self, code, phase_name, stage, baseline_passed):
        super().__init__(code)
        self.phase_name, self.stage, self.baseline_passed = phase_name, stage, baseline_passed
        candidate_signal = stage == 'execution' and code not in ('interrupted', 'cleanup_failed', 'child_cleanup_failed') or stage == 'contract' and code == 'contract_source_drift'
        self.status = 'review_required' if phase_name == 'candidate' and candidate_signal else 'infrastructure_failed'


def require(condition, code):
    if not condition: raise RecipeError(code)


def config():
    value = metadata.load_json(CONFIG)
    expected = {'schema_version': 2, 'backend_id': 'bichon', 'edition': 'community', 'version': '2.4.2', 'source_commit': '9336676dfde8145e8d78a7a0afd5a95a9093541c', 'platform': 'linux/amd64', 'image': IMAGE, 'scope': 'baseline_and_identical_image_control', 'password_setup': 'session', 'readiness_seconds': 120, 'adapter_seconds': 180, 'candidates': CANDIDATES}
    require(contracts.digest(value) == contracts.digest(expected), 'recipe_identity_refused')
    profiles, _ = contracts.profiles()
    require(profiles['backends'][2]['source_commit'] == value['source_commit'], 'recipe_source_drift')
    return value


def execute_result(args, *, timeout=30, env=None, cwd=None, data=None):
    # Private temporary output avoids retaining raw responses/logs in memory or Git.
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(args, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, start_new_session=True, env=env, cwd=cwd)
        except OSError: raise RecipeError('command_unavailable_or_timed_out') from None
        try:
            process.communicate(input=data, timeout=timeout)
        except BaseException as error:
            try:
                _signal_group(process, signal.SIGTERM)
                time.sleep(0.1)
                _signal_group(process, signal.SIGKILL)
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired): raise RecipeError('child_cleanup_failed') from None
            if isinstance(error, subprocess.TimeoutExpired): raise RecipeError('command_unavailable_or_timed_out') from None
            raise
        output.seek(0); raw = output.read(4 * MAX_RESPONSE + 1)
        require(len(raw) <= 4 * MAX_RESPONSE, 'command_output_limit')
        return process.returncode, raw


def execute(args, **kwargs):
    status, raw = execute_result(args, **kwargs)
    require(status == 0, 'command_failed')
    return raw


class Docker:
    def __init__(self):
        self.env = dict(os.environ)
        for name in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'):
            self.env.pop(name, None)

    def call(self, *args, timeout=30, data=None):
        return execute(['docker', '--host=unix:///var/run/docker.sock', *args], timeout=timeout, env=self.env, data=data)

    def inspect(self, kind, name):
        return json.loads(self.call(kind, 'inspect', name))[0]


class Sandbox:
    def __init__(self, docker, image=IMAGE):
        require(image in {IMAGE, *(row['image'] for row in CANDIDATES.values())}, 'unreviewed_image_refused')
        self.docker = docker
        self.image = image
        self.run_scope = os.environ.get('MAILBURROW_RECIPE_RUN_SCOPE')
        require(self.run_scope is None or re.fullmatch('[0-9a-f]{32}', self.run_scope) is not None, 'run_scope_refused')
        self.nonce = uuid.uuid4().hex
        self.container = 'mailburrow-bichon-' + self.nonce
        self.container_started = False

    def data_options(self):
        return ('--tmpfs', '/data:rw,uid=1000,gid=1000,mode=0700,size=2147483648',
                '--env', 'BICHON_ENCRYPT_PASSWORD=' + secrets.token_urlsafe(32))

    def command(self):
        return (self.image,)

    def start(self):
        # Set ownership markers before creating resources, including ambiguous failures.
        self.container_started = True
        scope_label = ['--label', RUN_LABEL + '=' + self.run_scope] if self.run_scope else []
        self.docker.call('container', 'create', '--name', self.container, '--label', LABEL + '=' + self.nonce, *scope_label,
                         '--platform', 'linux/amd64', '--pull', 'never', '--network', 'none',
                         '--user', '1000:1000', '--read-only',
                         '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--no-healthcheck',
                         '--memory', '1536m', '--cpus', '2', '--pids-limit', '256', '--log-driver', 'none',
                         *self.data_options(),
                         '--tmpfs', '/tmp:rw,uid=1000,gid=1000,mode=0700,size=67108864',
                         '--env', 'BICHON_ROOT_DIR=/data',
                         '--env', 'BICHON_LOG_LEVEL=error', *self.command())
        self.docker.call('container', 'start', self.container)
        details = self.docker.inspect('container', self.container)
        require(details['HostConfig']['NetworkMode'] == 'none' and not details['HostConfig']['PortBindings'], 'network_isolation_refused')

    def cleanup(self):
        failed = False
        for kind, name, started in [('container', self.container, self.container_started)]:
            if not started: continue
            try:
                present = self.docker.call(kind, 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip()
                if not present: continue
                details = self.docker.inspect(kind, name)
                labels = details['Config']['Labels'] if kind == 'container' else details['Labels']
                require(labels.get(LABEL) == self.nonce, 'cleanup_ownership_refused')
                identity = details['Id']
                require(re.fullmatch('[0-9a-f]{64}', identity) is not None, 'cleanup_identity_refused')
                self.docker.call(kind, 'rm', *(['--force', '--volumes'] if kind == 'container' else []), identity)
                require(not self.docker.call(kind, 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip(), 'cleanup_failed')
            except (RecipeError, ValueError, KeyError, TypeError): failed = True
        require(not failed, 'cleanup_failed')


class Api:
    def __init__(self, sandbox): self.sandbox = sandbox

    def raw(self, method, path, body=None, token=None):
        require((method in ('GET', 'POST') or method == 'DELETE' and re.fullmatch('/api/v1/access-token/[A-Za-z0-9_-]{16,512}', path) is not None and body is None) and path.startswith('/api/') and len(path) <= 2048 and '\r' not in path and '\n' not in path, 'bootstrap_path_refused')
        args = ['exec', '-i', self.sandbox.container, 'curl', '--disable', '--silent', '--show-error', '--noproxy', '*', '--max-time', '10', '--max-filesize', str(MAX_RESPONSE), '--request', method, '--header', 'Content-Type: application/json']
        if token:
            require(isinstance(token, str) and '\r' not in token and '\n' not in token, 'token_shape_refused')
            args += ['--header', 'Authorization: Bearer ' + token]
        if body is not None: args += ['--data-binary', '@-']
        args += ['--write-out', '\n%{http_code}', 'http://127.0.0.1:15630' + path]
        try: raw = self.sandbox.docker.call(*args, data=body)
        except RecipeError:
            require(self.sandbox.docker.inspect('container', self.sandbox.container)['State']['Running'], 'container_stopped')
            raise
        require(len(raw) >= 4 and raw[-4:-3] == b'\n' and raw[-3:].isdigit(), 'bootstrap_transport_refused')
        return int(raw[-3:]), raw[:-4]

    def request(self, method, path, body=None, token=None):
        require(path.startswith('/api/') and '\r' not in path and '\n' not in path, 'bootstrap_path_refused')
        status, data = self.raw(method, path, None if body is None else json.dumps(body).encode(), token)
        require(len(data) <= MAX_RESPONSE, 'bootstrap_response_limit')
        require(status == 200, 'bootstrap_http_' + str(status) if status in (400, 401, 403, 404, 409, 429, 500, 503) else 'bootstrap_http_failed')
        try: return json.loads(data)
        except ValueError: return data.decode()


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            result = check()
            if result is not None and result is not False: return result
        except (OSError, http.client.HTTPException): pass
        except RecipeError as error:
            if error.code not in ('command_failed', 'bootstrap_http_503', 'bootstrap_http_500'): raise
        require(time.monotonic() < deadline, 'readiness_timed_out')
        time.sleep(0.5)


def fixtures():
    archive = json.loads((export_demo_eml.DEMO / 'archive.json').read_text())
    batches = []
    for account in archive['accounts'][:2]:
        groups = {}
        for message in sorted(archive['messages'], key=lambda row: row['id']):
            if message['accountId'] != account['id']: continue
            groups.setdefault(message['folderName'], []).append(base64.b64encode(export_demo_eml.build_eml(message, archive['attachmentFiles'])).decode())
        batches.append((account['emailAddress'], groups))
    return batches


def adapter_environment():
    # No GitHub/signing/archive credentials are inherited by the adapter child.
    allowed = {'PATH', 'HOME', 'USERPROFILE', 'SYSTEMROOT', 'TMPDIR', 'TMP', 'TEMP', 'LANG', 'LC_ALL', 'PUB_CACHE', 'FLUTTER_ROOT', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'ANALYZER_STATE_LOCATION_OVERRIDE', 'LD_LIBRARY_PATH', 'RUNNER_TRACKING_ID'}
    return {**{key: value for key, value in os.environ.items() if key in allowed}, 'CI': 'true', 'FLUTTER_SUPPRESS_ANALYTICS': 'true'}


def allowed_read(method, target, operations):
    if len(target) > 2048 or any(ord(char) < 32 for char in target): return False
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment: return False
    try: query = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError: return False
    for operation in operations:
        if method != operation['method']: continue
        pattern = re.escape(operation['path'])
        for name in contracts.route(operation['path'])[1]:
            value = r'[1-9][0-9]{0,18}' if name == 'account_id' else r'[A-Za-z0-9-]{1,64}'
            pattern = pattern.replace(re.escape('{' + name + '}'), value)
        if re.fullmatch(pattern, parsed.path) is None: continue
        if operation['id'] == 'message_content': return query == [('block_remote_content', 'true')]
        if operation['id'] == 'attachment': return len(query) == 1 and query[0][0] == 'content_hash' and re.fullmatch('[A-Za-z0-9]{1,128}', query[0][1]) is not None
        return not query
    return False


def session_token(value):
    require(isinstance(value, dict) and value.get('success') is True and isinstance(value.get('access_token'), str) and bool(value['access_token']) and value.get('mfa_required', False) is False and value.get('must_change_password', False) is False, 'bootstrap_login_refused')
    return value['access_token']


def establish_admin(api, seconds, password_setup):
    require(password_setup in ('session', 'ticket'), 'bootstrap_policy_refused')
    login = wait_for(lambda: api.request('POST', '/api/login', {'username': 'admin', 'password': 'admin@bichon'}), seconds)
    password = secrets.token_urlsafe(32)
    if password_setup == 'ticket':
        require(isinstance(login, dict) and login.get('success') is True and login.get('must_change_password') is True and login.get('mfa_required', False) is False and login.get('access_token') is None and isinstance(login.get('change_ticket'), str) and 0 < len(login['change_ticket']) <= 1024, 'bootstrap_password_change_refused')
        # Only the owned fresh server's one-time ticket can authorize this.
        completed = api.request('POST', '/api/auth/password/change', {'ticket': login['change_ticket'], 'new_password': password})
        session_token(completed)
    else:
        admin = session_token(login)
        current = api.request('GET', '/api/v1/current-user', token=admin)
        api.request('POST', '/api/v1/users/' + str(current['id']), {'password': password}, admin)
    return session_token(api.request('POST', '/api/login', {'username': 'admin', 'password': password}))


def bootstrap(api, seconds, password_setup='session'):
    admin = establish_admin(api, seconds, password_setup)
    accounts = []
    for email, groups in fixtures():
        created = api.request('POST', '/api/v1/account', {'email': email, 'enabled': True, 'account_type': 'NoSync', 'use_dangerous': False}, admin)
        account_id = created['id']; accounts.append(account_id)
        for folder, emls in groups.items():
            result = api.request('POST', '/api/v1/import', {'account_id': account_id, 'mail_folder': folder, 'emls': emls}, admin)
            require(result['total'] == len(emls) and result['success'] == len(emls) and result['failed'] == 0, 'fixture_import_failed')
    roles = api.request('GET', '/api/v1/list-roles', token=admin)
    member_role = next(row for row in roles if row['name'] == 'member')
    viewer_role = next(row for row in roles if row['name'] == 'account_viewer')
    require(set(member_role['permissions']) == {'system:access'} and set(viewer_role['permissions']) == {'data:read', 'account:read_details'}, 'reader_role_drift')
    member, viewer = member_role['id'], viewer_role['id']
    user = api.request('POST', '/api/v1/users', {'username': 'fixture-reader', 'email': 'reader@fixtures.example', 'password': secrets.token_urlsafe(32), 'global_roles': [member], 'account_access_map': {str(accounts[0]): viewer}}, admin)
    reader = api.request('POST', '/api/v1/access-token', {'name': 'disposable-reader', 'expire_in': 1, 'user_id': user['id']}, admin)
    forbidden = None
    for account, total in zip(accounts, (40, 20)):
        def indexed():
            result = api.request('POST', '/api/v1/search-messages', {'filter': {'account_ids': [account]}, 'page': 1, 'page_size': 25, 'sort_by': 'DATE', 'desc': True}, admin)
            return result if result['total_items'] == total and len(result['items']) == min(total, 25) else None
        result = wait_for(indexed, seconds)
        if account == accounts[1]: forbidden = result['items'][0]['id']
    revoked = bichon_authorization.run(api, admin, reader, accounts[0], user['id'], password_setup, wait_for, seconds)
    return {'reader_token': reader, 'revoked_reader_token': revoked, 'own_account': str(accounts[0]), 'other_account': str(accounts[1]), 'other_message': str(accounts[1]) + ':' + forbidden}


@contextlib.contextmanager
def tls_proxy(api, directory, *, faults=None):
    cert, key = directory / 'ca.pem', directory / 'tls-key.pem'
    openssl_config = directory / 'openssl.cnf'
    openssl_config.write_text('[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=localhost\n[v3]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyEncipherment,keyCertSign,cRLSign\n')
    execute(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-config', str(openssl_config), '-keyout', str(key), '-out', str(cert)])
    key.chmod(0o600)
    operations = contracts.profiles()[1]['backends'][2]['contract']['operations']
    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address): pass
    class Proxy(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args): pass
        def setup(self):
            super().setup(); self.connection.settimeout(15)
        def forward(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length < 0 or length > MAX_RESPONSE or not self.path.startswith('/api/v1/'):
                    self.send_error(400); return
                body = self.rfile.read(length) if length else None
                path = urlsplit(self.path).path
                if not allowed_read(self.command, self.path, operations): self.send_error(403); return
                authorization = self.headers.get('Authorization', '')
                token = authorization.removeprefix('Bearer ') if authorization.startswith('Bearer ') else None
                case = faults.case(token) if faults is not None else None
                if case is not None:
                    if faults.respond(self, case, api): return
                    token = faults.reader
                status, data = api.raw(self.command, self.path, body, token)
                require(len(data) <= 8 * MAX_RESPONSE, 'proxy_response_limit')
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Content-Type', 'application/octet-stream' if 'download-attachment/' in path else 'application/json')
                self.end_headers(); self.wfile.write(data)
            except (OSError, http.client.HTTPException, RecipeError, ValueError):
                self.close_connection = True
        do_GET = do_POST = forward
    server = Server(('127.0.0.1', 0), Proxy)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try: yield 'https://127.0.0.1:' + str(server.server_port), cert
    finally: server.shutdown(); server.server_close(); thread.join(timeout=5)


def capture_contract(sandbox):
    # Fixed unauthenticated endpoint only. This does not expand the app read bridge.
    try:
        raw = sandbox.docker.call('exec', sandbox.container, 'curl', '--disable', '--silent', '--show-error',
                                  '--noproxy', '*', '--proto', '=http', '--connect-timeout', '2', '--max-time', '10',
                                  '--max-filesize', str(metadata.MAX_BYTES), '--max-redirs', '0',
                                  '--write-out', '\n%{http_code}', 'http://127.0.0.1:15630' + bichon_contracts.ENDPOINT)
    except RecipeError as error:
        if error.code in ('interrupted', 'child_cleanup_failed'): raise
        raise bichon_contracts.CaptureError('contract_capture_failed') from None
    if len(raw) > metadata.MAX_BYTES + 4: raise bichon_contracts.CaptureError('contract_response_limit')
    if not raw.endswith(b'\n200'): raise bichon_contracts.CaptureError('contract_capture_failed')
    return bichon_contracts.verify(raw[:-4], sandbox.image)


def check_adapter(sandbox, api, context, flutter, settings):
    context = dict(context)
    require(set(context) == {'reader_token', 'revoked_reader_token', 'own_account', 'other_account', 'other_message'}, 'adapter_context_refused')
    contract = capture_contract(sandbox)
    with tempfile.TemporaryDirectory(prefix='mailburrow-disposable-') as tmp:
        directory = Path(tmp)
        faults = bichon_faults.Faults(context['reader_token'])
        with tls_proxy(api, directory, faults=faults) as (url, cert):
            context.update(server=url, ca_file=str(cert), receipt=str(directory / 'receipt.json'))
            context_file = directory / 'context.json'
            context_file.write_text(json.dumps(context)); context_file.chmod(0o600)
            environment = adapter_environment()
            environment['MAILBURROW_DISPOSABLE_CONTEXT'] = str(context_file)
            execute([flutter, 'test', '--no-pub', 'test/integration/backends/bichon_live_test.dart'], timeout=settings['adapter_seconds'], env=environment, cwd=ROOT)
            receipt = metadata.load_json(directory / 'receipt.json')
            require(contracts.digest(receipt) == contracts.digest({'schema_version': 3, 'checks': CHECKS, 'fault_checks': bichon_faults.CHECKS, 'revoked_reader_refused': True}), 'adapter_receipt_missing_or_invalid')
            faults.verify()
    return contract


def phase(docker, flutter, settings, image=IMAGE, password_setup='session'):
    expected_setup = 'session' if image == IMAGE else next((row['password_setup'] for row in CANDIDATES.values() if row['image'] == image), None)
    require(expected_setup == password_setup, 'bootstrap_policy_refused')
    sandbox = Sandbox(docker, image)
    try:
        sandbox.start()
        api = Api(sandbox)
        context = bootstrap(api, settings['readiness_seconds'], password_setup=password_setup)
        contract = check_adapter(sandbox, api, context, flutter, settings)
        return {'checks': CHECKS, 'fault_checks': bichon_faults.CHECKS, 'authorization_checks': bichon_authorization.CHECKS, 'contract': contract, 'status': 'adapter_checks_passed'}
    finally: sandbox.cleanup()


def execution_inputs(settings):
    source, _ = consumer.load_contracts()
    return {'adapter_track': 'development', 'adapter_sources_digest': contracts.digest(source['adapter_sources']), 'fixture_digest': contracts.digest(fixtures()), 'contract_sources_digest': bichon_contracts.inputs(), 'transport_fault_digest': contracts.digest(bichon_faults.CATALOG), 'authorization_fixture_digest': contracts.digest({'probe': contracts.byte_digest(bichon_authorization.denial.probe_eml()), 'checks': bichon_authorization.CHECKS}), 'recipe_digest': contracts.digest({'config': settings, 'code': contracts.byte_digest(Path(__file__).read_bytes()), 'fault_code': contracts.byte_digest(Path(bichon_faults.__file__).read_bytes()), 'authorization_code': {name: contracts.byte_digest(path.read_bytes()) for name, path in {'controls': Path(bichon_authorization.__file__), 'write_denial': ROOT / 'tools/bichon_write_denial.py', 'lab_response': ROOT / 'tools/bichon_lab_check.py'}.items()}}), 'harness_digest': contracts.digest({name: contracts.byte_digest((ROOT / 'test/integration/backends' / name).read_bytes()) for name in ('bichon_live_test.dart', 'bichon_fault_checks.dart')})}


def run(flutter, settings, candidate=None):
    require(candidate is None or candidate in CANDIDATES, 'unreviewed_candidate_refused')
    inputs = execution_inputs(settings)
    docker = Docker()
    docker.call('info', '--format', '{{.ServerVersion}}')
    baseline = {key: settings[key] for key in ('version', 'source_commit', 'image', 'password_setup')}
    identities = [('baseline', baseline), ('candidate', settings['candidates'][candidate])] if candidate else [('baseline', baseline), ('identical_image_control', baseline)]
    results = {}
    baseline_image = None
    for name, identity in identities:
        stage = 'inputs'
        try:
            require(execution_inputs(settings) == inputs, 'execution_inputs_changed')
            stage = 'image'
            docker.call('pull', '--platform', settings['platform'], identity['image'], timeout=180)
            image = docker.inspect('image', identity['image'])
            require(image['Os'] == 'linux' and image['Architecture'] == 'amd64' and image['Config']['Labels'].get('version') == identity['version'] and re.fullmatch('sha256:[0-9a-f]{64}', image['Id']) is not None, 'image_identity_refused')
            if name == 'baseline': baseline_image = image
            stage = 'execution'
            result = phase(docker, flutter, settings, image=identity['image'], password_setup=identity['password_setup'])
            stage = 'contract'
            require(isinstance(result, dict) and contracts.digest(result.get('contract')) == contracts.digest(bichon_contracts.expected(identity['image'])), 'contract_receipt_missing_or_invalid')
            stage = 'inputs'
            require(execution_inputs(settings) == inputs, 'execution_inputs_changed')
            results[name] = {**result, **identity, 'image_config_digest': image['Id']}
        except (RecipeError, ValueError, KeyError, TypeError, StopIteration, OSError, http.client.HTTPException) as error:
            if isinstance(error, bichon_contracts.CaptureError): stage = 'contract'
            code = error.code if isinstance(error, (RecipeError, bichon_contracts.CaptureError)) else 'recipe_input_or_server_refused'
            raise RunFailure(code, name, stage, 'baseline' in results) from None
    inputs = {**inputs, 'image_config_digest': baseline_image['Id'], 'upstream_source_reference': settings['source_commit']}
    scope = 'baseline_and_reviewed_candidate' if candidate else settings['scope']
    return {'schema_version': 2, 'scope': scope, 'backend_id': 'bichon', 'version': settings['version'], 'image': IMAGE, 'inputs': inputs, 'compatibility': 'untested', 'candidate_version_tested': candidate is not None, 'cleanup': 'completed', 'phases': results, 'contract_comparison': bichon_contracts.comparison(identities[-1][1]['image'])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--flutter', default='flutter')
    parser.add_argument('--candidate', choices=list(CANDIDATES))
    args = parser.parse_args(argv)
    previous = {}
    try:
        settings = config()
        if not args.run:
            scope = 'baseline_and_reviewed_candidate' if args.candidate else settings['scope']
            print(json.dumps({'schema_version': 1, 'scope': scope, 'status': 'not_executed', 'compatibility': 'untested', 'image': IMAGE, 'candidate': settings['candidates'].get(args.candidate)}, sort_keys=True)); return 0
        flutter = shutil.which(args.flutter)
        require(flutter is not None, 'flutter_unavailable')
        def interrupted(signum, frame): raise RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        print(json.dumps(run(flutter, settings, candidate=args.candidate), sort_keys=True)); return 0
    except (RecipeError, ValueError, KeyError, TypeError, StopIteration, OSError, http.client.HTTPException) as error:
        code = error.code if isinstance(error, RecipeError) else 'recipe_input_or_server_refused'
        details = {'phase': error.phase_name, 'stage': error.stage, 'baseline_passed': error.baseline_passed} if isinstance(error, RunFailure) else {}
        status = error.status if isinstance(error, RunFailure) else 'infrastructure_failed'
        print(json.dumps({'schema_version': 1, 'status': status, 'compatibility': 'untested', 'error': code, **details}, sort_keys=True)); return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
