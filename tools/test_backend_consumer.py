"""Offline expectations are review aids, never live-server or Dart execution proof."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from compatibility import consumer, contracts, validate as metadata


class ConsumerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config, cls.manifest = consumer.load_contracts()
        cls.samples = consumer.load_json(consumer.FIXTURES)

    def example(self, identity, operation):
        backend = next(row for row in self.config['backends'] if row['backend_id'] == identity)
        batch = next(row for row in self.samples['backends'] if row['backend_id'] == identity)
        case = copy.deepcopy(next(row for row in batch['cases'] if row['operation_id'] == operation and row['expected'] == 'accept'))
        return backend, case['request'], case['response']

    def outcome(self, identity, operation, mutate, expected='refuse'):
        backend, request, response = self.example(identity, operation)
        mutate(request, response)
        result = consumer.check_sample(backend, operation, request, response)
        self.assertEqual(result['outcome'], expected, (identity, operation, result))
        return result

    def test_all_nineteen_operations_have_passing_positive_and_negative_fixtures(self):
        result = consumer.fixture_report(self.samples, self.config, list(metadata.BACKENDS))
        self.assertEqual(sum(len(row['operations']) for row in result['backends']), 19)
        self.assertEqual(sum(row['cases'] for row in result['backends']), 38)
        self.assertTrue(all(row['status'] == 'fixture_checks_passed' for row in result['backends']))
        self.assertEqual(result['compatibility'], 'untested')
        self.assertTrue(result['requires_live_tests'])

    def test_missing_either_outcome_or_operation_cannot_produce_green_coverage(self):
        for index in (0, 1):
            value = copy.deepcopy(self.samples)
            value['backends'][0]['cases'].pop(index)
            with self.assertRaises(ValueError): consumer.fixture_report(value, self.config, list(metadata.BACKENDS))
        for selected in ([], ['bichon', 'bichon'], ['unknown']):
            with self.assertRaises(ValueError): consumer.fixture_report(self.samples, self.config, selected)

    def test_duplicate_case_and_empty_case_batch_refuse(self):
        for duplicate in (False, True):
            value = copy.deepcopy(self.samples)
            value['backends'][0]['cases'] = [value['backends'][0]['cases'][0]] * 2 if duplicate else []
            with self.assertRaises(ValueError): consumer.fixture_report(value, self.config, list(metadata.BACKENDS))

    def test_selected_backend_is_honestly_scoped(self):
        result = consumer.fixture_report(self.samples, self.config, ['bichon'])
        self.assertEqual([row['backend_id'] for row in result['backends']], ['bichon'])
        self.assertEqual(result['selected_backends'], ['bichon'])

    def test_relabelled_failures_report_mismatch_without_sample_values(self):
        value = copy.deepcopy(self.samples)
        value['backends'][0]['cases'][0]['response'] = [{'id': {'private-sentinel': 'do-not-print'}}]
        result = consumer.fixture_report(value, self.config, list(metadata.BACKENDS))
        self.assertEqual(result['backends'][0]['status'], 'fixture_mismatch')
        self.assertNotIn('private-sentinel', json.dumps(result))
        self.assertNotIn('do-not-print', json.dumps(result))

    def test_requests_refuse_urls_headers_and_admin_fields(self):
        for identity in metadata.BACKENDS:
            for key in ('url', 'headers', 'credential', 'admin'):
                with self.subTest(identity=identity, key=key):
                    self.outcome(identity, 'accounts', lambda req, res: req.update({key: 'fictional'}))

    def test_mail_archiver_path_ids_and_wire_query_types(self):
        for value in ('-1', '01', '../1', '1/2', True, 1):
            self.outcome('mail-archiver', 'message', lambda req, res: req['path'].update(message_id=value))
        self.outcome('mail-archiver', 'browse', lambda req, res: req['query'].update(page=1))
        self.outcome('mail-archiver', 'browse', lambda req, res: req['query'].update(pageSize='100'))

    def test_mail_archiver_ids_and_counts_are_typed_not_coerced(self):
        for value in (True, None, {}, [], ''):
            self.outcome('mail-archiver', 'accounts', lambda req, res: res[0].update(id=value))
        for value in (True, -1, 1.5, '1', consumer.MAX_INT + 1):
            self.outcome('mail-archiver', 'browse', lambda req, res: res.update(totalPages=value))
        self.outcome('mail-archiver', 'accounts', lambda req, res: res[0].update(id=-1), 'accept')

    def test_mail_archiver_optional_values_and_unknown_response_fields(self):
        self.outcome('mail-archiver', 'browse', lambda req, res: res.update(page=None, totalItems=None, unrelated={'ignored': True}), 'accept')
        self.outcome('mail-archiver', 'message', lambda req, res: res.update(textBody=3))
        self.outcome('mail-archiver', 'message', lambda req, res: res['attachments'][0].update(size=1.5), 'accept')
        self.outcome('mail-archiver', 'message', lambda req, res: res['attachments'][0].update(size=True))

    def test_recursive_folders_enforce_depth_count_duplicates_and_utf16_limits(self):
        backend, request, _ = self.example('mail-archiver', 'folders')
        def chain(depth):
            child = None
            for level in reversed(range(depth + 1)):
                child = {'name': 'folder', 'fullPath': str(level), 'totalCount': 0, 'children': [] if child is None else [child]}
            return [child]
        self.assertEqual(consumer.check_sample(backend, 'folders', request, chain(32))['outcome'], 'accept')
        self.assertEqual(consumer.check_sample(backend, 'folders', request, chain(33))['issue']['code'], 'folder_limit')
        folders = [{'name': 'folder', 'fullPath': str(index), 'totalCount': 0} for index in range(2000)]
        self.assertEqual(consumer.check_sample(backend, 'folders', request, folders)['outcome'], 'accept')
        folders.append({'name': 'extra', 'fullPath': 'extra', 'totalCount': 0})
        self.assertEqual(consumer.check_sample(backend, 'folders', request, folders)['outcome'], 'refuse')
        self.outcome('mail-archiver', 'folders', lambda req, res: res.append(copy.deepcopy(res[0])))
        self.outcome('mail-archiver', 'folders', lambda req, res: res[0].update(name='\U0001f600' * 4096), 'accept')
        self.outcome('mail-archiver', 'folders', lambda req, res: res[0].update(name='\U0001f600' * 4097))

    def test_all_three_stats_fields_are_required_nonnegative_integers(self):
        for name in ('emails', 'accounts', 'attachments'):
            self.outcome('mail-archiver', 'stats', lambda req, res: res.pop(name))
            self.outcome('mail-archiver', 'stats', lambda req, res: res.update({name: False}))

    def test_open_archiver_safe_read_policy_is_explicit_and_scoped(self):
        for policy in (True, None, 'false', 0):
            self.outcome('open-archiver', 'message', lambda req, res: req['context'].update(preserve_original_file=policy))
        self.outcome('open-archiver', 'accounts', lambda req, res: res[0].pop('preserveOriginalFile'))
        self.outcome('open-archiver', 'message', lambda req, res: res.update(ingestionSourceId='other-source'))
        self.outcome('open-archiver', 'message', lambda req, res: res.update(ingestionSourceId=None), 'accept')

    def test_open_archiver_raw_buffer_requires_bytes_without_coercion(self):
        for raw in ({}, [], {'type': 'Buffer', 'data': [True]}, {'type': 'Buffer', 'data': [256]}, {'type': 'Buffer', 'data': [-1]}, {'type': 'Buffer', 'data': [1.0]}, {'type': 'Other', 'data': []}):
            self.outcome('open-archiver', 'message', lambda req, res: res.update(raw=raw))
        self.outcome('open-archiver', 'message', lambda req, res: res.update(raw={'type': 'Buffer', 'data': [0, 255]}), 'accept')
        self.outcome('open-archiver', 'message', lambda req, res: res.update(path=False))

    def test_open_archiver_timestamp_seconds_milliseconds_and_bounds(self):
        for value in (None, 0, -1, 100000000000, 100000000001, -8640000000000000, 8640000000000000):
            self.outcome('open-archiver', 'search', lambda req, res: res['hits'][0].update(timestamp=value), 'accept')
        for value in (True, '1', 1.0, 8640000000000001, -8640000000000001):
            self.outcome('open-archiver', 'search', lambda req, res: res['hits'][0].update(timestamp=value))

    def test_open_archiver_attachment_metadata_and_known_handle(self):
        for path in ('', 'bad\x00path', 'bad\x7fpath', 'x' * 1025):
            self.outcome('open-archiver', 'message', lambda req, res: res['attachments'][0].update(storagePath=path))
        self.outcome('open-archiver', 'message', lambda req, res: res['attachments'][0].update(sizeBytes=True))
        self.outcome('open-archiver', 'attachment', lambda req, res: req['query'].update(path='other/fixture.bin'))

    def test_bichon_ids_dates_and_page_size(self):
        for value in (True, 0, -1, '1', consumer.MAX_INT + 1):
            self.outcome('bichon', 'accounts', lambda req, res: res[0].update(id=value))
        for value in (None, 0, -8640000000000000, 8640000000000000):
            self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(date=value), 'accept')
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(date=8640000000000001))
        self.outcome('bichon', 'browse', lambda req, res: res.update(items=res['items'] * 26))
        self.outcome('bichon', 'browse', lambda req, res: req['body'].update(page_size=100))

    def test_bichon_count_fallback_validates_only_the_selected_field(self):
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(regular_attachment_count=0, attachment_count='ignored'), 'accept')
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(regular_attachment_count=None, attachment_count=1), 'accept')
        for value in (True, 1.0, '1', -1, consumer.MAX_INT + 1):
            self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(regular_attachment_count=value))
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].pop('attachment_count'))
        self.outcome('bichon', 'message', lambda req, res: res.update(regular_attachment_count='unused', attachment_count=False, mailbox_id={}), 'accept')
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(mailbox_name={}), 'accept')
        self.outcome('bichon', 'message', lambda req, res: res.update(mailbox_name={}))

    def test_bichon_account_message_and_selected_mailbox_isolation(self):
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(account_id=2))
        self.outcome('bichon', 'message', lambda req, res: res.update(id='other-envelope'))
        self.outcome('bichon', 'message', lambda req, res: res.update(account_id=2))
        def selected(req, res, value):
            req['body']['filter']['mailbox_ids'] = [1]
            res['items'][0]['mailbox_id'] = value
        for value in (None, True, '1', 2):
            self.outcome('bichon', 'browse', lambda req, res: selected(req, res, value))
        self.outcome('bichon', 'browse', lambda req, res: selected(req, res, 1), 'accept')
        self.outcome('bichon', 'browse', lambda req, res: res['items'][0].update(mailbox_id='unused'), 'accept')

    def test_bichon_inline_records_skip_unconsumed_fields(self):
        self.outcome('bichon', 'message_content', lambda req, res: res.update(attachments=[{'inline': True, 'size': {}, 'content_hash': False}]), 'accept')
        for attachment in ({'inline': False}, {'inline': 1}, {'inline': False, 'content_hash': 'bad/hash', 'size': 0}, {'inline': False, 'content_hash': 'fixture', 'size': True}):
            self.outcome('bichon', 'message_content', lambda req, res: res.update(attachments=[attachment]))
        self.outcome('bichon', 'message_content', lambda req, res: req['query'].update(block_remote_content='false'))

    def test_bichon_folders_require_readiness_and_account_scope(self):
        backend, request, _ = self.example('bichon', 'folders')
        for status in ('fetching', 'error'):
            self.assertEqual(consumer.check_sample(backend, 'folders', request, {'status': status})['issue']['code'], 'not_ready')
        self.outcome('bichon', 'folders', lambda req, res: res['mailboxes'][0].update(account_id=2))
        self.outcome('bichon', 'folders', lambda req, res: res['mailboxes'].append(copy.deepcopy(res['mailboxes'][0])))
        self.outcome('bichon', 'folders', lambda req, res: res['mailboxes'][0].update(name='/'.join(['x'] * 33)), 'accept')
        self.outcome('bichon', 'folders', lambda req, res: res['mailboxes'][0].update(name='/'.join(['x'] * 34)))
        self.outcome('bichon', 'folders', lambda req, res: req['query'].update(remote='true'))

    def test_transfer_descriptor_uses_request_expected_size_not_response_claim(self):
        for identity in ('open-archiver', 'bichon'):
            self.outcome(identity, 'attachment', lambda req, res: res.update(received_bytes=2))
            self.outcome(identity, 'attachment', lambda req, res: res.update(content_length=2))
            self.outcome(identity, 'attachment', lambda req, res: res.update(content_length=-1), 'accept')
            self.outcome(identity, 'attachment', lambda req, res: res.update(expected_bytes=2, received_bytes=2))
            self.outcome(identity, 'attachment', lambda req, res: req['context'].update(expected_bytes=True))
        self.outcome('mail-archiver', 'attachment', lambda req, res: res.update(received_bytes=2), 'accept')
        for identity in metadata.BACKENDS:
            self.outcome(identity, 'attachment', lambda req, res: res.update(status=302))
            self.outcome(identity, 'attachment', lambda req, res: res.update(content_length=-2))
        self.outcome('bichon', 'attachment', lambda req, res: req['query'].update(content_hash='different'))

    def test_calendar_dates_and_opaque_ids_refuse_malformed_inputs(self):
        for value in ('2026-02-29', '2026-13-01', '2026-1-01', 'not-a-date'):
            self.outcome('mail-archiver', 'browse', lambda req, res: req['query'].update({'from': value}))
        self.outcome('mail-archiver', 'browse', lambda req, res: req['query'].update({'from': '2024-02-29'}), 'accept')
        for value in ('../source', 'x' * 65, '', 1):
            self.outcome('open-archiver', 'browse', lambda req, res: req['path'].update(source_id=value))

    def test_schema_audit_uses_generated_bichon_fields_but_keeps_binary_unexecuted(self):
        before = contracts.digest(self.manifest)
        result = consumer.audit(self.config, self.manifest, list(metadata.BACKENDS))
        self.assertEqual(result['status'], 'review_required')
        self.assertEqual(result['compatibility'], 'untested')
        self.assertTrue(result['requires_live_tests'])
        bichon = [row for row in result['findings'] if row['backend_id'] == 'bichon']
        self.assertEqual([(row['operation_id'], row['code']) for row in bichon], [('attachment', 'binary_transport_unexecuted')])
        self.assertTrue(any(row['code'] == 'binary_transport_unexecuted' for row in result['findings']))
        self.assertEqual(before, contracts.digest(self.manifest))

    def test_schema_dsl_refuses_external_references_cycles_and_unknown_keywords(self):
        for node, definitions in (({'ref': 'https://invalid.test/schema'}, {}), ({'ref': 'x'}, {'x': {'ref': 'x'}}), ({'type': 'string', 'pattern': '.*'}, {}), ({'type': 'array'}, {}), ({'type': 'string', 'format': 'unreviewed'}, {}), ({'type': 'integer', 'minimum': True}, {})):
            with self.assertRaises(ValueError): consumer.validate_schema(node, definitions)

    def test_source_guard_accepts_crlf_but_refuses_adapter_drift_and_symlinks(self):
        profiles, manifest = contracts.profiles()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'contracts.json'
            path.write_text(json.dumps(self.config))
            for source in self.config['adapter_sources']:
                target = root / source['path']
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((metadata.ROOT / source['path']).read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
            with patch.object(consumer, 'CONFIG', path), patch.object(metadata, 'ROOT', root), patch.object(contracts, 'profiles', return_value=(profiles, manifest)):
                consumer.load_contracts()
                target.write_bytes(target.read_bytes() + b'// source drift\r\n')
                with self.assertRaises(ValueError): consumer.load_contracts()
                target.unlink()
                target.symlink_to(path)
                with self.assertRaises(ValueError): consumer.load_contracts()

    def test_contract_digest_inventory_commit_and_operation_tampering_refuse(self):
        for mutate in (lambda value: value.update(inventory_digest='sha256:' + '0' * 64), lambda value: value['backends'][0].update(upstream_commit='0' * 40), lambda value: value['backends'][0]['definitions']['count'].update(minimum=-1), lambda value: value['backends'][0]['operations'][0].update(method='DELETE')):
            value = copy.deepcopy(self.config); mutate(value)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'contracts.json'; path.write_text(json.dumps(value))
                with patch.object(consumer, 'CONFIG', path), self.assertRaises(ValueError): consumer.load_contracts()

    def test_json_duplicate_nonfinite_size_depth_and_node_limits_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input.json'
            for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b' ' * (consumer.MAX_BYTES + 1), b'[' * 98 + b'0' + b']' * 98):
                path.write_bytes(raw)
                with self.assertRaises(ValueError): consumer.load_json(path)
        with patch.object(consumer, 'MAX_NODES', 2), self.assertRaises(ValueError): consumer.bounded([0, 1, 2])

    def test_cli_exits_and_refused_input_do_not_echo_private_values_or_paths(self):
        for mode, expected in (('fixtures', 0), ('audit', 1)):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout): self.assertEqual(consumer.main([mode]), expected)
            self.assertEqual(json.loads(stdout.getvalue())['compatibility'], 'untested')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'private-filename.json'
            path.write_text('{"private-field":"private-value"}')
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(consumer.main(['fixtures', '--input', str(path)]), 2)
            self.assertEqual(stdout.getvalue(), '')
            self.assertNotIn('private-', stderr.getvalue())
        with patch.object(consumer, 'MAX_FINDINGS', 0), self.assertRaises(ValueError):
            consumer.audit(self.config, self.manifest, list(metadata.BACKENDS))


if __name__ == '__main__': unittest.main()
