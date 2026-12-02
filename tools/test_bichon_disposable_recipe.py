"""Offline lifecycle/security regressions; these do not run an upstream image."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from compatibility import bichon_recipe as recipe


class FakeDocker:
    def __init__(self):
        self.calls = []; self.exists = False; self.labels = {}; self.fail_create = False; self.network = 'none'

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if args[:2] == ('container', 'create'):
            self.exists = True
            label = args[args.index('--label') + 1].split('=', 1)
            self.labels[label[0]] = label[1]
            if self.fail_create: raise recipe.RecipeError('command_failed')
        if args[:2] == ('container', 'ls'): return b'f' * 64 if self.exists else b''
        if args[:2] == ('container', 'rm'): self.exists = False
        return b''

    def inspect(self, kind, name):
        if kind == 'image': return {'Id': 'sha256:' + 'a' * 64, 'Os': 'linux', 'Architecture': 'amd64', 'Config': {'Labels': {'version': '2.4.2'}}}
        return {'Id': 'f' * 64, 'Config': {'Labels': self.labels}, 'HostConfig': {'NetworkMode': self.network, 'PortBindings': None}, 'State': {'Running': self.exists}}


class RecipeTests(unittest.TestCase):
    def test_default_cli_is_preview_without_execution(self):
        output = io.StringIO()
        with patch.object(recipe, 'Docker', side_effect=AssertionError('must not execute')), contextlib.redirect_stdout(output):
            self.assertEqual(recipe.main([]), 0)
        value = json.loads(output.getvalue())
        self.assertEqual(value['status'], 'not_executed')
        self.assertEqual(value['compatibility'], 'untested')

    def test_recipe_refuses_changed_image_platform_source_or_limits(self):
        original = recipe.config()
        for field, value in [('image', 'other/image:latest'), ('platform', 'linux/arm64'), ('source_commit', '0' * 40), ('readiness_seconds', 3600), ('schema_version', True)]:
            altered = copy.deepcopy(original); altered[field] = value
            with patch.object(recipe.metadata, 'load_json', return_value=altered), self.assertRaises(recipe.RecipeError): recipe.config()

    def test_container_has_no_network_mount_socket_host_port_or_privileges(self):
        docker = FakeDocker(); sandbox = recipe.Sandbox(docker); sandbox.start()
        args = docker.calls[0][0]
        for required in ('--read-only', '--no-healthcheck', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--pids-limit', '--cpus', '--memory', '--log-driver'):
            self.assertIn(required, args)
        self.assertEqual(args[args.index('--network') + 1], 'none')
        self.assertEqual(args[args.index('--user') + 1], '1000:1000')
        self.assertEqual(args[args.index('--log-driver') + 1], 'none')
        for forbidden in ('--publish', '--privileged', '--mount', '--volume', '-v', '--env-file'): self.assertNotIn(forbidden, args)
        self.assertTrue(all(value.startswith(('BICHON_ROOT_DIR=', 'BICHON_ENCRYPT_PASSWORD=', 'BICHON_LOG_LEVEL=')) for i, value in enumerate(args) if i and args[i - 1] == '--env'))
        self.assertEqual(args[-1], recipe.IMAGE)
        sandbox.cleanup(); self.assertFalse(docker.exists)

    def test_partial_container_creation_is_cleaned_by_owned_id(self):
        docker = FakeDocker(); docker.fail_create = True
        sandbox = recipe.Sandbox(docker)
        with self.assertRaises(recipe.RecipeError): sandbox.start()
        sandbox.cleanup()
        self.assertFalse(docker.exists)
        removal = next(args for args, _ in docker.calls if args[:2] == ('container', 'rm'))
        self.assertEqual(removal[-1], 'f' * 64)

    def test_cleanup_refuses_changed_ownership_and_never_prunes(self):
        docker = FakeDocker(); sandbox = recipe.Sandbox(docker); sandbox.start()
        docker.labels[recipe.LABEL] = 'someone-else'
        with self.assertRaisesRegex(recipe.RecipeError, ''): sandbox.cleanup()
        self.assertTrue(docker.exists)
        self.assertFalse(any('rm' in args or 'prune' in args for args, _ in docker.calls))

    def test_cleanup_is_idempotent_and_missing_creation_is_safe(self):
        docker = FakeDocker(); sandbox = recipe.Sandbox(docker)
        sandbox.cleanup(); self.assertEqual(docker.calls, [])
        sandbox.container_started = True; sandbox.cleanup()
        sandbox.start(); sandbox.cleanup(); sandbox.cleanup()
        self.assertFalse(docker.exists)

    def test_accidentally_connected_container_is_refused(self):
        docker = FakeDocker(); docker.network = 'bridge'; sandbox = recipe.Sandbox(docker)
        with self.assertRaises(recipe.RecipeError): sandbox.start()
        sandbox.cleanup(); self.assertFalse(docker.exists)

    def test_bootstrap_failure_and_interrupt_always_clean_up(self):
        for failure in (recipe.RecipeError('fixture_import_failed'), KeyboardInterrupt()):
            docker = FakeDocker()
            with patch.object(recipe, 'bootstrap', side_effect=failure), self.assertRaises(type(failure)):
                recipe.phase(docker, 'flutter', recipe.config())
            self.assertFalse(docker.exists)

    def test_adapter_child_does_not_inherit_host_credentials(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'private-sentinel', 'SIGNING_KEY': 'another-sentinel', 'ARCHIVE_TOKEN': 'third-sentinel', 'ANALYZER_STATE_LOCATION_OVERRIDE': '/tmp/analyzer'}):
            value = recipe.adapter_environment()
        self.assertNotIn('GITHUB_TOKEN', value); self.assertNotIn('SIGNING_KEY', value); self.assertNotIn('ARCHIVE_TOKEN', value)
        self.assertEqual(value['ANALYZER_STATE_LOCATION_OVERRIDE'], '/tmp/analyzer')

    def test_docker_uses_local_socket_but_preserves_registry_configuration(self):
        with patch.dict(os.environ, {'DOCKER_HOST': 'tcp://remote.invalid', 'DOCKER_CONTEXT': 'remote', 'DOCKER_CONFIG': '/tmp/registry-config'}):
            docker = recipe.Docker()
        self.assertNotIn('DOCKER_HOST', docker.env); self.assertNotIn('DOCKER_CONTEXT', docker.env)
        self.assertEqual(docker.env['DOCKER_CONFIG'], '/tmp/registry-config')
        with patch.object(recipe, 'execute', return_value=b'') as execute:
            docker.call('info')
        self.assertEqual(execute.call_args.args[0][:2], ['docker', '--host=unix:///var/run/docker.sock'])

    def test_fixture_bytes_are_deterministic_and_two_accounts_are_separate(self):
        first = recipe.fixtures(); self.assertEqual(first, recipe.fixtures())
        self.assertEqual([sum(map(len, groups.values())) for _, groups in first], [40, 20])
        self.assertNotEqual(first[0][0], first[1][0])
        self.assertEqual(recipe.contracts.digest(first), 'sha256:c3905337325d9100d3b22c44c92063a50c85f5db0cc32ef3b21d11ce76777f08')

    def test_internal_curl_never_accepts_a_remote_url_or_header_injection(self):
        docker = FakeDocker(); sandbox = recipe.Sandbox(docker); api = recipe.Api(sandbox)
        for path in ('https://remote.invalid/api/', '/api/x\r\nAuthorization: hidden', '/admin'):
            with self.assertRaises(recipe.RecipeError): api.raw('GET', path)
        with self.assertRaises(recipe.RecipeError): api.raw('GET', '/api/v1/minimal-account-list', token='bad\nvalue')
        self.assertEqual(docker.calls, [])

    def test_bridge_refuses_path_normalization_bypasses_and_unexpected_queries(self):
        operations = recipe.contracts.profiles()[1]['backends'][2]['contract']['operations']
        for target in ('/api/v1/envelope/../current-user', '/api/v1/envelope/%2e%2e/current-user', '/api/v1/envelope/1/%2fusers', '/api/v1/list-mailboxes/1?remote=true', '/api/v1/message-content/1/fixture?block_remote_content=false', '/api/v1/message-content/1/fixture?block_remote_content=true&block_remote_content=false', '/api/v1/minimal-account-list#fragment', 'https://other.invalid/api/v1/minimal-account-list'):
            self.assertFalse(recipe.allowed_read('GET', target, operations), target)
        self.assertTrue(recipe.allowed_read('GET', '/api/v1/envelope/1/fixture', operations))
        self.assertTrue(recipe.allowed_read('GET', '/api/v1/message-content/1/fixture?block_remote_content=true', operations))
        self.assertTrue(recipe.allowed_read('GET', '/api/v1/download-attachment/1/fixture?content_hash=abc123', operations))
        self.assertTrue(recipe.allowed_read('POST', '/api/v1/search-messages', operations))

    def test_command_errors_and_cli_errors_do_not_echo_output_or_credentials(self):
        with self.assertRaises(recipe.RecipeError) as error: recipe.execute([sys.executable, '-c', "import sys; print('private-sentinel'); sys.exit(1)"])
        self.assertEqual(error.exception.code, 'command_failed')
        output = io.StringIO()
        with patch.object(recipe.shutil, 'which', return_value='flutter'), patch.object(recipe, 'run', side_effect=ValueError('private-sentinel')), contextlib.redirect_stdout(output):
            self.assertEqual(recipe.main(['--run']), 1)
        self.assertNotIn('private-sentinel', output.getvalue())

    def test_command_timeouts_fail_instead_of_hanging(self):
        with self.assertRaises(recipe.RecipeError) as error:
            recipe.execute([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=0.1)
        self.assertEqual(error.exception.code, 'command_unavailable_or_timed_out')

    def test_same_image_control_is_never_a_new_candidate_compatibility_result(self):
        docker = FakeDocker()
        with patch.object(recipe, 'Docker', return_value=docker), patch.object(recipe, 'phase', return_value={'checks': recipe.CHECKS, 'status': 'adapter_checks_passed'}) as phase:
            value = recipe.run('flutter', recipe.config())
        self.assertEqual(phase.call_count, 2)
        self.assertEqual(value['compatibility'], 'untested')
        self.assertFalse(value['candidate_version_tested'])
        self.assertEqual(set(value['phases']), {'baseline', 'identical_image_control'})

    def test_skipped_adapter_or_invalid_receipt_cannot_pass_and_are_cleaned(self):
        settings = recipe.config()
        @contextlib.contextmanager
        def proxy(api, directory): yield 'https://127.0.0.1:1', directory / 'ca.pem'
        for receipt in (None, {'schema_version': True, 'checks': recipe.CHECKS}, {'schema_version': 1, 'checks': recipe.CHECKS[:-1]}):
            docker = FakeDocker()
            with patch.object(recipe, 'bootstrap', return_value={'reader_token': 'fictional-only'}), patch.object(recipe, 'tls_proxy', proxy), patch.object(recipe, 'execute', return_value=b''):
                if receipt is None:
                    with self.assertRaises(OSError): recipe.phase(docker, 'flutter', settings)
                else:
                    with patch.object(recipe.metadata, 'load_json', return_value=receipt), self.assertRaises(recipe.RecipeError): recipe.phase(docker, 'flutter', settings)
            self.assertFalse(docker.exists)

    @unittest.skipUnless(recipe.shutil.which('openssl'), 'OpenSSL is required for the disposable TLS bridge')
    def test_tls_bridge_allows_only_adapter_operations_and_keeps_verification_on(self):
        class FakeApi:
            calls = []
            def raw(self, *args): self.calls.append(args); return 200, b'[]'
        api = FakeApi()
        with tempfile.TemporaryDirectory() as tmp:
            with recipe.tls_proxy(api, Path(tmp)) as (url, cert):
                context = ssl.create_default_context(cafile=cert)
                with urlopen(url + '/api/v1/minimal-account-list', context=context, timeout=5) as response: self.assertEqual(response.read(), b'[]')
                for method, path in [('POST', '/api/v1/users'), ('GET', '/api/v1/current-user'), ('POST', '/api/v1/account')]:
                    with self.assertRaises(HTTPError) as error: urlopen(Request(url + path, method=method), context=context, timeout=5)
                    self.assertEqual(error.exception.code, 403)
                self.assertEqual(len(api.calls), 1)
                self.assertEqual((Path(tmp) / 'tls-key.pem').stat().st_mode & 0o777, 0o600)


if __name__ == '__main__': unittest.main()
