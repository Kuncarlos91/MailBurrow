"""Fictional fixture/bridge/receipt tests; live upstream execution is separate."""
import base64
import contextlib
import copy
import http.client
import io
import json
import os
from pathlib import Path
import re
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from compatibility import mail_archiver_recipe as recipe
from test_mail_archiver_preflight import FakeDocker as BootstrapDocker


def context():
    return {'server_version': '2611.2', 'reader_token': 'fixture-active-reader', 'revoked_reader_token': 'fixture-revoked-reader', 'expired_reader_token': 'fixture-expired-reader',
            'own_account': '1', 'other_account': '2', 'own_message': '3', 'own_attachment': '1',
            'own_attachment_bytes': 'Zml4dHVyZQ==', 'other_message': '43', 'other_attachment': '7'}


def phase_receipt():
    return {'status': 'adapter_checks_passed', 'server_version': '2611.2', 'checks': recipe.CHECKS, 'fault_checks': recipe.mail_archiver_faults.CHECKS, 'expired_reader_refused': True, 'fixture_accounts': 2, 'fixture_messages': 60, 'fixture_attachments': 9}


class Sandbox:
    def __init__(self): self.cleaned = False; self.settings = recipe.preflight.config(); self.ids = {'database': 'd' * 64, 'transport': 'c' * 64}
    def start(self): pass
    def cleanup(self): self.cleaned = True


class TransportDocker(BootstrapDocker):
    fail_transport = False
    def inspect(self, kind, name):
        if kind == 'image' and name == recipe.TRANSPORT_IMAGE:
            value = recipe.transport_config()
            return {'Os': 'linux', 'Architecture': 'amd64', 'Id': value['image_config'], 'Config': {'Labels': {'version': value['version'], 'org.opencontainers.image.source': value['source']}}}
        if kind == 'image' and name in {row['image'] for row in recipe.CANDIDATES.values()}:
            row = next(row for row in recipe.CANDIDATES.values() if row['image'] == name)
            return {'Os': 'linux', 'Architecture': 'amd64', 'Id': row['image_config'], 'Config': {'Labels': {'org.opencontainers.image.revision': row['source_commit'], 'org.opencontainers.image.source': 'https://github.com/s1t5/mail-archiver'}}}
        return super().inspect(kind, name)
    def call(self, *args, **kwargs):
        if args[:2] == ('container', 'create') and recipe.TRANSPORT_IMAGE in args:
            self.calls.append((args, kwargs)); name = args[args.index('--name') + 1]
            label, nonce = args[args.index('--label') + 1].split('=', 1)
            self.containers[name] = {'Id': 'c' * 64, 'Name': '/' + name, 'Image': recipe.transport_config()['image_config'],
                'Config': {'Image': recipe.TRANSPORT_IMAGE, 'User': '100:101', 'Labels': {label: nonce}}, 'Mounts': [],
                'HostConfig': {'NetworkMode': 'container:' + 'd' * 64, 'PortBindings': None, 'ReadonlyRootfs': True,
                               'Privileged': False, 'Binds': None, 'CapDrop': ['ALL'], 'CapAdd': None, 'SecurityOpt': ['no-new-privileges']}}
            if self.fail_transport: raise recipe.runtime.RecipeError('command_failed')
            return b''
        if args[:3] == ('exec', 'c' * 64, 'curl'): return b'curl 8.23.0 (fixture)\n'
        return super().call(*args, **kwargs)


class RecipeTests(unittest.TestCase):
    def test_candidate_snapshot_is_closed_and_excludes_prereleases(self):
        original = recipe.candidates()
        self.assertEqual(set(original['candidates']), {'2611.3'})
        load = recipe.metadata.load_json
        for field, value in (('prerelease', True), ('release_id', True), ('source_commit', 'a' * 40), ('image', 's1t5/mailarchiver:latest')):
            changed = copy.deepcopy(original); changed['candidates']['2611.3'][field] = value
            def modified(path):
                return changed if path.name == 'mail-archiver-adapter-candidates.json' else load(path)
            with patch.object(recipe.metadata, 'load_json', side_effect=modified), self.assertRaises(recipe.runtime.RecipeError): recipe.candidates()
        for version in ('2611.3.1', 'latest', '', 'fixture-version'):
            with self.assertRaises(recipe.runtime.RecipeError): recipe.version_settings(recipe.preflight.config(), version)

    def test_candidate_profile_cannot_change_database_image_limits_or_scope(self):
        original = recipe.version_settings(recipe.preflight.config(), '2611.3')
        for field, value in (('version', '2611.3.1'), ('source_commit', 'a' * 40), ('readiness_seconds', 600), ('scope', 'fixture-scope')):
            with self.assertRaises(recipe.runtime.RecipeError): recipe.AdapterSandbox(None, {**original, field: value})
        for role in ('app', 'database'):
            changed = copy.deepcopy(original); changed[role]['image'] = 'fixture/image:latest'
            with self.assertRaises(recipe.runtime.RecipeError): recipe.AdapterSandbox(None, changed)
        self.assertEqual(original['database'], recipe.preflight.config()['database'])

    def test_candidate_image_metadata_drift_refuses_before_container_creation(self):
        settings = recipe.version_settings(recipe.preflight.config(), '2611.3')
        for field in ('Id', 'Architecture', 'revision', 'source'):
            docker = TransportDocker(); inspect = docker.inspect
            def modified(kind, name):
                value = inspect(kind, name)
                if kind == 'image' and name == settings['app']['image']:
                    if field in ('Id', 'Architecture'): value[field] = 'fixture-drift'
                    else: value['Config']['Labels']['org.opencontainers.image.' + field] = 'fixture-drift'
                return value
            with patch.object(docker, 'inspect', side_effect=modified), self.assertRaises(recipe.runtime.RecipeError): recipe.prepare_images(docker, settings)
            self.assertFalse(docker.containers)

    def test_candidate_boot_and_cleanup_keep_selected_image_and_disable_extra_services(self):
        docker = TransportDocker(); settings = recipe.version_settings(recipe.preflight.config(), '2611.3'); docker.settings = settings
        sandbox = recipe.AdapterSandbox(docker, settings); sandbox.start()
        app = next(args for args, _ in docker.calls if args[:2] == ('container', 'create') and settings['app']['image'] in args)
        for value in ('--no-healthcheck', 'Metrics__Enabled=false', 'RawMessages__FileSystem__OrphanCleanupEnabled=false', '1654:1654'):
            self.assertIn(value, app)
        self.assertFalse(any('MAILARCHIVER_HEALTH_API_KEY' in value for value in app))
        sandbox.cleanup(); self.assertFalse(docker.containers)

    def test_security_stamp_is_seeded_only_for_reviewed_schema(self):
        value = recipe.fixtures.data()
        keys = {'reader': 'fixture-active-reader', 'other': 'fixture-other-reader', 'revoked': 'fixture-revoked-reader'}
        baseline = recipe.fixtures.seed_sql(value, keys, version='2611.2')
        candidate = recipe.fixtures.seed_sql(value, keys, version='2611.3')
        self.assertNotIn('SecurityStamp', baseline)
        self.assertIn('"SecurityStamp"', candidate)
        self.assertIn("replace(gen_random_uuid()::text,'-','')", candidate)
        for version in ('2611.3.1', 'latest', ''):
            with self.assertRaises(recipe.runtime.RecipeError): recipe.fixtures.seed_sql(value, keys, version=version)

    def test_candidate_phases_require_their_own_version_bound_receipts(self):
        settings = recipe.preflight.config()
        def phase(docker, flutter, profile): return recipe.phase_receipt(profile)
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', side_effect=phase) as execute:
            result = recipe.run('fixture-flutter', settings, '2611.3')
        self.assertEqual([call.args[2]['version'] for call in execute.call_args_list], ['2611.2', '2611.3'])
        self.assertEqual(result['phases']['candidate']['server_version'], '2611.3')
        self.assertIs(result['candidate_version_tested'], True)
        self.assertEqual(result['compatibility'], 'untested')
        self.assertNotEqual(result['inputs'], recipe.execution_inputs(settings))
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', return_value=phase_receipt()), self.assertRaises(recipe.runtime.RunFailure) as error:
            recipe.run('fixture-flutter', settings, '2611.3')
        self.assertEqual(error.exception.phase_name, 'candidate'); self.assertTrue(error.exception.baseline_passed)

    def test_candidate_preview_is_offline_and_cannot_claim_execution(self):
        output = io.StringIO()
        with patch.object(recipe.runtime, 'Docker', side_effect=AssertionError('must not execute')), contextlib.redirect_stdout(output):
            self.assertEqual(recipe.main(['--candidate', '2611.3']), 0)
        value = json.loads(output.getvalue())
        self.assertEqual(value['scope'], recipe.CANDIDATE_SCOPE)
        self.assertEqual(value['candidate_version'], '2611.3')
        self.assertIs(value['candidate_version_tested'], False)

    def test_fixture_is_deterministic_and_scopes_two_accounts_sixty_messages_nine_attachments(self):
        value = recipe.fixtures.data()
        self.assertEqual(value, recipe.fixtures.data())
        self.assertEqual(len(value['accounts']), 2)
        self.assertEqual([sum(m['account_id'] == account for m in value['messages']) for account in (1, 2)], [40, 20])
        self.assertEqual(len(value['attachments']), 9)
        for attachment in value['attachments']:
            content = next(c for c in value['contents'] if c['id'] == attachment['content_id'])
            raw = base64.b64decode(content['content'])
            self.assertEqual(len(raw), attachment['size'])
            self.assertEqual(recipe.hashlib.sha256(raw).hexdigest(), content['hash'])
        missing_date = next(row for row in value['messages'] if row['id'] == 16)
        self.assertEqual(missing_date['sent'], '1970-01-01T00:00:00Z')
        self.assertEqual(recipe.fixtures.sample(value, 2)[0]['message_id'], 43)

    def test_sql_keeps_body_and_credentials_out_of_sql_syntax_and_guards_empty_target(self):
        value = recipe.fixtures.data()
        attack = "fixture-body'); DROP TABLE fixture; --\n\\."
        value['messages'][0]['body'] = attack
        credentials = {'reader': 'fixture-active-secret', 'other': 'fixture-control-secret', 'revoked': 'fixture-revoked-secret'}
        with patch.object(recipe.fixtures, 'data', return_value=value): query = recipe.fixtures.seed_sql(value, credentials)
        self.assertTrue(attack not in query, 'Fixture body appeared in SQL syntax')
        for token in credentials.values(): self.assertTrue(token not in query, 'Credential plaintext appeared in SQL')
        encoded = re.search(r"decode\('([A-Za-z0-9+/=]+)','base64'\),'UTF8'", query).group(1)
        payload = json.loads(base64.b64decode(encoded))
        self.assertEqual(payload['messages'][0]['body'], attack)
        self.assertEqual(len(payload['readers']), 2)
        self.assertEqual([row['owner'] for row in payload['keys']].count('fixture-reader'), 2)
        self.assertIn('fixture_target_not_empty', query)
        self.assertIn("FALSE,'','IMPORT'", query)
        self.assertNotIn('PasswordHash', query)
        self.assertTrue(query.startswith('BEGIN;'))

    def test_changed_fixture_wrong_credential_set_or_duplicate_credentials_refuses_sql(self):
        value = recipe.fixtures.data(); changed = copy.deepcopy(value); changed['accounts'][0]['id'] = True
        credentials = {'reader': 'fixture-active-reader', 'other': 'fixture-other-reader', 'revoked': 'fixture-revoked-reader'}
        for data, keys in ((changed, credentials), (value, {'reader': 'fixture-active-reader'}), (value, {key: 'fixture-same-reader' for key in credentials}), (value, {**credentials, 'other': 'fixture-reader\r\n'})):
            with self.assertRaises(recipe.runtime.RecipeError): recipe.fixtures.seed_sql(data, keys)

    def test_read_policy_accepts_only_consumed_routes_and_bounded_wire_queries(self):
        paths = ['/api/v1/accounts', '/api/v1/stats', '/api/v1/accounts/2/folders', '/api/v1/emails/43', '/api/v1/emails/43/attachments/7',
                 '/api/v1/emails?accountId=1&q=&page=1&pageSize=25&sortBy=sentDate&sortOrder=desc',
                 '/api/v1/emails?accountId=1&q&page=1&pageSize=25&sortBy=sentDate&sortOrder=desc',
                 '/api/v1/emails?q=clockwork&page=2&pageSize=25&folder=INBOX%2FFamily&from=2026-10-28&to=2026-10-28']
        self.assertTrue(all(recipe.allowed_read('GET', path) for path in paths))
        for method in ('POST', 'PUT', 'DELETE', 'HEAD'):
            self.assertTrue(all(not recipe.allowed_read(method, path) for path in paths))

    def test_external_mutation_raw_export_ambiguous_or_malformed_requests_refuse(self):
        paths = ['https://example.invalid/api/v1/accounts', '//example.invalid/api/v1/accounts', 'http://[fixture',
                 '/api/v1/accounts#fixture', '/api/v1/accounts?fixture=x', '/api/v1/emails/1/eml', '/api/v1/emails/1/raw', '/api/v1/emails/0',
                 '/api/v1/emails?q=x&page=0&pageSize=25', '/api/v1/emails?q=x&page=1&pageSize=26',
                 '/api/v1/emails?q=x&q=y&page=1&pageSize=25', '/api/v1/emails?q=%ff&page=1&pageSize=25',
                 '/api/v1/emails?q&&page=1&pageSize=25', '/api/v1/emails?q&page&pageSize=25', '/api/v1/emails?q&q=&page=1&pageSize=25',
                 '/api/v1/emails?q=%0a&page=1&pageSize=25', '/api/v1/emails?q=%zz&page=1&pageSize=25',
                 '/api/v1/emails?q=x&page=1&pageSize=25&from=2026-02-30', '/api/v1/emails?q=x&page=1&pageSize=25&fixture=x',
                 '/api/v1/emails?q=' + 'x' * 257 + '&page=1&pageSize=25']
        for path in paths:
            with self.subTest(path=path): self.assertFalse(recipe.allowed_read('GET', path))

    def test_wire_helper_uses_owned_namespace_and_stdin_not_shell_interpolation(self):
        class Docker:
            def call(self, *args, **kwargs):
                self.args, self.options = args, kwargs
                return b'[]\n200'
        sandbox = Sandbox(); sandbox.docker = Docker(); api = recipe.Api(sandbox)
        self.assertEqual(api.raw('GET', '/api/v1/accounts', 'fixture-reader'), (200, b'[]'))
        self.assertEqual(sandbox.docker.args[-1], 'http://127.0.0.1:5000/api/v1/accounts')
        self.assertIn('--disable', sandbox.docker.args)
        self.assertEqual(sandbox.docker.args[sandbox.docker.args.index('--max-redirs') + 1], '0')
        self.assertFalse(any(value in sandbox.docker.args for value in ('--location', '--header')))
        self.assertNotIn('fixture-reader', sandbox.docker.args)
        self.assertIn(b'Authorization: Bearer fixture-reader"\n', sandbox.docker.options['data'])
        for method, path, token in (('POST', '/api/v1/accounts', 'fixture-reader'), ('GET', 'https://example.invalid/api/v1/accounts', 'fixture-reader'), ('GET', '/api/v1/accounts', 'fixture-reader\r\n')):
            with self.assertRaises(recipe.runtime.RecipeError): api.raw(method, path, token)

    def test_wire_helper_refuses_malformed_truncated_or_oversized_responses_without_following_redirect(self):
        from unittest.mock import Mock
        sandbox = Sandbox(); sandbox.docker = Mock(); api = recipe.Api(sandbox)
        for raw in (b'fixture-sensitive', b'[]\nfixture', b' ' * (recipe.MAX_WIRE + 1) + b'\n200'):
            sandbox.docker.call.return_value = raw
            with self.assertRaises((recipe.runtime.RecipeError, http.client.HTTPException)): api.raw('GET', '/api/v1/accounts', 'fixture-reader')
        sandbox.docker.call.reset_mock()
        sandbox.docker.call.return_value = b'\n302'
        self.assertEqual(api.raw('GET', '/api/v1/accounts', 'fixture-reader')[0], 302)
        self.assertEqual(sandbox.docker.call.call_count, 1)

    def test_transport_pins_platform_source_and_config_drift_are_refused(self):
        original = recipe.transport_config()
        for key, value in (('schema_version', True), ('image', 'curlimages/curl:latest'), ('uid', 0), ('version', 'fixture-other'), ('source', 'https://example.invalid')):
            with patch.object(recipe.metadata, 'load_json', return_value={**original, key: value}), self.assertRaises(recipe.runtime.RecipeError): recipe.transport_config()
        docker = TransportDocker(); inspect = docker.inspect
        for key in ('Id', 'Architecture', 'source'):
            def changed(kind, name):
                value = inspect(kind, name)
                if kind == 'image' and name == recipe.TRANSPORT_IMAGE:
                    if key == 'source': value['Config']['Labels']['org.opencontainers.image.source'] = 'https://example.invalid'
                    else: value[key] = 'fixture-other'
                return value
            with patch.object(docker, 'inspect', side_effect=changed), self.assertRaises(recipe.runtime.RecipeError): recipe.prepare_images(docker, recipe.preflight.config())

    def test_all_containers_override_proxy_credentials_and_transport_has_no_mounts_or_ports(self):
        docker = TransportDocker(); sandbox = recipe.AdapterSandbox(docker, recipe.preflight.config())
        with patch.dict(os.environ, {'HTTP_PROXY': 'fixture-proxy-credential'}): sandbox.start()
        creates = [args for args, _ in docker.calls if args[:2] == ('container', 'create')]
        self.assertEqual(len(creates), 3)
        for args in creates:
            for name in recipe.PROXY_NAMES: self.assertIn(name + '=', args)
            self.assertNotIn('fixture-proxy-credential', args)
        transport = creates[-1]
        for value in ('--read-only', '--cap-drop', 'ALL', '--pids-limit', '--memory', '--no-healthcheck', '--log-driver', '--ulimit', 'core=0'): self.assertIn(value, transport)
        self.assertNotIn('--tmpfs', transport)
        self.assertEqual(transport[transport.index('--network') + 1], 'container:' + 'd' * 64)
        sandbox.cleanup(); self.assertFalse(docker.containers)

    def test_partial_transport_create_is_cleaned_before_parent_resources(self):
        docker = TransportDocker(); docker.fail_transport = True
        sandbox = recipe.AdapterSandbox(docker, recipe.preflight.config())
        with self.assertRaises(recipe.runtime.RecipeError): sandbox.start()
        sandbox.cleanup(); self.assertFalse(docker.containers)
        self.assertEqual([args[-1] for args, _ in docker.calls if args[:2] == ('container', 'rm')], ['c' * 64, 'a' * 64, 'd' * 64])

    def test_foreign_transport_is_not_deleted_and_parent_cleanup_still_runs(self):
        docker = TransportDocker(); sandbox = recipe.AdapterSandbox(docker, recipe.preflight.config()); sandbox.start()
        docker.containers[sandbox.transport_name]['Config']['Labels'][recipe.preflight.LABEL] = 'fixture-foreign'
        with self.assertRaises(recipe.runtime.RecipeError): sandbox.cleanup()
        self.assertEqual(set(docker.containers), {sandbox.transport_name})

    def test_seed_requires_exact_inventory_before_any_api_control(self):
        from unittest.mock import Mock
        sandbox = Mock(); sandbox.settings = recipe.preflight.config(); sandbox.sql.return_value = b'{"accounts":2}'
        with patch.object(recipe, 'Api', side_effect=AssertionError('must not accept incomplete fixtures')), self.assertRaises(recipe.runtime.RecipeError): recipe.seed(sandbox, recipe.fixtures.data())

    def test_other_reader_positive_controls_and_revocation_gate_context_creation(self):
        value = recipe.fixtures.data()
        own, own_content = recipe.fixtures.sample(value, 1); other, other_content = recipe.fixtures.sample(value, 2)
        class FixtureSandbox(Sandbox):
            revoked = False
            def sql(self, statement):
                if statement.startswith('UPDATE '): self.revoked = True; return b'1\n'
                return b'{"accounts":2,"messages":60,"attachments":9,"memberships":2,"keys":3}'
        class Api:
            def __init__(self, sandbox): self.sandbox = sandbox; self.calls = []
            def raw(self, method, path, token):
                self.calls.append((path, token))
                if self.sandbox.revoked and token.endswith('fixture-revoked'): return 401, b'{}'
                foreign = token.endswith('fixture-other')
                if path.endswith('/accounts'): return 200, json.dumps([{'id': 2 if foreign else 1}]).encode()
                if path.endswith('/stats'): return 200, json.dumps({'emails': 20 if foreign else 40, 'accounts': 1, 'attachments': 3 if foreign else 6}).encode()
                if path.endswith('/folders'): return 200, b'[{"name":"fixture-folder"}]'
                if path.startswith('/api/v1/emails?'): return 200, json.dumps({'totalItems': 20, 'items': [{'id': number} for number in range(41, 61)]}).encode()
                if '/attachments/' in path: return 200, base64.b64decode(other_content['content'] if foreign else own_content['content'])
                return 200, b'{}'
        sandbox = FixtureSandbox(); api = Api(sandbox)
        with patch.object(recipe, 'expiry_probe', return_value='fixture-expired-reader'), patch.object(recipe, 'Api', return_value=api), patch.object(recipe.secrets, 'token_urlsafe', side_effect=['fixture-active', 'fixture-other', 'fixture-revoked']): result = recipe.seed(sandbox, value)
        self.assertEqual(set(result), recipe.CONTEXT - {'server', 'ca_file', 'receipt'})
        self.assertNotIn('ma_fixture-other', json.dumps(result))
        self.assertIn((f"/api/v1/emails/{other['message_id']}/attachments/{other['id']}", 'ma_fixture-other'), api.calls)
        for broken in ('/attachments/', '/folders', '?'):
            sandbox = FixtureSandbox(); api = Api(sandbox); original = api.raw
            def refused(method, path, token):
                if broken in path and token.endswith('fixture-other'): return 404, b'{}'
                return original(method, path, token)
            with patch.object(recipe, 'Api', return_value=api), patch.object(api, 'raw', side_effect=refused), patch.object(recipe.secrets, 'token_urlsafe', side_effect=['fixture-active', 'fixture-other', 'fixture-revoked']), self.assertRaises(recipe.runtime.RecipeError): recipe.seed(sandbox, value)

    @unittest.skipUnless(recipe.shutil.which('openssl'), 'OpenSSL is required for the loopback HTTPS bridge')
    def test_real_tls_bridge_preserves_verification_and_cannot_use_control_token_or_mutation(self):
        class Api:
            calls = []
            def raw(self, *args): self.calls.append(args); return 200, b'[]'
        api = Api()
        with tempfile.TemporaryDirectory() as temporary:
            with recipe.tls_bridge(api, Path(temporary), {'fixture-reader', 'fixture-revoked', 'fixture-expired', 'fixture-invalid'}) as (url, cert):
                with self.assertRaises(URLError): urlopen(Request(url + '/api/v1/accounts', headers={'Authorization': 'Bearer fixture-reader'}), timeout=5)
                trust = ssl.create_default_context(cafile=cert)
                for path in ('/api/v1/accounts', '/api/v1/emails/43/attachments/7'):
                    with urlopen(Request(url + path, headers={'Authorization': 'Bearer fixture-reader'}), context=trust, timeout=5) as response: self.assertEqual(response.read(), b'[]')
                for method, path, token in (('POST', '/api/v1/accounts', 'fixture-reader'), ('GET', '/api/v1/emails/1/raw', 'fixture-reader'), ('GET', '/api/v1/accounts', 'fixture-control-reader')):
                    with self.assertRaises(HTTPError): urlopen(Request(url + path, method=method, headers={'Authorization': 'Bearer ' + token}), context=trust, timeout=5)
                self.assertEqual(len(api.calls), 2)
                self.assertTrue(all(call[2] == 'fixture-reader' for call in api.calls))

    def exercise_phase(self, receipt, *, failure=None, extra_context=False):
        sandbox = Sandbox(); captured = {}
        @contextlib.contextmanager
        def bridge(api, directory, tokens, **kwargs):
            captured['directory'] = directory
            yield 'https://127.0.0.1:9443', directory / 'ca.pem'
        def execute(args, **options):
            captured['environment'] = options['env']
            value = json.loads(Path(options['env']['MAILBURROW_MA_CONTEXT']).read_text()); captured['context'] = value
            if failure: raise failure
            if receipt is not None: Path(value['receipt']).write_text(json.dumps(receipt))
        value = context()
        if extra_context: value['other_token'] = 'fixture-control-reader'
        try:
            with patch.object(recipe, 'AdapterSandbox', return_value=sandbox), patch.object(recipe, 'seed', return_value=value), patch.object(recipe, 'tls_bridge', bridge), patch.object(recipe.runtime, 'execute', side_effect=execute), patch.object(recipe.mail_archiver_faults.Faults, 'verify'):
                result = recipe.phase(None, 'fixture-flutter', recipe.preflight.config())
            return result, captured
        finally:
            self.assertTrue(sandbox.cleaned)
            if 'directory' in captured: self.assertFalse(captured['directory'].exists())

    def test_success_context_is_closed_and_excludes_host_and_other_reader_secrets(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'fixture-host-token', 'SIGNING_KEY': 'fixture-signing'}): result, captured = self.exercise_phase(recipe.receipt('2611.2'))
        self.assertEqual(result, phase_receipt())
        self.assertEqual(set(captured['context']), recipe.CONTEXT)
        self.assertNotIn('GITHUB_TOKEN', captured['environment']); self.assertNotIn('SIGNING_KEY', captured['environment'])
        self.assertNotIn('fixture-control-reader', json.dumps(captured['context']))

    def test_missing_skipped_changed_receipts_or_interruption_cannot_pass_and_cleanup_runs(self):
        for value in (None, {**recipe.receipt('2611.2'), 'expired_reader_refused': False}, {**recipe.receipt('2611.2'), 'schema_version': True}, {**recipe.receipt('2611.2'), 'checks': recipe.CHECKS[:-1]}, recipe.receipt('2611.3')):
            with self.assertRaises((OSError, recipe.runtime.RecipeError)): self.exercise_phase(value)
        for error in (recipe.runtime.RecipeError('command_failed'), KeyboardInterrupt()):
            with self.assertRaises(type(error)): self.exercise_phase(None, failure=error)
        with self.assertRaises(recipe.runtime.RecipeError): self.exercise_phase(recipe.receipt('2611.2'), extra_context=True)

    def test_bootstrap_or_fixture_failure_always_cleanup_before_adapter_starts(self):
        for failure in (recipe.runtime.RecipeError('fixture_source_refused'), KeyboardInterrupt()):
            sandbox = Sandbox()
            with patch.object(recipe, 'AdapterSandbox', return_value=sandbox), patch.object(recipe, 'seed', side_effect=failure), self.assertRaises(type(failure)): recipe.phase(None, 'fixture-flutter', recipe.preflight.config())
            self.assertTrue(sandbox.cleaned)

    def test_two_controls_are_not_a_candidate_pass_and_missing_phase_receipts_refuse(self):
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', return_value=phase_receipt()): value = recipe.run('fixture-flutter', recipe.preflight.config())
        self.assertEqual(set(value['phases']), {'baseline', 'identical_image_control'})
        self.assertEqual(value['compatibility'], 'untested'); self.assertIs(value['candidate_version_tested'], False)
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', return_value={}) as phase, self.assertRaises(recipe.runtime.RunFailure): recipe.run('fixture-flutter', recipe.preflight.config())
        self.assertEqual(phase.call_count, 1)

    def test_baseline_failure_stops_control_and_input_drift_is_infrastructure(self):
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', side_effect=recipe.runtime.RecipeError('command_failed')) as phase, self.assertRaises(recipe.runtime.RunFailure) as error: recipe.run('fixture-flutter', recipe.preflight.config())
        self.assertEqual(phase.call_count, 1); self.assertFalse(error.exception.baseline_passed)
        with patch.object(recipe.runtime, 'Docker'), patch.object(recipe, 'prepare_images'), patch.object(recipe, 'phase', return_value=phase_receipt()) as phase, patch.object(recipe, 'execution_inputs', side_effect=[{'fixture': 1}, {'fixture': 1}, {'fixture': 2}]), self.assertRaises(recipe.runtime.RunFailure) as error: recipe.run('fixture-flutter', recipe.preflight.config())
        self.assertEqual(phase.call_count, 1); self.assertEqual(error.exception.stage, 'inputs'); self.assertEqual(error.exception.status, 'infrastructure_failed')

    def test_preview_and_failure_output_are_offline_and_do_not_echo_prose(self):
        output = io.StringIO()
        with patch.object(recipe.runtime, 'Docker', side_effect=AssertionError('must not execute')), contextlib.redirect_stdout(output): self.assertEqual(recipe.main([]), 0)
        self.assertEqual(json.loads(output.getvalue())['status'], 'not_executed')
        output = io.StringIO()
        with patch.object(recipe.shutil, 'which', return_value='fixture-flutter'), patch.object(recipe, 'run', side_effect=ValueError('fixture-sensitive')), contextlib.redirect_stdout(output): self.assertEqual(recipe.main(['--run']), 1)
        self.assertNotIn('fixture-sensitive', output.getvalue())

    def test_fixture_and_harness_drift_changes_shared_input_fingerprint(self):
        settings = recipe.preflight.config(); before = recipe.execution_inputs(settings); read = Path.read_bytes
        for changed in ('mail_archiver_recipe.py', 'mail_archiver_fixtures.py', 'mail_archiver_live_test.dart', 'mail_archiver_faults.py', 'mail_archiver_fault_checks.dart'):
            with patch.object(Path, 'read_bytes', lambda path: read(path) + b'\n// fixture-change\n' if path.name == changed else read(path)):
                self.assertNotEqual(recipe.execution_inputs(settings), before)


class ExpiryTests(unittest.TestCase):
    @patch.object(recipe.time, 'sleep')
    def test_distinct_live_then_expired_key_and_surviving_control(self, sleep):
        sandbox, api = Mock(), Mock()
        sandbox.sql.side_effect = [b'4', b'live', b'live', b'expired', b'expired']
        api.raw.side_effect = [(200, b'[{"id":1}]'), (401, b''), (200, b'')]
        token = recipe.expiry_probe(sandbox, api, {'reader': 'fixture-reader'})
        self.assertEqual([call.args[2] for call in api.raw.call_args_list], [token, token, 'fixture-reader'])
        self.assertEqual(sleep.call_count, 2)
        for call in sandbox.sql.call_args_list:
            self.assertNotIn(token, call.args[0])
            self.assertIn('"RevokedAt" IS NULL', call.args[0])
            self.assertNotIn('UPDATE ', call.args[0])

    @patch.object(recipe.time, 'sleep')
    def test_refuses_missing_revoked_premature_or_still_usable_keys(self, sleep):
        for states, statuses in [
                ([b'', b'expired'], (200, 401, 200)), ([b'expired'], (200, 401, 200)),
                ([b'live', b''], (200, 401, 200)), ([b'live', b'expired', b''], (200, 401, 200)),
                ([b'live', b'expired', b'expired'], (401, 401, 200)),
                ([b'live', b'expired', b'expired'], (200, 200, 200)),
                ([b'live', b'expired', b'expired'], (200, 401, 401))]:
            sandbox, api = Mock(), Mock()
            sandbox.sql.side_effect = [b'4', *states]
            api.raw.side_effect = [(status, b'[{"id":1}]') for status in statuses]
            with self.subTest(states=states, statuses=statuses), self.assertRaises(recipe.runtime.RecipeError):
                recipe.expiry_probe(sandbox, api, {'reader': 'fixture-reader'})
