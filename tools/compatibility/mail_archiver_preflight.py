"""Explicit isolated Mail-Archiver bootstrap checks, without mail or Dart tests."""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
from pathlib import Path
import re
import secrets
import signal
import sys
import time
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import bichon_recipe as runtime, contracts, validate as metadata

CONFIG = metadata.ROOT / 'config/mail-archiver-disposable-preflight.json'
APP = 's1t5/mailarchiver@sha256:b9fbd3ecaa16ec3fba08a73098421f950b9d8018a9336808ae7fcbbcf47d9b3b'
DATABASE = 'postgres@sha256:e80acae3f1109e8e4533618b594918936f2858c63afc7204c4773148a673add8'
SOURCE = 'd236968bcc55818d483064c81d45acd2d91ebf50'
LABEL = 'org.mailburrow.mail-archiver-preflight'
CHECKS = ['database_ready', 'migrations_and_admin_ready', 'unauthenticated_refused', 'restricted_empty_accounts', 'restricted_empty_stats', 'revoked_record_refused']
PHASE_RECEIPT = {'checks': CHECKS, 'mail_fixtures': 0, 'dart_executed': False, 'compatibility': 'untested'}
# BusyBox nc otherwise closes on Docker stdin EOF before the HTTP reply arrives.
# A scoped FIFO keeps its input open until the server closes or nc's deadline.
HTTP_COMMAND = '''set -eu
request_dir=$(mktemp -d /tmp/mailburrow-http-XXXXXX)
request_writer=
trap 'if [ -n "$request_writer" ]; then kill "$request_writer" 2>/dev/null || :; wait "$request_writer" 2>/dev/null || :; fi; rm -f "$request_dir/pipe"; rmdir "$request_dir"' EXIT
trap 'exit 1' HUP INT TERM
mkfifo "$request_dir/pipe"
exec 3<&0
(cat <&3; exec sleep 12) > "$request_dir/pipe" &
request_writer=$!
nc -w 10 127.0.0.1 5000 < "$request_dir/pipe"
'''
DIAGNOSTICS = {'preflight_' + code for code in ('failed', 'identity_refused', 'source_drift', 'image_refused', 'database_version_refused',
               'isolation_refused', 'database_missing', 'container_stopped', 'readiness_timed_out', 'path_refused', 'token_refused',
               'response_limit', 'cleanup_ownership_refused', 'cleanup_failed', 'empty_accounts_refused', 'empty_stats_refused',
               'archive_not_empty', 'revocation_refused', 'revoked_record_accepted', 'inputs_changed', 'http_incomplete', 'receipt_missing_or_invalid')}
DIAGNOSTICS |= {'command_failed', 'command_unavailable_or_timed_out', 'command_output_limit', 'child_cleanup_failed', 'interrupted'}


def require(condition, code): runtime.require(condition, code)


def config():
    value = metadata.load_json(CONFIG)
    expected = {'schema_version': 1, 'backend_id': 'mail-archiver', 'version': '2611.2', 'source_commit': SOURCE,
                'platform': 'linux/amd64', 'scope': 'empty_archive_bootstrap_and_identical_control', 'readiness_seconds': 120,
                'app': {'image': APP, 'image_config': 'sha256:b1f16b7aac00a5ae22b06dd5b13d65ee34cbf2ee29284c1a8d6b946b6a94ad27', 'uid': 1654},
                'database': {'image': DATABASE, 'image_config': 'sha256:fa7e2700e906190f900a3c9d47e87f9032cfa38b60d9ac25129a357f85c2da8c', 'version': '17.12', 'uid': 70}}
    require(contracts.digest(value) == contracts.digest(expected), 'preflight_identity_refused')
    profiles, _ = contracts.profiles()
    require(profiles['backends'][0]['source_commit'] == SOURCE, 'preflight_source_drift')
    return value


def inputs(settings):
    return contracts.digest({'settings': settings, 'code': {name: contracts.byte_digest(path.read_bytes()) for name, path in
                             {'preflight': Path(__file__), 'runner': Path(runtime.__file__), 'contracts': Path(contracts.__file__),
                              'validator': Path(metadata.__file__), 'bounded_command': metadata.ROOT / 'tools/bounded_command.py'}.items()}})


def images(docker, settings):
    for role in ('app', 'database'):
        identity = settings[role]
        docker.call('pull', '--platform', settings['platform'], identity['image'], timeout=180)
        value = docker.inspect('image', identity['image'])
        require(value['Os'] == 'linux' and value['Architecture'] == 'amd64' and value['Id'] == identity['image_config'], 'preflight_image_refused')
        if role == 'app':
            require(value['Config'].get('Labels', {}).get('org.opencontainers.image.revision') == SOURCE, 'preflight_source_drift')
        else:
            require('PG_VERSION=' + identity['version'] in value['Config']['Env'], 'preflight_database_version_refused')


class Sandbox:
    def __init__(self, docker, settings):
        require(contracts.digest(settings) == contracts.digest(config()), 'preflight_identity_refused')
        self.docker, self.settings = docker, settings
        self.nonce = uuid.uuid4().hex
        self.names = {role: 'mailburrow-ma-' + self.nonce + '-' + role for role in ('database', 'app')}
        self.started, self.ids = [], {}

    def create(self, role, network, environment, mounts, command=()):
        name, identity = self.names[role], self.settings[role]
        self.started.append(role)  # Cleanup also covers uncertain create/start responses.
        args = ['container', 'create', '--name', name, '--label', LABEL + '=' + self.nonce,
                '--platform', 'linux/amd64', '--pull', 'never', '--network', network,
                '--user', f"{identity['uid']}:{identity['uid']}", '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--no-healthcheck', '--log-driver', 'none',
                '--memory', '512m' if role == 'database' else '1536m', '--cpus', '1', '--pids-limit', '256', '--ulimit', 'core=0']
        for mount in mounts: args += ['--tmpfs', mount]
        for key, value in environment.items(): args += ['--env', key + '=' + value]
        self.docker.call(*args, identity['image'], *command)
        self.docker.call('container', 'start', name)
        value = self.docker.inspect('container', name)
        require(re.fullmatch('[0-9a-f]{64}', value['Id']) is not None and value['HostConfig']['NetworkMode'] == network and not value['HostConfig']['PortBindings'], 'preflight_isolation_refused')
        require(value['Config']['Labels'].get(LABEL) == self.nonce and value['Config']['Image'] == identity['image'] and
                value['Image'] == identity['image_config'] and value['Config']['User'] == f"{identity['uid']}:{identity['uid']}" and
                value['HostConfig']['ReadonlyRootfs'] and not value['HostConfig']['Privileged'] and not value['HostConfig']['Binds'] and
                value['HostConfig']['CapDrop'] == ['ALL'] and not value['HostConfig']['CapAdd'] and
                'no-new-privileges' in value['HostConfig']['SecurityOpt'] and
                all(mount['Type'] == 'tmpfs' for mount in value['Mounts']), 'preflight_isolation_refused')
        self.ids[role] = value['Id']

    def start(self):
        password = secrets.token_hex(32)
        self.create('database', 'none', {'POSTGRES_DB': 'MailArchiver', 'POSTGRES_USER': 'fixture_db', 'POSTGRES_PASSWORD': password},
                    ['/var/lib/postgresql/data:rw,uid=70,gid=70,mode=0700,size=1073741824',
                     '/var/run/postgresql:rw,uid=70,gid=70,mode=0700,size=16777216', '/tmp:rw,uid=70,gid=70,mode=0700,size=33554432'],
                    ('postgres', '-c', 'listen_addresses=127.0.0.1'))
        self.wait(lambda: self.sql('SELECT 1;') == b'1\n')
        version = self.docker.call('exec', self.ids['database'], 'postgres', '--version').decode().strip()
        require(version == 'postgres (PostgreSQL) ' + self.settings['database']['version'], 'preflight_database_version_refused')
        self.create('app', 'container:' + self.ids['database'],
                    {'ConnectionStrings__DefaultConnection': 'Host=127.0.0.1;Database=MailArchiver;Username=fixture_db;Password=' + password,
                     'Authentication__Username': 'fixture-admin', 'Authentication__Password': secrets.token_urlsafe(32),
                     'Security__CredentialEncryptionKey': base64.b64encode(secrets.token_bytes(32)).decode(),
                     'DataProtection__KeyPath': '/tmp/keys', 'Api__Enabled': 'true', 'Api__EnableSwaggerUi': 'false',
                     'Mcp__Enabled': 'false', 'ReleaseNotes__Enabled': 'false', 'AccountStorage__Enabled': 'false',
                     'Logging__LogLevel__Default': 'None'},
                    ['/tmp:rw,uid=1654,gid=1654,mode=0700,size=134217728',
                     '/app/uploads:rw,uid=1654,gid=1654,mode=0700,size=268435456',
                     '/app/exports:rw,uid=1654,gid=1654,mode=0700,size=268435456'])
        self.wait(lambda: self.sql('SELECT COUNT(*) FROM mail_archiver."Users" WHERE "IsAdmin" AND "IsActive";') == b'1\n')

    def sql(self, statement):
        require('database' in self.ids, 'preflight_database_missing')
        return self.docker.call('exec', '-i', self.ids['database'], 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                                '-U', 'fixture_db', '-d', 'MailArchiver', data=statement.encode())

    def wait(self, check):
        deadline = time.monotonic() + self.settings['readiness_seconds']
        while True:
            try:
                if check(): return
            except runtime.RecipeError as error:
                if error.code != 'command_failed': raise
            except (OSError, http.client.HTTPException): pass
            require(all(self.docker.inspect('container', identity)['State']['Running'] for identity in self.ids.values()), 'preflight_container_stopped')
            require(time.monotonic() < deadline, 'preflight_readiness_timed_out')
            time.sleep(0.5)

    def read(self, path, token=None):
        require('database' in self.ids, 'preflight_database_missing')
        require(path in ('/api/v1/accounts', '/api/v1/stats'), 'preflight_path_refused')
        require(token is None or isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{1,100}', token), 'preflight_token_refused')
        request = 'GET ' + path + ' HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n'
        if token: request += 'Authorization: Bearer ' + token + '\r\n'
        raw = self.docker.call('exec', '-i', self.ids['database'], 'sh', '-c', HTTP_COMMAND, data=(request + '\r\n').encode())
        require(len(raw) <= metadata.MAX_BYTES, 'preflight_response_limit')
        class Socket:
            def makefile(self, *args): return io.BytesIO(raw)
        response = http.client.HTTPResponse(Socket())
        try:
            response.begin()
            body = response.read(metadata.MAX_BYTES + 1)
            require(len(body) <= metadata.MAX_BYTES, 'preflight_response_limit')
            require(response.length is None or response.length == 0, 'preflight_http_incomplete')
            return response.status, body
        finally: response.close()

    def cleanup(self):
        failed = False
        for role in reversed(self.started):
            try:
                name = self.names[role]
                if not self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip(): continue
                value = self.docker.inspect('container', name)
                require(value['Config']['Labels'].get(LABEL) == self.nonce and value['Config']['Image'] == self.settings[role]['image'] and
                        value['Name'] == '/' + name and re.fullmatch('[0-9a-f]{64}', value['Id']) is not None, 'preflight_cleanup_ownership_refused')
                self.docker.call('container', 'rm', '--force', '--volumes', value['Id'])
                require(not self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip(), 'preflight_cleanup_failed')
            except (runtime.RecipeError, ValueError, KeyError, TypeError): failed = True
        require(not failed, 'preflight_cleanup_failed')


def seed_reader(sandbox, token):
    # Reviewed source-level DB fixture, not an API user-management/creation test.
    key_hash = hashlib.sha256(token.encode()).hexdigest()
    require(re.fullmatch('[A-Za-z0-9_-]{11,100}', token) is not None, 'preflight_token_refused')
    statement = '''WITH reader AS (
      INSERT INTO mail_archiver."Users" ("Username","Email","IsAdmin","IsSelfManager","IsActive","CreatedAt","IsTwoFactorEnabled","RequiresApproval")
      VALUES ('fixture-reader','reader@fixtures.example',FALSE,FALSE,TRUE,NOW(),FALSE,FALSE) RETURNING "Id")
      INSERT INTO mail_archiver."ApiKeys" ("UserId","Name","KeyPrefix","KeyHash","CreatedAt")
      SELECT "Id",'fixture-preflight',''' + "'" + token[:11] + "','" + key_hash + "',NOW() FROM reader;"
    sandbox.sql(statement)
    return key_hash


def phase(docker, settings):
    sandbox = Sandbox(docker, settings)
    try:
        sandbox.start()
        sandbox.wait(lambda: sandbox.read('/api/v1/accounts')[0] == 401)
        token = 'ma_' + secrets.token_urlsafe(32)
        key_hash = seed_reader(sandbox, token)
        status, raw = sandbox.read('/api/v1/accounts', token)
        require(status == 200 and metadata.decode_json(raw) == [], 'preflight_empty_accounts_refused')
        status, raw = sandbox.read('/api/v1/stats', token)
        value = metadata.decode_json(raw)
        require(status == 200 and isinstance(value, dict) and set(value) == {'emails', 'accounts', 'attachments', 'databaseSizeInMB'} and
                isinstance(value['databaseSizeInMB'], str) and len(value['databaseSizeInMB']) <= 64 and
                all(type(value[key]) is int and value[key] == 0 for key in ('emails', 'accounts', 'attachments')), 'preflight_empty_stats_refused')
        require(sandbox.sql('SELECT COUNT(*) FROM mail_archiver."MailAccounts";') == b'0\n', 'preflight_archive_not_empty')
        require(sandbox.sql('UPDATE mail_archiver."ApiKeys" SET "RevokedAt"=NOW() WHERE "KeyHash"=\'' + key_hash + '\' RETURNING "Id";').strip().isdigit(), 'preflight_revocation_refused')
        require(sandbox.read('/api/v1/accounts', token)[0] == 401, 'preflight_revoked_record_accepted')
        return dict(PHASE_RECEIPT)
    finally: sandbox.cleanup()


def run(settings):
    fingerprint = inputs(settings)
    docker = runtime.Docker()
    images(docker, settings)
    phases = {}
    for name in ('baseline_bootstrap', 'identical_bootstrap_control'):
        require(inputs(settings) == fingerprint, 'preflight_inputs_changed')
        result = phase(docker, settings)
        require(contracts.digest(result) == contracts.digest(PHASE_RECEIPT), 'preflight_receipt_missing_or_invalid')
        require(inputs(settings) == fingerprint, 'preflight_inputs_changed')
        phases[name] = result
    return {'schema_version': 1, 'backend_id': 'mail-archiver', 'scope': settings['scope'], 'version': settings['version'],
            'status': 'bootstrap_checks_passed', 'compatibility': 'untested', 'cleanup': 'completed', 'inputs_digest': fingerprint, 'phases': phases}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args(argv)
    previous = {}
    try:
        settings = config()
        if not args.run:
            print(json.dumps({'scope': settings['scope'], 'status': 'not_executed', 'compatibility': 'untested'})); return 0
        def interrupted(signum, frame): raise runtime.RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        print(json.dumps(run(settings), sort_keys=True)); return 0
    except (runtime.RecipeError, ValueError, TypeError, KeyError, OSError, http.client.HTTPException) as error:
        code = error.code if isinstance(error, runtime.RecipeError) and error.code in DIAGNOSTICS else 'preflight_failed'
        print(json.dumps({'status': 'infrastructure_failed', 'compatibility': 'untested', 'error': code})); return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
