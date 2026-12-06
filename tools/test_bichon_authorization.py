"""Fictional authorization controls; no container or archive is contacted."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from compatibility import bichon_authorization as auth, bichon_recipe as recipe
from test_bichon_write_denial import FakeBichon, ALEX, ADMIN, READER, PROBE

USER = 123
TOKEN = 'fixture-revocation-reader-token'
TOKEN_ID = 'a' * 24


class FakeApi:
    def __init__(self, setup='session', **kwargs):
        self.setup = setup; self.fake = FakeBichon(probes=0, **kwargs)
        for i in range(3, 40): self.fake.envs['env-' + str(i)] = {**self.fake.envs['env-0'], 'id': 'env-' + str(i)}
        self.calls = []; self.revoked = False; self.revocation_works = True
        self.probe_works = True; self.active_works = True; self.list_change = lambda rows: rows

    def raw(self, method, path, body=None, token=None):
        payload = json.loads(body) if body else None
        self.calls.append((method, path, payload, token))
        def result(value): return 200, json.dumps(value).encode()
        if path == '/api/v1/access-token' and method == 'POST': return 200, TOKEN.encode()
        if path == '/api/v1/access-token-list':
            row = {'name': auth.TOKEN_NAME, 'user_id': USER}
            row.update({'token': TOKEN} if self.setup == 'session' else {'token_id': TOKEN_ID, 'token_prefix': TOKEN[:12]})
            return result(self.list_change([row]))
        if path.startswith('/api/v1/access-token/') and method == 'DELETE':
            expected = TOKEN if self.setup == 'session' else TOKEN_ID
            if path != '/api/v1/access-token/' + expected: return 404, b'{}'
            self.revoked = self.revocation_works; return 200, b''
        if path == '/api/v1/minimal-account-list' and token in (TOKEN, READER):
            if token == TOKEN and (self.revoked or not self.probe_works) or token == READER and not self.active_works: return 401, b'{}'
            return result([{'id': ALEX}])
        if path == '/api/v1/import':
            self.fake.envs[PROBE] = {'id': PROBE, 'account_id': ALEX, 'subject': auth.denial.PROBE_SUBJECT, 'from': auth.denial.PROBE_SENDER, 'message_id': auth.denial.PROBE_MESSAGE_ID, 'tags': []}
            return result({'total': 1, 'success': 1, 'failed': 0})
        if path == '/api/v1/search-messages' and 'subject' not in payload['filter']:
            items = list(self.fake.envs.values()); return result({'items': items[:25], 'total_items': len(items)})
        status, _, raw = self.fake(method, auth.ORIGIN + path, {'Authorization': 'Bearer ' + str(token)}, body)
        return status, raw

    def request(self, method, path, body=None, token=None):
        status, raw = self.raw(method, path, None if body is None else json.dumps(body).encode(), token)
        if status != 200: raise ValueError('fixture-http-failure')
        try: return json.loads(raw)
        except ValueError: return raw.decode()


def ready(check, seconds):
    value = check()
    if value is None: raise ValueError('fixture-not-ready')
    return value


def run(api):
    return auth.run(api, ADMIN, READER, ALEX, USER, api.setup, ready, 1)


class AuthorizationTests(unittest.TestCase):
    def test_both_version_bound_revocation_paths_and_write_controls_pass(self):
        for setup, identity in (('session', TOKEN), ('ticket', TOKEN_ID)):
            api = FakeApi(setup)
            self.assertEqual(run(api), TOKEN)
            self.assertTrue(api.revoked)
            self.assertNotIn(PROBE, api.fake.envs); self.assertEqual(len(api.fake.envs), 40)
            self.assertIn(('DELETE', '/api/v1/access-token/' + identity, None, ADMIN), api.calls)
            self.assertEqual(len([call for call in api.calls if call[3] == READER and call[0] == 'POST']), 3)

    def test_revoked_token_must_first_read_and_active_reader_must_survive(self):
        for change in ('probe_works', 'revocation_works', 'active_works'):
            api = FakeApi(); setattr(api, change, False)
            with self.assertRaises(ValueError): run(api)
            self.assertFalse(any(path == '/api/v1/import' for _, path, _, _ in api.calls))
            if change == 'probe_works': self.assertFalse(any(method == 'DELETE' for method, _, _, _ in api.calls))

    def test_wrong_duplicate_or_unknown_token_identity_refuses_deletion(self):
        for setup in ('session', 'ticket'):
            changes = [lambda rows: [], lambda rows: rows * 2, lambda rows: [{**rows[0], 'user_id': USER + 1}], lambda rows: [{**rows[0], 'token': 'fixture-wrong', 'token_id': '../fixture'}]]
            if setup == 'ticket': changes += [lambda rows: [{**rows[0], 'token_prefix': 'fixture-wrong'}], lambda rows: [{**rows[0], 'token': TOKEN}]]
            for change in changes:
                api = FakeApi(setup); api.list_change = change
                with self.assertRaises(ValueError): run(api)
                self.assertFalse(any(method == 'DELETE' for method, _, _, _ in api.calls))

    def test_unknown_version_policy_is_not_inferred_from_token_response(self):
        api = FakeApi()
        with self.assertRaises(ValueError): auth.run(api, ADMIN, READER, ALEX, USER, 'fixture-unreviewed', ready, 1)
        self.assertEqual(api.calls, [])

    def test_existing_probe_prevents_import_and_mail_writes(self):
        api = FakeApi(); api.fake.envs[PROBE] = {'id': PROBE, 'account_id': ALEX, 'subject': auth.denial.PROBE_SUBJECT}
        with self.assertRaises(ValueError): run(api)
        self.assertFalse(any(path == '/api/v1/import' or path in ('/api/v1/update-tags', '/api/v1/delete-messages') for _, path, _, _ in api.calls))

    def test_allowed_reader_write_or_invalid_positive_control_never_passes(self):
        for kwargs in ({'reader_can': {'update-tags'}}, {'reader_can': {'repair-message'}}, {'reader_can': {'delete-messages'}}, {'admin_tags_work': False}, {'admin_delete_works': False}, {'overwrite_works': False}):
            api = FakeApi(**kwargs)
            with patch.object(auth.denial.time, 'sleep', return_value=None), self.assertRaises(ValueError): run(api)
        api = FakeApi(reader_can={'update-tags'})
        with self.assertRaises(ValueError): run(api)
        reader_writes = [path for method, path, _, token in api.calls if method == 'POST' and token == READER]
        self.assertEqual(reader_writes, ['/api/v1/update-tags'])
        self.assertNotIn(PROBE, api.fake.envs)

    def test_non_403_reader_response_is_not_permission_evidence(self):
        for status in (200, 400, 401, 404, 500):
            api = FakeApi(); original = api.raw
            def raw(method, path, body=None, token=None):
                if method == 'POST' and token == READER: return status, b'{}'
                return original(method, path, body, token)
            with patch.object(api, 'raw', side_effect=raw), self.assertRaises(ValueError): run(api)

    def transport(self): return auth.ScopedTransport(FakeApi(), ADMIN, READER, ALEX)

    def call(self, transport, method, path, payload=None, token=ADMIN):
        return transport(method, auth.ORIGIN + path, {'Authorization': 'Bearer ' + token}, None if payload is None else json.dumps(payload).encode())

    def bind(self, transport):
        transport.api.fake.envs[PROBE] = {'id': PROBE, 'account_id': ALEX, 'subject': auth.denial.PROBE_SUBJECT, 'from': auth.denial.PROBE_SENDER, 'message_id': auth.denial.PROBE_MESSAGE_ID, 'tags': []}
        self.call(transport, 'GET', '/api/v1/envelope/' + str(ALEX) + '/' + PROBE)

    def test_mutation_requires_prior_independent_probe_identity(self):
        transport = self.transport()
        with self.assertRaises(ValueError): self.call(transport, 'POST', '/api/v1/delete-messages', {str(ALEX): [PROBE]})
        self.assertEqual(transport.api.calls, [])
        self.bind(transport); self.assertEqual(transport.probe, PROBE)

    def test_foreign_origin_query_account_and_unknown_credentials_never_reach_api(self):
        transport = self.transport()
        for url in ('https://other.fixtures.example/api/v1/minimal-account-list', auth.ORIGIN + '/api/v1/minimal-account-list?fixture=x', auth.ORIGIN + '/api/v1/envelope/2/fixture'):
            with self.assertRaises(ValueError): transport('GET', url, {'Authorization': 'Bearer ' + ADMIN}, None)
        with self.assertRaises(ValueError): self.call(transport, 'GET', '/api/v1/minimal-account-list', token='fixture-foreign')
        self.assertEqual(transport.api.calls, [])

    def test_malformed_probe_cannot_establish_mutation_ownership(self):
        for field in ('id', 'account_id', 'subject', 'from', 'message_id', 'tags'):
            transport = self.transport(); self.bind(transport); transport.probe = None
            transport.api.fake.envs[PROBE][field] = 'fixture-wrong'
            with self.assertRaises(ValueError): self.call(transport, 'GET', '/api/v1/envelope/' + str(ALEX) + '/' + PROBE)
            self.assertIsNone(transport.probe)

    def test_bulk_foreign_or_unreviewed_mutations_refuse_before_sending(self):
        transport = self.transport(); self.bind(transport); before = len(transport.api.calls)
        cases = [('/api/v1/delete-messages', {'2': [PROBE]}, ADMIN), ('/api/v1/delete-messages', {str(ALEX): [PROBE, 'fixture-other']}, ADMIN), ('/api/v1/delete-messages', {str(ALEX): ['fixture-other']}, ADMIN), ('/api/v1/users', {}, ADMIN), ('/api/v1/update-tags', {'updates': {str(ALEX): [PROBE]}, 'tags': [], 'action': 'Overwrite'}, READER)]
        for path, body, token in cases:
            with self.assertRaises(ValueError): self.call(transport, 'POST', path, body, token)
        self.assertEqual(len(transport.api.calls), before)

    def test_internal_delete_is_limited_to_token_route_and_bridge_stays_read_only(self):
        docker = unittest.mock.Mock(); api = recipe.Api(unittest.mock.Mock(docker=docker))
        for path in ('/api/v1/users/1', '/api/v1/access-token/../fixture', '/api/v1/delete-messages'):
            with self.assertRaises(recipe.RecipeError): api.raw('DELETE', path)
        self.assertEqual(docker.call.call_count, 0)
        operations = recipe.contracts.profiles()[1]['backends'][2]['contract']['operations']
        for method, path in [('DELETE', '/api/v1/access-token/' + TOKEN), ('POST', '/api/v1/delete-messages'), ('POST', '/api/v1/update-tags'), ('POST', '/api/v1/repair-message/1/fixture')]:
            self.assertFalse(recipe.allowed_read(method, path, operations))

    def test_authorization_fixture_changes_invalidate_inputs_without_changing_mail(self):
        before = recipe.execution_inputs(recipe.config())
        with patch.object(auth.denial, 'probe_eml', return_value=b'fixture-changed-probe'): after = recipe.execution_inputs(recipe.config())
        self.assertNotEqual(before['authorization_fixture_digest'], after['authorization_fixture_digest'])
        self.assertEqual(before['fixture_digest'], after['fixture_digest'])

    def test_admin_credential_or_missing_revoked_token_is_refused_before_context_write(self):
        from test_bichon_disposable_recipe import FakeDocker
        for context in ({'reader_token': 'fixture-reader'}, {'reader_token': 'fixture-reader', 'revoked_reader_token': 'fixture-revoked', 'own_account': '1', 'other_account': '2', 'other_message': '2:fixture', 'admin_token': 'fixture-admin'}):
            docker = FakeDocker()
            with patch.object(recipe, 'bootstrap', return_value=context), self.assertRaises(recipe.RecipeError): recipe.phase(docker, 'flutter', recipe.config())
            self.assertFalse(docker.exists)


if __name__ == '__main__': unittest.main()
