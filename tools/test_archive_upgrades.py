"""Offline controls for the two local database upgrade rehearsals."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import Mock, patch

from compatibility import mail_archiver_upgrade as ma, open_archiver_upgrade as oa, upgrade_control as control

Error = control.runtime.RecipeError


class UpgradeTests(unittest.TestCase):
    def test_preview_does_not_start_docker(self):
        for module in (ma, oa):
            output = io.StringIO()
            with patch.object(module.recipe, 'Docker', side_effect=AssertionError), redirect_stdout(output):
                self.assertEqual(module.main([]), 0)
            self.assertEqual(json.loads(output.getvalue())['status'], 'not_executed')

    def test_cli_suppresses_unexpected_error_detail(self):
        output = io.StringIO()
        with patch.object(ma, 'run', side_effect=ValueError('fixture-private')), redirect_stdout(output):
            self.assertEqual(ma.main(['--run', '--flutter', 'python3']), 1)
        self.assertNotIn('fixture-private', output.getvalue())

    def test_stop_requires_owned_running_app_and_clean_shutdown(self):
        for change in ('id', 'label', 'image', 'running', 'oom', 'exit'):
            server = Mock(ids={'app': 'a'*64}, nonce='fixture')
            info = dict(Id='a'*64, Image='expected', Config={'Labels': {'owner': 'fixture'}}, State={'Running': True})
            state = dict(Status='exited', ExitCode=0, OOMKilled=False)
            if change == 'id': info['Id'] = 'b'*64
            if change == 'label': info['Config']['Labels'].clear()
            if change == 'image': info['Image'] = 'other'
            if change == 'running': info['State']['Running'] = False
            if change == 'oom': state['OOMKilled'] = True
            if change == 'exit': state['ExitCode'] = 137
            server.docker.inspect.side_effect = [info, {'State': state}]
            with self.subTest(change=change), self.assertRaises(Error):
                control.stop_app(server, 'owner', dict(image_config='expected'))
            if change not in ('oom', 'exit'):
                server.docker.call.assert_not_called()

    def test_oa_mount_is_owned_and_read_only_for_holder(self):
        archive = Mock()
        server = oa.Server(archive, oa.recipe.preflight.config())
        mount = dict(Type='volume', Name=archive.name, RW=True, Destination=oa.DATA)
        self.assertTrue(server.mounts_valid('app', [mount]))
        self.assertFalse(server.mounts_valid('transport', [mount]))
        self.assertTrue(server.mounts_valid('transport', [dict(mount, RW=False)]))
        self.assertFalse(server.mounts_valid('app', [dict(mount, Name='other')]))
        self.assertFalse(server.mounts_valid('app', [mount, mount]))
        self.assertFalse(server.mounts_valid('database', [mount]))
        self.assertFalse(oa.recipe.preflight.Sandbox.mounts_valid(server, 'app', [mount]))

    def test_missing_or_incomplete_inventory_fails_closed(self):
        for module in (ma, oa):
            server = Mock(ids={'app': 'a'*64})
            server.sql.return_value = server.docker.call.return_value = b''
            with self.assertRaises(Error):
                module.inventory(server)

    def test_database_upgrade_seeds_once_and_cleans_both_on_drift_or_failure(self):
        for failure in ('inventory', 'cleanup', 'stamp', 'none'):
            old, new = Mock(), Mock()
            old.ids = {'database': 'a'*64, 'transport': 'b'*64}
            old.launch = ('network', {}, (), ())
            new.ids = {}
            new.sql.return_value = b'1' if failure == 'stamp' else b'2'
            if failure == 'cleanup':
                new.cleanup.side_effect = Error('cleanup_failed')
            baseline = ma.recipe.preflight.config()
            selected = ma.recipe.version_settings(baseline, ma.TARGET)
            context = dict(reader_token='fixture', server_version=baseline['version'])
            with (patch.object(ma.recipe, 'Docker'), patch.object(ma.recipe, 'prepare_images'),
                  patch.object(ma, 'Baseline', return_value=old),
                  patch.object(ma.recipe, 'AdapterSandbox', return_value=new),
                  patch.object(ma.recipe, 'seed', return_value=context) as seed,
                  patch.object(ma.recipe, 'execution_inputs', return_value={}),
                  patch.object(ma, 'inventory', side_effect=[1, 1, 2 if failure == 'inventory' else 1, 1]),
                  patch.object(control, 'stop_app'),
                  patch.object(ma.recipe, 'check_adapter', side_effect=[ma.recipe.phase_receipt(baseline),
                               ma.recipe.phase_receipt(selected)]) as check):
                if failure == 'none':
                    self.assertEqual(ma.run('flutter')['cleanup'], 'completed')
                    self.assertEqual(check.call_args.args[1], dict(context, server_version=ma.TARGET))
                else:
                    with self.assertRaises(Error):
                        ma.run('flutter')
                self.assertEqual(new.ids, old.ids)
                seed.assert_called_once()
                old.cleanup.assert_called_once()
                new.cleanup.assert_called_once()

    def test_interrupted_supervisor_exit_requires_explicit_opt_in(self):
        server = Mock(ids={'app': 'a'*64}, nonce='fixture')
        info = dict(Id='a'*64, Image='expected', Config={'Labels': {'owner': 'fixture'}}, State={'Running': True})
        state = dict(Status='exited', ExitCode=1, OOMKilled=False)
        server.docker.inspect.side_effect = [info, {'State': state}]*2
        with self.assertRaises(Error):
            control.stop_app(server, 'owner', dict(image_config='expected'))
        self.assertEqual(control.stop_app(server, 'owner', dict(image_config='expected'), accepted_exits=(0, 1, 143)), 1)

    def test_oa_upgrade_retains_services_and_refuses_changed_ciphertext(self):
        for drift in (True, False):
            old, new = Mock(), Mock()
            old.ids = {key: key for key in ('database', 'transport', 'cache', 'search', 'app')}
            old.launch = ({}, (), ())
            new.ids = {}
            settings = oa.recipe.preflight.config()
            selected = oa.recipe.selected_settings(settings, oa.TARGET)
            with (patch.object(oa.recipe, 'Docker'), patch.object(oa.recipe.preflight, 'images'),
                  patch.object(oa.bichon_upgrade, 'Archive') as archive,
                  patch.object(oa, 'Server', side_effect=[old, new]),
                  patch.object(oa.recipe, 'seed', return_value={'reader_token': 'fixture'}) as seed,
                  patch.object(oa.recipe, 'execution_inputs', return_value={}),
                  patch.object(oa, 'inventory', side_effect=[1, 1, 2 if drift else 1, 1]),
                  patch.object(control, 'stop_app', return_value=1),
                  patch.object(oa.recipe, 'check_adapter', side_effect=[oa.recipe.phase_receipt(settings),
                               oa.recipe.phase_receipt(selected)]) as check):
                if drift:
                    with self.assertRaises(Error):
                        oa.run('flutter')
                    check.assert_called_once()
                else:
                    self.assertEqual(oa.run('flutter')['shutdown'], 'interrupted')
                    self.assertEqual(check.call_args.args[1]['reader_token'], 'fixture')
                self.assertEqual(set(new.ids), set(old.ids) - {'app'})
                seed.assert_called_once()
                new.verify_app.assert_called_once()
                old.cleanup.assert_called_once()
                new.cleanup.assert_called_once()
                archive.return_value.allocated.return_value.__exit__.assert_called_once()
