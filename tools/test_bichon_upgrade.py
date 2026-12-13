"""Disposable upgrade lifecycle and evidence checks with no real resources."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from compatibility import bichon_upgrade as upgrade

recipe = upgrade.recipe
CANDIDATE = recipe.CANDIDATES[upgrade.TARGET]['image']
CONTEXT = dict(reader_token='fixture-reader', revoked_reader_token='fixture-revoked',
               own_account='123', other_account='456', other_message='456:fixture')


class UpgradeTests(unittest.TestCase):
    def test_preview_has_no_docker_access(self):
        out = StringIO()
        with patch.object(recipe, 'Docker', side_effect=AssertionError), redirect_stdout(out):
            self.assertEqual(upgrade.main([]), 0)
        self.assertEqual(json.loads(out.getvalue())['status'], 'not_executed')

    def test_collision_foreign_labels_and_non_tmpfs_never_deleted(self):
        for collision, options, labels in [(True, upgrade.OPTIONS, True),
                                           (False, {}, True), (False, upgrade.OPTIONS, False)]:
            docker = Mock()
            volume = upgrade.Archive(docker)
            docker.inspect.return_value = dict(Name=volume.name, Driver='local', Options=options,
                                               Labels={recipe.LABEL: volume.nonce if labels else 'fixture-other'})
            with patch.object(volume, 'present', side_effect=[collision, True]), self.assertRaises(recipe.RecipeError):
                with volume.opened():
                    self.fail('unsafe volume')
            self.assertFalse(any(call.args[:2] == ('volume', 'rm') for call in docker.call.call_args_list))

    def test_ambiguous_creation_cleans_only_verified_ram_volume(self):
        docker = Mock()
        volume = upgrade.Archive(docker)
        docker.inspect.return_value = dict(Name=volume.name, Driver='local', Options=upgrade.OPTIONS,
                                           Labels={recipe.LABEL: volume.nonce})
        docker.call.side_effect = [recipe.RecipeError('command_failed'), b'']
        with patch.object(volume, 'present', side_effect=[False, True, False]), self.assertRaises(recipe.RecipeError):
            with volume.opened():
                self.fail('creation failed')
        docker.call.assert_called_with('volume', 'rm', volume.name)

    def test_both_servers_share_only_owned_data_and_holder_is_read_only(self):
        volume = upgrade.Archive(Mock())
        with patch.object(volume, 'verify'):
            first, second = [upgrade.Server(volume, image, False) for image in (recipe.IMAGE, CANDIDATE)]
            self.assertEqual(first.data_options(), second.data_options())
            self.assertIn('volume-nocopy,src=' + volume.name + ',dst=/data', first.data_options()[1])
            holder = upgrade.Server(volume, recipe.IMAGE, True)
            self.assertTrue(holder.data_options()[1].endswith(',readonly'))
            self.assertNotIn('--env', holder.data_options())
            self.assertIn('/bin/sleep', holder.command())

    def test_shutdown_refuses_short_container_identity(self):
        server = upgrade.Server(upgrade.Archive(Mock()), recipe.IMAGE, False)
        server.docker.inspect.return_value = dict(
            Id='a'*12, Config={'Labels': {recipe.LABEL: server.nonce}},
            Image=upgrade.bichon_workflow.IMAGE_CONFIGS[server.image], State={'Running': True},
            Mounts=[dict(Destination='/data', Type='volume', Name=server.archive.name, RW=True)])
        with self.assertRaises(recipe.RecipeError):
            server.stop()
        server.docker.call.assert_not_called()

    def test_shutdown_cannot_accept_forced_kill_or_oom(self):
        for code, oom in ((137, False), (0, True)):
            server = upgrade.Server(upgrade.Archive(Mock()), recipe.IMAGE, False)
            server.docker.inspect.return_value = {'State': dict(Status='exited', ExitCode=code, OOMKilled=oom)}
            with patch.object(server, 'owned', return_value='a'*64), self.assertRaises(recipe.RecipeError):
                server.stop()

    def test_inventory_requires_revocation_and_unique_pages(self):
        api = Mock()
        for status, duplicate in ((200, False), (401, True), (403, False)):
            api.raw.side_effect = [(200, b'[{"id":123}]'), (status, b'')]
            start = 0 if duplicate else 25
            api.request.side_effect = [dict(total_items=40, items=[dict(id=str(i)) for i in range(n, n+size)])
                                       for n, size in ((0, 25), (start, 15))]
            if status == 200 or duplicate:
                with self.assertRaises(recipe.RecipeError):
                    upgrade.reader_inventory(api, CONTEXT)
            else:
                self.assertEqual(len(upgrade.reader_inventory(api, CONTEXT)), 40)

    def test_native_only_accepts_verified_tls_and_fixed_read_routes(self):
        box = Mock()
        api = upgrade.NativeApi(box)
        token = 'fixture-reader-token'
        for response in (b'[]\n200 1', b'[]\n200', b'[]\n200 0\n'):
            box.docker.call.return_value = response
            with self.assertRaises(recipe.RecipeError):
                api.raw('GET', '/api/v1/minimal-account-list', token=token)
        box.docker.call.return_value = b'[]\n200 0'
        self.assertEqual(api.raw('GET', '/api/v1/minimal-account-list', token=token), (200, b'[]'))
        args = box.docker.call.call_args.args
        self.assertIn('--cacert', args)
        self.assertIn('--tlsv1.2', args)
        self.assertNotIn('--insecure', args)
        self.assertEqual(args[-1], 'https://127.0.0.1:15630/api/v1/minimal-account-list')
        for method, path in [('DELETE', '/api/v1/minimal-account-list'), ('POST', '/api/v1/import'),
                             ('GET', 'https://fixture.invalid')]:
            with self.assertRaises(recipe.RecipeError):
                api.raw(method, path, token=token)
        for code in (0, 7, 28, 60):
            with patch.object(recipe, 'execute_result', return_value=(code, b'')):
                if code == 60:
                    api.reject_untrusted()
                else:
                    with self.assertRaises(recipe.RecipeError):
                        api.reject_untrusted()

    def test_no_reseed_or_replacement_token_and_failure_still_closes_archive(self):
        for changed in (True, False):
            events = []
            docker = Mock()
            def inspect(kind, image):
                return dict(Id=upgrade.bichon_workflow.IMAGE_CONFIGS[image], Os='linux', Architecture='amd64',
                            Config={'Labels': {'version': '2.4.2' if image == recipe.IMAGE else upgrade.TARGET}})
            docker.inspect.side_effect = inspect

            @contextmanager
            def opened(archive):
                try:
                    yield
                finally:
                    events.append('removed')

            @contextmanager
            def container(archive, image, native=False):
                events.append('native' if native else image)
                try:
                    yield Mock(image=image)
                finally:
                    events.append('closed')

            def check(server, api, context, flutter, settings):
                self.assertEqual(context, CONTEXT)
                return recipe.bichon_contracts.expected(server.image)

            with patch.object(recipe, 'Docker', return_value=docker), patch.object(upgrade.Archive, 'opened', opened), \
                    patch.object(upgrade, 'container', container), patch.object(recipe, 'Api'), patch.object(upgrade, 'NativeApi'), \
                    patch.object(recipe, 'bootstrap', return_value=CONTEXT) as seed, \
                    patch.object(recipe, 'check_adapter', side_effect=check), \
                    patch.object(upgrade, 'reader_inventory', side_effect=[set(range(40)), set(range(int(changed), 40+int(changed))), set(range(40))]):
                if changed:
                    with self.assertRaises(recipe.RecipeError):
                        upgrade.run('fixture-flutter')
                else:
                    result = upgrade.run('fixture-flutter')
                    self.assertEqual(result['preserved_message_ids'], 40)
                    self.assertEqual(result['compatibility'], 'untested')
                    self.assertNotIn('fixture-reader', json.dumps(result))
                seed.assert_called_once()
            expected = [recipe.IMAGE, 'closed', CANDIDATE, 'closed']
            self.assertEqual(events, expected + ([] if changed else ['native', 'closed']) + ['removed'])
