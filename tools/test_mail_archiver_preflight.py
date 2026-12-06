"""Fictional Docker/HTTP boundary tests; never start servers or hosted workflows."""
import contextlib
import copy
import http.client
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from compatibility import mail_archiver_preflight as preflight


class FakeDocker:
    def __init__(self):
        self.calls, self.containers = [], {}
        self.settings = preflight.config()
        self.revoked = False
        self.accounts = []
        self.stats = {'emails': 0, 'accounts': 0, 'attachments': 0, 'databaseSizeInMB': 'fixture-restricted'}
        self.refuse_revoked = True
        self.fail_create = None

    def inspect(self, kind, name):
        if kind == 'image':
            role = 'app' if name == preflight.APP else 'database'
            return {'Id': self.settings[role]['image_config'], 'Os': 'linux', 'Architecture': 'amd64',
                    'Config': {'Labels': {'org.opencontainers.image.revision': preflight.SOURCE}, 'Env': ['PG_VERSION=17.12']}}
        if name in self.containers: return self.containers[name]
        return next(value for value in self.containers.values() if name == value['Id'])

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if args[:2] == ('container', 'create'):
            name = args[args.index('--name') + 1]
            role = 'database' if name.endswith('-database') else 'app'
            label, nonce = args[args.index('--label') + 1].split('=', 1)
            self.revoked = False
            self.containers[name] = {'Id': ('d' if role == 'database' else 'a') * 64, 'Name': '/' + name,
                'Image': self.settings[role]['image_config'], 'Config': {'Labels': {label: nonce}, 'Image': self.settings[role]['image'], 'User': args[args.index('--user') + 1]},
                'HostConfig': {'NetworkMode': args[args.index('--network') + 1], 'PortBindings': None, 'ReadonlyRootfs': True,
                               'Privileged': False, 'Binds': None, 'CapDrop': ['ALL'], 'CapAdd': None, 'SecurityOpt': ['no-new-privileges']},
                'Mounts': [{'Type': 'tmpfs'}], 'State': {'Running': True}}
            if self.fail_create == role: raise preflight.runtime.RecipeError('command_failed')
        if args[:2] == ('container', 'ls'):
            name = args[-1].removeprefix('name=^/').removesuffix('$')
            return self.containers[name]['Id'].encode() if name in self.containers else b''
        if args[:2] == ('container', 'rm'):
            for name in list(self.containers):
                if self.containers[name]['Id'] == args[-1]: del self.containers[name]
        if args[0] == 'exec':
            if 'postgres' in args and '--version' in args: return b'postgres (PostgreSQL) 17.12\n'
            if 'psql' in args:
                statement = kwargs['data'].decode()
                if statement == 'SELECT 1;' or 'WHERE "IsAdmin"' in statement: return b'1\n'
                if 'COUNT(*)' in statement: return b'0\n'
                if statement.startswith('UPDATE '): self.revoked = True; return b'1\n'
            if args[-1] == preflight.HTTP_COMMAND:
                request = kwargs['data'].decode()
                status = 200 if 'Authorization:' in request and not (self.revoked and self.refuse_revoked) else 401
                body = self.stats if request.startswith('GET /api/v1/stats ') else self.accounts
                data = json.dumps(body).encode()
                return f'HTTP/1.1 {status} Fixture\r\nContent-Length: {len(data)}\r\n\r\n'.encode() + data
        return b''


class PreflightTests(unittest.TestCase):
    def test_preview_never_contacts_docker_or_network(self):
        out = io.StringIO()
        with patch.object(preflight.runtime, 'Docker', side_effect=AssertionError('must not execute')), contextlib.redirect_stdout(out):
            self.assertEqual(preflight.main([]), 0)
        self.assertEqual(json.loads(out.getvalue())['status'], 'not_executed')

    def test_changed_pins_platform_version_limits_and_boolean_schema_are_refused(self):
        original = preflight.config()
        for key, value in (('version', 'fixture-other'), ('source_commit', 'a' * 40), ('platform', 'linux/arm64'), ('readiness_seconds', 600), ('schema_version', True)):
            changed = {**original, key: value}
            with patch.object(preflight.metadata, 'load_json', return_value=changed), self.assertRaises(preflight.runtime.RecipeError): preflight.config()
        changed = copy.deepcopy(original); changed['database']['image'] = 'postgres:latest'
        with self.assertRaises(preflight.runtime.RecipeError): preflight.Sandbox(FakeDocker(), changed)

    def test_image_config_source_or_database_version_drift_refuses_before_creation(self):
        for kind in ('Architecture', 'Id', 'revision', 'version'):
            docker = FakeDocker(); inspect = docker.inspect
            def changed(resource, name):
                value = inspect(resource, name)
                if kind in ('Architecture', 'Id'): value[kind] = 'fixture-other'
                elif kind == 'revision': value['Config']['Labels']['org.opencontainers.image.revision'] = 'a' * 40
                else: value['Config']['Env'] = ['PG_VERSION=fixture-other']
                return value
            with patch.object(docker, 'inspect', side_effect=changed), self.assertRaises(preflight.runtime.RecipeError): preflight.images(docker, preflight.config())
            self.assertFalse(docker.containers)

    def test_both_fresh_bootstraps_are_not_mail_adapter_or_candidate_compatibility(self):
        docker = FakeDocker()
        with patch.object(preflight.runtime, 'Docker', return_value=docker): result = preflight.run(preflight.config())
        self.assertEqual(set(result['phases']), {'baseline_bootstrap', 'identical_bootstrap_control'})
        self.assertEqual(result['cleanup'], 'completed')
        self.assertEqual(result['compatibility'], 'untested')
        self.assertFalse(docker.containers)
        for phase in result['phases'].values():
            self.assertEqual(phase['checks'], preflight.CHECKS)
            self.assertEqual(phase['mail_fixtures'], 0)
            self.assertIs(phase['dart_executed'], False)
        for forbidden in ('fixture-admin', 'fixture-reader', 'reader@fixtures.example', 'Authorization', 'Password'):
            self.assertNotIn(forbidden, json.dumps(result))

    def test_container_arguments_preserve_isolation_and_bounded_writable_scratch(self):
        docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config())
        sandbox.start()
        creates = [args for args, _ in docker.calls if args[:2] == ('container', 'create')]
        self.assertEqual(creates[0][creates[0].index('--network') + 1], 'none')
        self.assertEqual(creates[1][creates[1].index('--network') + 1], 'container:' + 'd' * 64)
        for args in creates:
            for required in ('--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '--cpus', '--pids-limit', '--log-driver', 'none', '--ulimit', 'core=0'):
                self.assertIn(required, args)
            for forbidden in ('--publish', '--privileged', '--mount', '--volume', '-v', '--env-file'):
                self.assertNotIn(forbidden, args)
        self.assertIn('/app/uploads:rw,uid=1654,gid=1654,mode=0700,size=268435456', creates[1])
        self.assertIn('/app/exports:rw,uid=1654,gid=1654,mode=0700,size=268435456', creates[1])
        sandbox.cleanup(); self.assertFalse(docker.containers)

    def test_actual_host_mount_or_network_drift_is_refused_and_cleaned(self):
        for kind in ('network', 'mount', 'privileged', 'readonly'):
            docker = FakeDocker(); inspect = docker.inspect
            def changed(resource, name):
                value = inspect(resource, name)
                if resource == 'container':
                    if kind == 'network': value['HostConfig']['NetworkMode'] = 'bridge'
                    elif kind == 'mount': value['Mounts'] = [{'Type': 'bind'}]
                    elif kind == 'privileged': value['HostConfig']['Privileged'] = True
                    else: value['HostConfig']['ReadonlyRootfs'] = False
                return value
            with patch.object(docker, 'inspect', side_effect=changed), self.assertRaises(preflight.runtime.RecipeError): preflight.phase(docker, preflight.config())
            self.assertFalse(docker.containers)

    def test_partial_creation_or_phase_exception_removes_owned_containers_by_id(self):
        for role in ('database', 'app'):
            docker = FakeDocker(); docker.fail_create = role
            with self.assertRaises(preflight.runtime.RecipeError): preflight.phase(docker, preflight.config())
            self.assertFalse(docker.containers)
            self.assertTrue(all(len(args[-1]) == 64 for args, _ in docker.calls if args[:2] == ('container', 'rm')))

    def test_cleanup_refuses_foreign_label_name_and_image_without_pruning(self):
        for kind in ('label', 'name', 'image'):
            docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config()); sandbox.start()
            app = docker.containers[sandbox.names['app']]
            if kind == 'label': app['Config']['Labels'][preflight.LABEL] = 'fixture-foreign'
            elif kind == 'name': app['Name'] = '/fixture-foreign'
            else: app['Config']['Image'] = 'fixture/image:latest'
            with self.assertRaises(preflight.runtime.RecipeError): sandbox.cleanup()
            self.assertIn(sandbox.names['app'], docker.containers)
            self.assertFalse(any('prune' in args for args, _ in docker.calls))

    def test_fixed_http_paths_and_header_injection_are_refused_before_transport(self):
        docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config()); sandbox.ids['database'] = 'd' * 64
        for path in ('https://example.invalid/api/v1/accounts', '/api/v1/accounts?fixture=x', '/api/v1/emails', '/admin/delete'):
            with self.assertRaises(preflight.runtime.RecipeError): sandbox.read(path)
        with self.assertRaises(preflight.runtime.RecipeError): sandbox.read('/api/v1/accounts', 'fixture-reader\r\nHost: fixture')
        self.assertFalse(docker.calls)

    def test_raw_http_is_loopback_only_and_shell_never_interprets_request_or_token(self):
        docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config()); sandbox.ids['database'] = 'd' * 64
        self.assertEqual(sandbox.read('/api/v1/accounts', 'fixture-reader')[0], 200)
        args, options = docker.calls[-1]
        self.assertEqual(args, ('exec', '-i', 'd' * 64, 'sh', '-c', preflight.HTTP_COMMAND))
        self.assertIn('nc -w 10 127.0.0.1 5000', args[-1])
        self.assertIn('exec 3<&0', args[-1])
        self.assertIn('wait "$request_writer"', args[-1])
        self.assertNotIn('fixture-reader', args)
        self.assertIn(b'Authorization: Bearer fixture-reader\r\n', options['data'])
        self.assertIn(b'Connection: close\r\n', options['data'])

    def test_reader_fixture_is_nonadmin_with_no_password_and_hash_only_key_storage(self):
        docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config()); sandbox.ids['database'] = 'd' * 64
        token = 'fixture-reader-token'
        digest = preflight.seed_reader(sandbox, token)
        statement = docker.calls[-1][1]['data'].decode()
        self.assertNotIn(token, statement)
        self.assertIn(digest, statement)
        self.assertNotIn('PasswordHash', statement)
        self.assertIn('FALSE,FALSE,TRUE', statement)
        self.assertNotIn('INSERT INTO mail_archiver."MailAccounts"', statement)
        with self.assertRaises(preflight.runtime.RecipeError): preflight.seed_reader(sandbox, "fixture-reader';DELETE")

    def test_invalid_empty_archive_or_revoke_results_fail_and_always_clean(self):
        for kind in ('accounts', 'type', 'negative', 'extra', 'revoked'):
            docker = FakeDocker()
            if kind == 'accounts': docker.accounts = [{'id': 1}]
            elif kind == 'type': docker.stats['emails'] = False
            elif kind == 'negative': docker.stats['accounts'] = -1
            elif kind == 'extra': docker.stats['fixture-sensitive'] = 'fixture-secret'
            else: docker.refuse_revoked = False
            with self.assertRaises(preflight.runtime.RecipeError): preflight.phase(docker, preflight.config())
            self.assertFalse(docker.containers)

    def test_malformed_truncated_and_oversized_http_cannot_be_accepted(self):
        docker = FakeDocker(); sandbox = preflight.Sandbox(docker, preflight.config()); sandbox.ids['database'] = 'd' * 64
        for raw in (b'fixture-sensitive', b'HTTP/1.1 200 Fixture\r\nContent-Length: 50\r\n\r\n[]', b' ' * (preflight.metadata.MAX_BYTES + 1)):
            with patch.object(docker, 'call', return_value=raw), self.assertRaises((preflight.runtime.RecipeError, http.client.HTTPException)):
                sandbox.read('/api/v1/accounts')

    def test_readiness_connection_race_is_retried_but_deadline_is_bounded(self):
        sandbox = preflight.Sandbox(FakeDocker(), preflight.config())
        with patch.object(preflight.time, 'sleep'), patch.object(preflight.time, 'monotonic', side_effect=[0, 1]):
            check = Mock(side_effect=[http.client.RemoteDisconnected(), True]); sandbox.wait(check)
            self.assertEqual(check.call_count, 2)
        with patch.object(preflight.time, 'monotonic', side_effect=[0, 121]), self.assertRaises(preflight.runtime.RecipeError): sandbox.wait(lambda: False)

    def test_baseline_failure_input_drift_or_interruption_cannot_run_control(self):
        with patch.object(preflight.runtime, 'Docker', return_value=FakeDocker()), patch.object(preflight, 'phase', side_effect=preflight.runtime.RecipeError('command_failed')) as phase, self.assertRaises(preflight.runtime.RecipeError):
            preflight.run(preflight.config())
        self.assertEqual(phase.call_count, 1)
        with patch.object(preflight.runtime, 'Docker', return_value=FakeDocker()), patch.object(preflight, 'phase', return_value=preflight.PHASE_RECEIPT) as phase, patch.object(preflight, 'inputs', side_effect=['fixture-a', 'fixture-a', 'fixture-b']), self.assertRaises(preflight.runtime.RecipeError) as error:
            preflight.run(preflight.config())
        self.assertEqual(phase.call_count, 1)
        self.assertEqual(error.exception.code, 'preflight_inputs_changed')
        docker = FakeDocker()
        with patch.object(preflight, 'seed_reader', side_effect=KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt): preflight.phase(docker, preflight.config())
        self.assertFalse(docker.containers)

    def test_errors_never_echo_exception_prose_or_invent_cleanup_success(self):
        for error in (ValueError('fixture-sensitive'), preflight.runtime.RecipeError('fixture-sensitive'), preflight.runtime.RecipeError('preflight_cleanup_failed')):
            out = io.StringIO()
            with patch.object(preflight, 'run', side_effect=error), contextlib.redirect_stdout(out): self.assertEqual(preflight.main(['--run']), 1)
            value = json.loads(out.getvalue())
            self.assertEqual(value['status'], 'infrastructure_failed')
            self.assertNotIn('cleanup', value)
            self.assertNotIn('fixture-sensitive', out.getvalue())

    def test_command_and_validator_source_drift_change_input_fingerprint(self):
        settings = preflight.config(); before = preflight.inputs(settings); read = Path.read_bytes
        for changed in ('mail_archiver_preflight.py', 'bichon_recipe.py', 'contracts.py', 'validate.py', 'bounded_command.py'):
            with patch.object(Path, 'read_bytes', lambda path: read(path) + b'\n# fixture-change\n' if path.name == changed else read(path)):
                self.assertNotEqual(preflight.inputs(settings), before)

    def test_missing_extra_or_type_changed_receipt_cannot_pass(self):
        for change in ('missing', 'extra', 'type'):
            value = copy.deepcopy(preflight.PHASE_RECEIPT)
            if change == 'missing': value['checks'].pop()
            elif change == 'extra': value['fixture-sensitive'] = 'fixture-secret'
            else: value['mail_fixtures'] = False
            with patch.object(preflight.runtime, 'Docker', return_value=FakeDocker()), patch.object(preflight, 'phase', return_value=value), self.assertRaises(preflight.runtime.RecipeError) as error:
                preflight.run(preflight.config())
            self.assertEqual(error.exception.code, 'preflight_receipt_missing_or_invalid')


if __name__ == '__main__': unittest.main()
