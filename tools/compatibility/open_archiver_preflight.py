"""Explicit pinned Open Archiver empty startup/control, without mail or Dart."""
from __future__ import annotations

import argparse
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

EXPECTED = {'schema_version': 1,
 'backend_id': 'open-archiver',
 'version': '0.6.2',
 'source_commit': '1903f17ef46296d41265ea4769086e32b13d9af9',
 'platform': 'linux/amd64',
 'scope': 'empty_bootstrap_and_identical_control',
 'readiness_seconds': 120,
 'migration_count': 47,
 'assets': {'package': 'sha256:47a17afa90ea367ccf5103a99bf4ce5bfe7ff192f9111859e7521ff5df7d0231',
            'entrypoint': 'sha256:91ecf0c22c4d9ae9efaba1f7e61b606a97b2e1b733e59af4e1b4f40f13c3d268',
            'journal': 'sha256:e0229b1fa44f22d637eefe948dd7c71f88cc8f415762da0e425df3e0d03211a8'},
 'images': {'app': {'image': 'logiclabshq/open-archiver@sha256:deb0b5c8b19a075b8f148443317fa3b8e99fa4e8f6892091a3574e59e3de6332',
                    'image_config': 'sha256:493f7867cc55075b32d46ba1bf0c610c031394b3c50df4bce5b3f609695a669c',
                    'version': '22.23.4',
                    'uid': 1000,
                    'gid': 1000},
            'database': {'image': 'postgres@sha256:e80acae3f1109e8e4533618b594918936f2858c63afc7204c4773148a673add8',
                         'image_config': 'sha256:fa7e2700e906190f900a3c9d47e87f9032cfa38b60d9ac25129a357f85c2da8c',
                         'version': '17.12',
                         'uid': 70,
                         'gid': 70},
            'cache': {'image': 'valkey/valkey@sha256:86178213d8ad9cb6218d948f965315ab5c7e7e7b1286505d413b1968b05d1995',
                      'image_config': 'sha256:69339df52c3c35773eb0df3a70314a5969778f7fdc498d07b1b0a2e4c97cefcd',
                      'version': '8.1.12',
                      'uid': 1000,
                      'gid': 1000},
            'search': {'image': 'getmeili/meilisearch@sha256:19394f20e8933d5616741700160e957cf4106f7c35b58947ab543eb4d05d2215',
                       'image_config': 'sha256:5b0913829f58fbcccc851277a700b029816f4a0099070a7362e43bf8bebfdee9',
                       'version': '1.38.2',
                       'uid': 1000,
                       'gid': 1000},
            'transport': {'image': 'curlimages/curl@sha256:3b8fde20978e330b401837f24b871ebe2c8d14ff7f07b87990bcd832588a1a75',
                          'image_config': 'sha256:08dd5420892159260217f973364bd3df88e44ef92df38aa7b489ff2c78d3fe77',
                          'version': '8.23.0',
                          'uid': 100,
                          'gid': 101}}}

CONFIG = metadata.ROOT / 'config/open-archiver-disposable-preflight.json'
LABEL = 'org.mailburrow.open-archiver-preflight'
CHECKS = ['database_ready', 'cache_ready', 'search_ready', 'app_assets_verified', 'migrations_ready',
          'backend_auth_refused', 'frontend_auth_refused', 'invalid_key_refused', 'empty_archive']
PHASE_RECEIPT = {'checks': CHECKS, 'mail_fixtures': 0, 'reader_key_tested': False, 'dart_executed': False, 'compatibility': 'untested'}
PROXIES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'FTP_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'all_proxy', 'ftp_proxy', 'no_proxy')
MAX_HTTP = 16384
TARGETS = {'search': 'http://127.0.0.1:7700/health', 'backend': 'http://127.0.0.1:4000/v1/ingestion-sources',
           'frontend': 'http://127.0.0.1:3000/api/v1/ingestion-sources'}
ASSET_COMMAND = """const fs=require('fs'),crypto=require('crypto');
const files={package:'/app/package.json',entrypoint:'/usr/local/bin/docker-entrypoint.sh',journal:'/app/packages/backend/src/database/migrations/meta/_journal.json'};
const assets=Object.fromEntries(Object.entries(files).map(([name,path])=>[name,'sha256:'+crypto.createHash('sha256').update(fs.readFileSync(path)).digest('hex')]));
process.stdout.write(JSON.stringify({assets,node:process.versions.node,version:JSON.parse(fs.readFileSync(files.package,'utf8')).version}));"""


def require(condition, code): runtime.require(condition, code)


def config():
    value = metadata.load_json(CONFIG)
    require(contracts.digest(value) == contracts.digest(EXPECTED), 'open_archiver_identity_refused')
    profiles, _ = contracts.profiles()
    require(profiles['backends'][1]['source_commit'] == value['source_commit'], 'open_archiver_source_drift')
    return value


def inputs(settings):
    return contracts.digest({'settings': settings, 'code': {name: contracts.byte_digest(path.read_bytes()) for name, path in
        {'preflight': Path(__file__), 'runner': Path(runtime.__file__), 'contracts': Path(contracts.__file__),
         'validator': Path(metadata.__file__), 'bounded_command': metadata.ROOT / 'tools/bounded_command.py'}.items()}})


def candidate_settings():
    # Opt-in recipe profile only; the empty-preflight CLI remains baseline-only.
    from compatibility import open_archiver_image
    value = open_archiver_image.config()
    baseline = json.loads(json.dumps(config()))
    baseline.update(version=value['version'], source_commit=value['source_commit'], assets=value['assets'], migration_count=value['migration_count'], scope='fresh_reviewed_candidate_adapter')
    baseline['images']['app'].update(image=value['image'], image_config=value['image_config'], version=value['node_version'])
    return baseline


def validate_settings(settings, allow_candidate=False):
    require(type(allow_candidate) is bool, 'open_archiver_identity_refused')
    allowed = [config()]
    if allow_candidate: allowed.append(candidate_settings())
    require(any(contracts.digest(settings) == contracts.digest(value) for value in allowed), 'open_archiver_identity_refused')


def images(docker, settings, *, allow_candidate=False):
    validate_settings(settings, allow_candidate)
    for role, expected in settings['images'].items():
        docker.call('pull', '--platform', settings['platform'], expected['image'], timeout=180)
        actual = docker.inspect('image', expected['image']); cfg = actual['Config']; labels = cfg.get('Labels') or {}
        require(actual['Os'] == 'linux' and actual['Architecture'] == 'amd64' and actual['Id'] == expected['image_config'], 'open_archiver_image_refused')
        if role == 'app':
            require('NODE_VERSION=' + expected['version'] in cfg['Env'] and cfg['Entrypoint'] == ['docker-entrypoint.sh'] and cfg['Cmd'] == ['pnpm', 'docker-start:oss'], 'open_archiver_app_identity_refused')
        elif role == 'database': require('PG_VERSION=' + expected['version'] in cfg['Env'], 'open_archiver_database_identity_refused')
        elif role == 'cache': require('VALKEY_VERSION=' + expected['version'] in cfg['Env'], 'open_archiver_cache_identity_refused')
        elif role == 'search':
            require(labels.get('org.opencontainers.image.version') == 'v' + expected['version'] and
                    labels.get('org.opencontainers.image.revision') == '238de27be5bf7331f449d2d6ea44011745f2319b' and
                    labels.get('org.opencontainers.image.source') == 'https://github.com/meilisearch/meilisearch', 'open_archiver_search_identity_refused')
        else:
            require(labels.get('version') == expected['version'] and labels.get('org.opencontainers.image.source') == 'https://github.com/curl/curl-container', 'open_archiver_transport_identity_refused')


class Sandbox:
    def __init__(self, docker, settings, *, allow_candidate=False):
        validate_settings(settings, allow_candidate)
        self.docker, self.settings = docker, settings
        self.nonce = uuid.uuid4().hex
        self.names = {role: 'mailburrow-oa-' + self.nonce + '-' + role for role in settings['images']}
        self.started, self.ids = [], {}
        self.deadline = time.monotonic() + settings['readiness_seconds']

    def mount_args(self, role, mounts):
        return [part for mount in mounts for part in ('--tmpfs', mount)]

    def mounts_valid(self, role, mounts):
        return all(m['Type'] == 'tmpfs' for m in mounts) and (role != 'transport' or not mounts)

    def create(self, role, environment, mounts=(), command=(), *, entrypoint=None):
        identity = self.settings['images'][role]; name = self.names[role]
        network = 'none' if role == 'database' else 'container:' + self.ids['database']
        limits = {'database': ('512m', '1', '128'), 'cache': ('128m', '0.5', '64'), 'search': ('512m', '1', '128'),
                  'app': ('1536m', '1', '256'), 'transport': ('64m', '0.25', '64')}
        memory, cpus, pids = limits[role]
        args = ['container', 'create', '--name', name, '--label', LABEL + '=' + self.nonce,
                '--platform', 'linux/amd64', '--pull', 'never', '--network', network,
                '--user', str(identity['uid']) + ':' + str(identity['gid']), '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--no-healthcheck', '--log-driver', 'none',
                '--memory', memory, '--cpus', cpus, '--pids-limit', pids, '--ulimit', 'core=0']
        args += self.mount_args(role, mounts)
        for key, value in {**environment, **{name: '' for name in PROXIES}}.items(): args += ['--env', key + '=' + value]
        if entrypoint: args += ['--entrypoint', entrypoint]
        self.started.append(role)
        self.docker.call(*args, identity['image'], *command)
        self.docker.call('container', 'start', name)
        actual = self.docker.inspect('container', name); host = actual['HostConfig']
        variables = dict(value.split('=', 1) for value in actual['Config'].get('Env', []))
        require(re.fullmatch('[0-9a-f]{64}', actual['Id']) is not None and actual['Config']['Labels'].get(LABEL) == self.nonce and
                actual['Config']['Image'] == identity['image'] and actual['Image'] == identity['image_config'] and
                actual['Config']['User'] == str(identity['uid']) + ':' + str(identity['gid']) and
                host['NetworkMode'] == network and not host['PortBindings'] and host['ReadonlyRootfs'] and not host['Privileged'] and
                not host['Binds'] and host['CapDrop'] == ['ALL'] and not host['CapAdd'] and 'no-new-privileges' in host['SecurityOpt'] and
                host['Memory'] == int(memory[:-1]) * 1024 * 1024 and host['NanoCpus'] == int(float(cpus) * 1000000000) and
                host['PidsLimit'] == int(pids) and host['LogConfig']['Type'] == 'none' and
                actual['Config'].get('Healthcheck', {}).get('Test') == ['NONE'] and all(variables.get(name) == '' for name in PROXIES) and
                self.mounts_valid(role, actual['Mounts']), 'open_archiver_isolation_refused')
        self.ids[role] = actual['Id']

    def sql(self, statement):
        return self.docker.call('exec', '-i', self.ids['database'], 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                                '-U', 'fixture_db', '-d', 'open_archive', data=statement.encode())

    def wait(self, check):
        while True:
            try:
                if check(): return
            except runtime.RecipeError as error:
                if error.code != 'command_failed': raise
            require(all(self.docker.inspect('container', value)['State']['Running'] for value in self.ids.values()), 'open_archiver_container_stopped')
            require(time.monotonic() < self.deadline, 'open_archiver_readiness_timed_out')
            time.sleep(0.25)

    def read(self, target, *, invalid_key=False):
        require(target in TARGETS and type(invalid_key) is bool and (not invalid_key or target == 'frontend'), 'open_archiver_target_refused')
        raw = self.docker.call('exec', '-i', self.ids['transport'], 'curl', '--disable', '--silent', '--show-error',
            '--noproxy', '*', '--proto', '=http', '--max-time', '3', '--max-filesize', str(MAX_HTTP), '--max-redirs', '0',
            '--config', '-', '--write-out', '\n%{http_code}', TARGETS[target],
            data=b'header = "X-API-KEY: fixture-invalid-key"\n' if invalid_key else b'')
        require(4 <= len(raw) <= MAX_HTTP + 4 and raw[-4:-3] == b'\n' and raw[-3:].isdigit(), 'open_archiver_response_refused')
        return int(raw[-3:]), raw[:-4]

    def search_ready(self):
        status, raw = self.read('search')
        return status == 200 and contracts.digest(metadata.decode_json(raw)) == contracts.digest({'status': 'available'})

    def start(self):
        password, cache_password, search_key = (secrets.token_hex(32) for _ in range(3))
        self.create('database', {'POSTGRES_DB': 'open_archive', 'POSTGRES_USER': 'fixture_db', 'POSTGRES_PASSWORD': password},
            ('/var/lib/postgresql/data:rw,uid=70,gid=70,mode=0700,size=1073741824', '/var/run/postgresql:rw,uid=70,gid=70,mode=0700,size=16777216', '/tmp:rw,uid=70,gid=70,mode=0700,size=33554432'),
            ('postgres', '-c', 'listen_addresses=127.0.0.1'))
        self.wait(lambda: self.sql('SELECT 1;') == b'1\n')
        require(self.docker.call('exec', self.ids['database'], 'postgres', '--version').decode().strip() == 'postgres (PostgreSQL) 17.12', 'open_archiver_database_identity_refused')
        self.create('transport', {}, command=('600',), entrypoint='sleep')
        require(self.docker.call('exec', self.ids['transport'], 'curl', '--version').decode().startswith('curl 8.23.0 '), 'open_archiver_transport_identity_refused')
        self.create('cache', {}, ('/data:rw,uid=1000,gid=1000,mode=0700,size=67108864', '/tmp:rw,uid=1000,gid=1000,mode=0700,size=16777216'),
            ('valkey-server', '--bind', '127.0.0.1', '--protected-mode', 'yes', '--requirepass', cache_password, '--save', '', '--appendonly', 'no', '--maxmemory', '64mb'))
        cache_version = self.docker.call('exec', self.ids['cache'], 'valkey-server', '--version').decode()
        require(re.search(r'\bv=8\.1\.12\b', cache_version) is not None, 'open_archiver_cache_identity_refused')
        self.wait(lambda: self.docker.call('exec', '-i', self.ids['cache'], 'valkey-cli', '--raw', data=('AUTH ' + cache_password + '\nPING\nQUIT\n').encode()).splitlines() == [b'OK', b'PONG'])
        self.create('search', {'MEILI_MASTER_KEY': search_key, 'MEILI_ENV': 'production', 'MEILI_NO_ANALYTICS': 'true',
            'MEILI_HTTP_ADDR': '127.0.0.1:7700', 'MEILI_DB_PATH': '/meili_data/data.ms', 'MEILI_MAX_INDEXING_MEMORY': '128mb'},
            ('/meili_data:rw,uid=1000,gid=1000,mode=0700,size=536870912', '/tmp:rw,uid=1000,gid=1000,mode=0700,size=33554432'))
        require(self.docker.call('exec', self.ids['search'], '/bin/meilisearch', '--version').decode().strip() == 'meilisearch 1.38.2', 'open_archiver_search_identity_refused')
        self.wait(self.search_ready)
        self.create('app', {'NODE_ENV': 'production', 'PORT_BACKEND': '4000', 'PORT_FRONTEND': '3000', 'PORT': '3000',
            'APP_URL': 'http://127.0.0.1:3000', 'ORIGIN': 'http://127.0.0.1:3000',
            'DATABASE_URL': 'postgresql://fixture_db:' + password + '@127.0.0.1:5432/open_archive',
            'REDIS_HOST': '127.0.0.1', 'REDIS_PORT': '6379', 'REDIS_PASSWORD': cache_password, 'REDIS_TLS_ENABLED': 'false',
            'MEILI_HOST': 'http://127.0.0.1:7700', 'MEILI_MASTER_KEY': search_key,
            'STORAGE_TYPE': 'local', 'STORAGE_LOCAL_ROOT_PATH': '/var/data/open-archiver', 'STORAGE_ENCRYPTION_KEY': secrets.token_hex(32),
            'JWT_SECRET': secrets.token_hex(32), 'JWT_EXPIRES_IN': '1h', 'ENCRYPTION_KEY': secrets.token_hex(32),
            'ENABLE_DELETION': 'false', 'ALL_INCLUSIVE_ARCHIVE': 'false', 'IS_DEMO': 'false', 'INDEX_RECONCILE_ENABLED': 'false',
            'INGESTION_WORKER_CONCURRENCY': '1', 'INGESTION_EMAIL_CONCURRENCY': '1', 'INDEXING_WORKER_CONCURRENCY': '1',
            'INDEXING_WORKER_MAX_OLD_SPACE_MB': '256', 'NODE_OPTIONS': '--max-old-space-size=256', 'MEILI_INDEXING_CHUNK': '1',
            'TIKA_URL': 'http://127.0.0.1:9998', 'LOG_LEVEL': 'silent', 'XDG_CACHE_HOME': '/tmp/cache',
            'PNPM_HOME': '/tmp/pnpm', 'TMPDIR': '/tmp'},
            ('/tmp:rw,uid=1000,gid=1000,mode=0700,size=134217728', '/var/data/open-archiver:rw,uid=1000,gid=1000,mode=0700,size=268435456'))
        self.verify_app()
        require(self.sql('SELECT (SELECT COUNT(*) FROM public.ingestion_sources), (SELECT COUNT(*) FROM public.archived_emails), (SELECT COUNT(*) FROM public.api_keys);') == b'0|0|0\n', 'open_archiver_archive_not_empty')

    def verify_app(self):
        actual = metadata.decode_json(self.docker.call('exec', self.ids['app'], 'node', '-e', ASSET_COMMAND))
        require(contracts.digest(actual) == contracts.digest({'assets': self.settings['assets'], 'node': self.settings['images']['app']['version'], 'version': self.settings['version']}), 'open_archiver_app_assets_refused')
        self.wait(lambda: self.read('backend')[0] == 401)
        self.wait(lambda: self.read('frontend')[0] == 401)
        require(self.read('frontend', invalid_key=True)[0] == 401, 'open_archiver_invalid_key_accepted')
        require(self.sql('SELECT COUNT(*) FROM drizzle.__drizzle_migrations;') == (str(self.settings['migration_count']) + '\n').encode(), 'open_archiver_migration_refused')

    def cleanup(self):
        failed = False
        for role in reversed(self.started):
            try:
                name = self.names[role]
                if not self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip(): continue
                actual = self.docker.inspect('container', name); expected = self.settings['images'][role]
                require(actual['Config']['Labels'].get(LABEL) == self.nonce and actual['Config']['Image'] == expected['image'] and
                        actual['Image'] == expected['image_config'] and actual['Name'] == '/' + name and re.fullmatch('[0-9a-f]{64}', actual['Id']) is not None, 'open_archiver_cleanup_ownership_refused')
                self.docker.call('container', 'rm', '--force', '--volumes', actual['Id'])
                require(not self.docker.call('container', 'ls', '-aq', '--filter', 'name=^/' + name + '$').strip(), 'open_archiver_cleanup_failed')
            except (runtime.RecipeError, KeyError, ValueError, TypeError): failed = True
        require(not failed, 'open_archiver_cleanup_failed')


def phase(docker, settings):
    sandbox = Sandbox(docker, settings)
    try:
        sandbox.start()
        return dict(PHASE_RECEIPT)
    finally: sandbox.cleanup()


def run(settings):
    fingerprint = inputs(settings); docker = runtime.Docker(); images(docker, settings)
    phases = {}
    for name in ('baseline_bootstrap', 'identical_bootstrap_control'):
        stage = 'inputs'
        try:
            require(inputs(config()) == fingerprint, 'open_archiver_inputs_changed')
            stage = 'execution'; result = phase(docker, settings)
            require(contracts.digest(result) == contracts.digest(PHASE_RECEIPT), 'open_archiver_receipt_refused')
            stage = 'inputs'; require(inputs(config()) == fingerprint, 'open_archiver_inputs_changed')
            phases[name] = result
        except (runtime.RecipeError, OSError, KeyError, ValueError, TypeError):
            raise runtime.RunFailure('open_archiver_preflight_failed', name, stage, 'baseline_bootstrap' in phases) from None
    return {'schema_version': 1, 'backend_id': 'open-archiver', 'version': settings['version'], 'scope': settings['scope'],
            'status': 'bootstrap_checks_passed', 'inputs_digest': fingerprint, 'phases': phases, 'cleanup': 'completed',
            'compatibility': 'untested', 'candidate_version_tested': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--run', action='store_true')
    args = parser.parse_args(argv); previous = {}
    try:
        settings = config()
        if not args.run:
            print(json.dumps({'status': 'not_executed', **PHASE_RECEIPT})); return 0
        def interrupted(signum, frame): raise runtime.RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        print(json.dumps(run(settings), sort_keys=True)); return 0
    except (runtime.RecipeError, metadata.ValidationError, OSError, KeyError, ValueError, TypeError) as error:
        detail = {'phase': error.phase_name, 'stage': error.stage, 'baseline_passed': error.baseline_passed} if isinstance(error, runtime.RunFailure) else {}
        print(json.dumps({'status': 'infrastructure_failed', 'error': 'open_archiver_preflight_failed', 'compatibility': 'untested', **detail})); return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
