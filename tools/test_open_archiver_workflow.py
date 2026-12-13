"""Fictional hosted-boundary tests; no GitHub dispatch or upstream execution."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from compatibility import open_archiver_recipe as recipe, open_archiver_workflow as host, validate as metadata, workflow

runtime = recipe.runtime


class OwnedDocker:
    def __init__(self, scope):
        self.calls = []
        self.exists = True
        self.details = {'Id': 'f' * 64, 'Name': '/mailburrow-oa-' + 'a' * 32 + '-app',
                        'Image': host.IMAGE_CONFIGS[recipe.preflight.EXPECTED['images']['app']['image']],
                        'Config': {'Image': recipe.preflight.EXPECTED['images']['app']['image'], 'Labels': {recipe.preflight.LABEL: 'a' * 32, recipe.RUN_LABEL: scope}}}

    def call(self, *args):
        self.calls.append(args)
        if args[:2] == ('container', 'ls'): return (('f' * 64 + '\n') if self.exists else '').encode()
        if args[:2] == ('container', 'rm'): self.exists = False
        return b''

    def inspect(self, *args): return self.details


class HostedTests(unittest.TestCase):
    def test_five_resource_cleanup_checks_all_ownership_before_removing_namespace_users(self):
        scope = 'b' * 32
        class Docker:
            def __init__(self):
                self.removed = []; self.rows = {}
                for role, letter in (('database', 'd'), ('app', 'a'), ('transport', 'e'), ('search', 'b'), ('cache', 'c')):
                    image = next(iter(host.ROLE_IMAGES[role]))
                    self.rows[letter * 64] = {'Id': letter * 64, 'Name': '/mailburrow-oa-' + 'a' * 32 + '-' + role,
                        'Image': host.IMAGE_CONFIGS[image], 'Config': {'Image': image,
                        'Labels': {recipe.preflight.LABEL: 'a' * 32, recipe.RUN_LABEL: scope}}}
            def inspect(self, kind, identity): return self.rows[identity]
            def call(self, *args):
                if args[:2] == ('container', 'ls'): return ('\n'.join(self.rows) + ('\n' if self.rows else '')).encode()
                if args[:2] == ('container', 'rm'): self.removed.append(args[-1]); del self.rows[args[-1]]
                return b''
        docker = Docker(); host.cleanup_scope(docker, scope)
        self.assertEqual(docker.removed, ['a' * 64, 'b' * 64, 'c' * 64, 'e' * 64, 'd' * 64])
        for field in ('Image', 'role'):
            docker = Docker()
            if field == 'Image': docker.rows['c' * 64]['Image'] = 'sha256:' + '0' * 64
            else: docker.rows['c' * 64]['Config']['Image'] = recipe.preflight.EXPECTED['images']['app']['image']
            with self.assertRaises(runtime.RecipeError): host.cleanup_scope(docker, scope)
            self.assertFalse(docker.removed)

    def test_independent_cleanup_remains_available_after_config_drift(self):
        docker = OwnedDocker('b' * 32)
        with patch.object(recipe.preflight, 'config', side_effect=ValueError('fixture-drift')):
            host.cleanup_scope(docker, 'b' * 32)
        self.assertFalse(docker.exists)

    def test_input_drift_or_invalid_child_json_cleans_without_publishing_summary(self):
        raw = json.dumps(host.expected_result(recipe.preflight.config(), '0.7.0')).encode()
        for malformed in (True, False):
            if malformed:
                with self.assertRaises(metadata.ValidationError): self.exercise(b'fixture-sensitive-value')
            else:
                original = recipe.execution_inputs(recipe.preflight.config(), '0.7.0')
                with patch.object(recipe, 'execution_inputs', side_effect=[original, 'fixture-drift']), self.assertRaises(runtime.RecipeError): self.exercise(raw)
            self.assertFalse((self.root / host.RECORD).exists())
            self.assertEqual((self.root / 'summary').read_text(), '')

    def setUp(self):
        settle = patch.object(host, 'SETTLE_SECONDS', 0); settle.start(); self.addCleanup(settle.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.event = {'repository': {'id': 1451770492, 'private': False, 'full_name': 'Kuncarlos91/MailBurrow', 'owner': {'id': 42720570}},
                      'sender': {'id': 42720570}, 'inputs': {'mode': '0.7.0'}}
        self.env = {**workflow.CONTEXT, 'GITHUB_SHA': 'a' * 40, 'GITHUB_RUN_ID': '123',
                    'GITHUB_EVENT_PATH': str(self.root / 'event.json'), 'RUNNER_TEMP': str(self.root),
                    'GITHUB_STEP_SUMMARY': str(self.root / 'summary')}
        (self.root / 'summary').touch()
        self.write_event()

    def write_event(self): (self.root / 'event.json').write_text(json.dumps(self.event))

    def prepare(self):
        with patch.object(host, 'context', return_value=self.event['inputs']['mode']), contextlib.redirect_stdout(io.StringIO()):
            host.prepare(self.env)
        return host.read_record(self.env, self.event['inputs']['mode'])

    def running(self):
        value, directory = self.prepare()
        value['state'] = 'running'
        (self.root / host.RECORD).write_text(json.dumps(value))
        return value, directory

    def test_both_fixed_modes_and_exact_source_pass(self):
        for mode in host.MODES:
            self.event['inputs']['mode'] = mode; self.write_event()
            with patch.object(runtime, 'execute', side_effect=[b'a' * 40 + b'\n', b'']):
                self.assertEqual(host.context(self.env), mode)

    def test_all_owner_repository_branch_attempt_guards_are_repeated(self):
        for key in workflow.CONTEXT:
            with self.subTest(key=key), self.assertRaises(metadata.ValidationError):
                host.context({**self.env, key: 'fixture-other'}, check_source=False)
        for field in ('private', 'id', 'owner', 'sender'):
            event = copy.deepcopy(self.event)
            if field == 'private': event['repository']['private'] = True
            elif field == 'id': event['repository']['id'] = 1
            elif field == 'owner': event['repository']['owner']['id'] = 1
            else: event['sender']['id'] = 1
            with patch.object(metadata, 'load_json', return_value=event), self.assertRaises(metadata.ValidationError):
                host.context(self.env, check_source=False)

    def test_unknown_extra_missing_and_shell_modes_refuse(self):
        for inputs in ({}, {'mode': 'latest'}, {'mode': '0.7.0; fixture-command'}, {'mode': '0.7.0', 'url': 'https://fixture.example'}, {'mode': []}):
            self.event['inputs'] = inputs; self.write_event()
            with self.assertRaises(runtime.RecipeError): host.context(self.env, check_source=False)

    def test_wrong_checkout_dirty_inputs_invalid_sha_and_run_refuse(self):
        for outputs in ([b'b' * 40, b''], [b'a' * 40, b' M tools/fixture.py']):
            with patch.object(runtime, 'execute', side_effect=outputs), self.assertRaises(runtime.RecipeError): host.context(self.env)
        for key, value in [('GITHUB_SHA', 'fixture-sha'), ('GITHUB_RUN_ID', '../123')]:
            with self.assertRaises((metadata.ValidationError, runtime.RecipeError)): host.context({**self.env, key: value})

    def test_prepare_creates_bound_private_record_and_refuses_reuse(self):
        value, directory = self.prepare()
        self.assertEqual(value['state'], 'prepared')
        self.assertEqual(value['source_sha'], self.env['GITHUB_SHA'])
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.root / host.RECORD).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError): self.prepare()
        with patch.object(host, 'scoped_docker', side_effect=AssertionError('must not contact Docker')):
            host.cleanup(self.env); host.cleanup(self.env)
        self.assertFalse(directory.exists())

    def test_record_symlink_foreign_run_bad_scope_and_bad_permissions_refuse(self):
        value, directory = self.prepare()
        path = self.root / host.RECORD
        original = path.read_text()
        for key, changed in [('run_id', '456'), ('source_sha', 'b' * 40), ('mode', 'baseline-control'), ('scope', '../fixture'), ('schema_version', True), ('state', 'other')]:
            altered = {**value, key: changed}; path.write_text(json.dumps(altered))
            with self.assertRaises(runtime.RecipeError): host.cleanup(self.env)
            self.assertTrue(directory.exists())
        path.write_text(original); path.chmod(0o644)
        with self.assertRaises(runtime.RecipeError): host.cleanup(self.env)
        path.chmod(0o600); path.unlink(); path.symlink_to(self.root / 'event.json')
        with self.assertRaises(runtime.RecipeError): host.cleanup(self.env)

    def test_owned_directory_symlink_never_deleted(self):
        value, directory = self.prepare()
        directory.rmdir(); directory.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(runtime.RecipeError): host.cleanup(self.env)
        self.assertTrue((self.root / 'event.json').exists())

    def test_scoped_cleanup_verifies_id_name_nonce_image_and_label(self):
        value, directory = self.running()
        docker = OwnedDocker(value['scope'])
        with patch.object(host, 'scoped_docker', return_value=docker): host.cleanup(self.env)
        self.assertFalse(docker.exists); self.assertFalse(directory.exists())
        self.assertEqual(docker.calls[0][-1], 'label=' + recipe.RUN_LABEL + '=' + value['scope'])
        self.assertEqual(docker.calls[1], ('container', 'rm', '--force', '--volumes', 'f' * 64))
        self.assertFalse(any('prune' in call for call in docker.calls))

    def test_cleanup_refuses_foreign_resources_and_keeps_record_for_retry(self):
        value, directory = self.running()
        original = OwnedDocker(value['scope']).details
        for field in ('label', 'nonce', 'name', 'id', 'image', 'config'):
            docker = OwnedDocker(value['scope']); docker.details = copy.deepcopy(original)
            if field == 'label': docker.details['Config']['Labels'][recipe.RUN_LABEL] = 'b' * 32
            elif field == 'nonce': docker.details['Config']['Labels'][recipe.preflight.LABEL] = 'other'
            elif field == 'name': docker.details['Name'] = '/foreign'
            elif field == 'id': docker.details['Id'] = 'e' * 64
            elif field == 'config': docker.details['Image'] = 'sha256:' + '0' * 64
            else: docker.details['Config']['Image'] = 'fixture/image:latest'
            with patch.object(host, 'scoped_docker', return_value=docker), self.assertRaises(runtime.RecipeError): host.cleanup(self.env)
            self.assertFalse(any('rm' in call for call in docker.calls)); self.assertTrue(directory.exists())
            self.assertTrue((self.root / host.RECORD).exists())

    def test_cleanup_refuses_incomplete_duplicate_or_oversized_inventory(self):
        value, directory = self.running()
        for raw in (b'fixture', ('f' * 64 + '\n').encode() * 2, ''.join(str(i) * 64 + '\n' for i in range(11)).encode()):
            docker = OwnedDocker(value['scope'])
            with patch.object(docker, 'call', return_value=raw), patch.object(host, 'scoped_docker', return_value=docker), self.assertRaises(runtime.RecipeError):
                host.cleanup(self.env)
            self.assertTrue(directory.exists())

    def test_cleanup_removes_owned_tree_without_following_child_symlinks(self):
        _, directory = self.prepare()
        (directory / 'foreign-link').symlink_to(self.root / 'event.json')
        host.cleanup(self.env)
        self.assertTrue((self.root / 'event.json').is_file())

    def exercise(self, result, *, status=0, execution_error=None, cleanup_error=None):
        self.prepare()
        def execute(args, **kwargs):
            self.child_args, self.child_options = args, kwargs
            if execution_error: raise execution_error
            return status, result
        def docker(environment, directory):
            value = host.read_record(environment, self.event['inputs']['mode'])[0]
            owned = OwnedDocker(value['scope']); owned.exists = False
            if cleanup_error: owned.call = lambda *args: (_ for _ in ()).throw(cleanup_error)
            return owned
        with patch.object(host, 'context', return_value=self.event['inputs']['mode']), patch.object(runtime, 'execute_result', side_effect=execute), patch.object(host, 'scoped_docker', side_effect=docker), contextlib.redirect_stdout(io.StringIO()) as output:
            rc = host.run(self.env)
        return rc, output.getvalue()

    def test_expected_receipt_matches_the_real_recipe_aggregate_in_both_modes(self):
        for mode in host.MODES:
            candidate=None if mode=='baseline-control' else mode
            with patch.object(recipe.preflight,'images'),patch.object(recipe,'phase',side_effect=lambda docker,flutter,settings:recipe.phase_receipt(settings)):
                result=recipe.run('fixture-flutter',recipe.preflight.config(),candidate)
            self.assertEqual(result,host.expected_result(recipe.preflight.config(),mode))

    def test_success_requires_exact_known_receipts_pins_and_inputs_in_both_modes(self):
        for mode in host.MODES:
            self.event['inputs']['mode'] = mode
            raw = json.dumps(host.expected_result(recipe.preflight.config(), mode)).encode()
            rc, output = self.exercise(raw)
            self.assertEqual(rc, 0)
            self.assertIn('Open Archiver mode: ' + mode, output)
            self.assertEqual('--candidate' in self.child_args, mode == '0.7.0')
            summary = (self.root / 'summary').read_text()
            self.assertIn('| 11 | 14 |', summary); self.assertIn('**untested**', summary)
            self.assertFalse((self.root / host.RECORD).exists())

    def test_missing_skipped_extra_or_changed_receipts_fail_without_raw_output(self):
        correct = host.expected_result(recipe.preflight.config(), '0.7.0')
        for change in ('extra', 'check', 'version', 'digest', 'cleanup', 'phase', 'boolean', 'schema', 'count', 'candidate', 'fault', 'fault_missing', 'expiry'):
            value = copy.deepcopy(correct)
            if change == 'extra': value['fixture-secret'] = 'fixture-sensitive-value'
            elif change == 'check': value['phases']['candidate']['checks'].pop()
            elif change == 'version': value['phases']['candidate']['server_version'] = '0.6.2'
            elif change == 'digest': value['inputs_digest'] = 'sha256:' + '0' * 64
            elif change == 'cleanup': value['cleanup'] = 'failed'
            elif change == 'phase': del value['phases']['candidate']
            elif change == 'schema': value['schema_version'] = 2
            elif change == 'expiry': del value['phases']['candidate']['expired_reader_refused']
            elif change == 'count': value['phases']['candidate']['fixture_sources'] = True
            elif change == 'fault': value['phases']['candidate']['fault_checks'].pop()
            elif change == 'fault_missing': del value['phases']['candidate']['fault_checks']
            elif change == 'candidate': value['candidate_version'] = None
            else: value['candidate_version_tested'] = 1
            rc, output = self.exercise(json.dumps(value).encode())
            self.assertEqual(rc, 1); self.assertIn('Open Archiver mode: 0.7.0', output)
            self.assertNotIn('fixture-sensitive', output + (self.root / 'summary').read_text())
    def test_nonzero_child_output_is_discarded_even_if_shaped_like_success(self):
        for raw in (b'fixture-sensitive-value', json.dumps(host.expected_result(recipe.preflight.config(), '0.7.0')).encode()):
            rc, output = self.exercise(raw, status=1)
            self.assertEqual(rc, 1); self.assertIn('Open Archiver mode: 0.7.0', output)
            self.assertNotIn('fixture-sensitive', output + (self.root / 'summary').read_text())

    def test_timeout_and_interrupt_still_cleanup_and_cannot_publish_pass(self):
        for error in (runtime.RecipeError('command_unavailable_or_timed_out'), KeyboardInterrupt()):
            with self.assertRaises(type(error)): self.exercise(b'', execution_error=error)
            self.assertFalse((self.root / host.RECORD).exists())
            self.assertEqual((self.root / 'summary').read_text(), '')

    def test_cleanup_failure_prevents_success_and_retains_record(self):
        raw = json.dumps(host.expected_result(recipe.preflight.config(), '0.7.0')).encode()
        with self.assertRaises(runtime.RecipeError): self.exercise(raw, cleanup_error=runtime.RecipeError('cleanup_failed'))
        self.assertTrue((self.root / host.RECORD).exists())
        self.assertEqual((self.root / 'summary').read_text(), '')

    def test_child_has_no_github_signing_archive_or_host_docker_credentials(self):
        raw = json.dumps(host.expected_result(recipe.preflight.config(), '0.7.0')).encode()
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'fixture-github', 'SIGNING_KEY': 'fixture-signing', 'ARCHIVE_TOKEN': 'fixture-archive', 'DOCKER_HOST': 'fixture-host', 'DOCKER_CONFIG': '/fixture/foreign', 'RUNNER_TRACKING_ID': 'fixture-tracking'}):
            self.exercise(raw)
        env = self.child_options['env']
        self.assertTrue({'GITHUB_TOKEN', 'SIGNING_KEY', 'ARCHIVE_TOKEN', 'DOCKER_HOST'}.isdisjoint(env))
        self.assertEqual(env['RUNNER_TRACKING_ID'], 'fixture-tracking')
        self.assertTrue(Path(env['DOCKER_CONFIG']).is_relative_to(Path(env['TMPDIR'])))
        self.assertRegex(env['MAILBURROW_OA_RUN_SCOPE'], '^[0-9a-f]{32}$')
        self.assertEqual(self.child_options['timeout'], 900)

    def test_summary_refuses_symlink_and_external_path(self):
        link = self.root / 'linked-summary'; link.symlink_to(self.root / 'event.json')
        for path in (str(link), '/tmp/fixture-external-summary'):
            with self.assertRaises(runtime.RecipeError): host.write_summary({**self.env, 'GITHUB_STEP_SUMMARY': path}, '0.7.0', True)

    def test_default_command_cannot_execute_and_errors_do_not_echo_values(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(host, 'prepare', side_effect=ValueError('fixture-sensitive-value')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(host.main(['--prepare']), 1)
        self.assertNotIn('fixture-sensitive', output.getvalue())
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()): host.main([])

    def test_recipe_labels_every_create_without_forwarding_scope_as_environment(self):
        with patch.dict(os.environ, {'MAILBURROW_OA_RUN_SCOPE':'a'*32}), patch.object(runtime.Docker,'call',return_value=b'fixture-created') as call:
            docker=recipe.Docker()
            for role in host.ROLE_IMAGES:docker.call('container','create','--name','fixture-'+role)
        self.assertEqual(call.call_count,5)
        for invocation in call.call_args_list:
            self.assertIn(recipe.RUN_LABEL+'='+'a'*32,invocation.args)
            self.assertNotIn('--env',invocation.args)
        for scope in ('../fixture','','z'*32):
            with patch.dict(os.environ,{'MAILBURROW_OA_RUN_SCOPE':scope}),self.assertRaises(runtime.RecipeError):recipe.Docker()

    def test_bounded_drain_catches_a_late_created_owned_container(self):
        clock=[0.0];docker=OwnedDocker('b'*32);docker.exists=False;original=docker.call
        def tick(seconds):
            clock[0]+=seconds
            if clock[0]==0.5:docker.exists=True
        with patch.object(host,'SETTLE_SECONDS',1),patch.object(host.time,'monotonic',side_effect=lambda:clock[0]),patch.object(host.time,'sleep',side_effect=tick):
            host.cleanup_scope(docker,'b'*32)
        self.assertFalse(docker.exists)
        self.assertTrue(any(call[:2]==('container','rm') for call in docker.calls))

    def test_execution_helper_retains_nonzero_status_without_printing_raw_output(self):
        status, raw = runtime.execute_result([sys.executable, '-c', 'import sys; print("fixture-output"); sys.exit(3)'])
        self.assertEqual(status, 3); self.assertEqual(raw, b'fixture-output\n')
        with self.assertRaises(runtime.RecipeError): runtime.execute([sys.executable, '-c', 'raise SystemExit(3)'])

    def test_policy_rejects_storage_secrets_writes_automatic_triggers_and_mutable_actions(self):
        from compatibility import entrypoints as e
        policy = e.test_policy()
        self.assertEqual(policy['permissions'], {'contents': 'read'})
        self.assertEqual(set(policy['on']), {'workflow_dispatch'})
        self.assertEqual(policy['jobs']['comparison']['if'], '${{ ' + workflow.GUARD + ' }}')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); target = root / '.github/workflows'; target.mkdir(parents=True)
            for path in (metadata.ROOT / '.github/workflows').glob('backend-compatibility-*'): shutil.copyfile(path, target / path.name)
            workflow.check_policy(root)
            for change in ('cache', 'artifact', 'secret', 'write', 'runner', 'schedule', 'input', 'command', 'action', 'cleanup'):
                value = copy.deepcopy(policy); job = value['jobs']['comparison']
                if change == 'cache': job['steps'][2]['with']['cache'] = True
                elif change == 'artifact': job['steps'].append({'uses': 'actions/upload-artifact@fixture'})
                elif change == 'secret': job['environment'] = 'ios-testflight'
                elif change == 'write': job['permissions']['contents'] = 'write'
                elif change == 'runner': job['runs-on'] = 'self-hosted'
                elif change == 'schedule': value['on']['schedule'] = [{'cron': '0 * * * *'}]
                elif change == 'input': value['on']['workflow_dispatch']['inputs']['url'] = {'type': 'string'}
                elif change == 'command': job['steps'][4]['run'] += ' ${{ inputs.mode }}'
                elif change == 'action': job['steps'][2]['uses'] = 'subosito/flutter-action@main'
                else: job['steps'][-1].pop('if')
                (target / e.TEST).write_text(json.dumps(value))
                with self.assertRaises(metadata.ValidationError): workflow.check_policy(root)


if __name__ == '__main__': unittest.main()
