"""Boundary and queue tests for gated compatibility monitoring."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from compatibility import cycle as c, open_archiver_workflow as oa

NOW = '2026-12-13T14:01:00Z'


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(c.workflow.CONTEXT, GITHUB_SHA='a'*40, GITHUB_RUN_ID='123',
                        GITHUB_ACTOR=c.workflow.OWNER, GITHUB_EVENT_NAME='schedule',
                        GITHUB_WORKFLOW_REF=f'{c.state.REPOSITORY}/.github/workflows/{c.NAME}@refs/heads/main',
                        GITHUB_WORKFLOW_SHA='a'*40, FREE_ACTIONS_SHA='a'*40, CYCLE_LEVEL='compare')
        self.repo = dict(id=c.state.REPOSITORY_ID, owner=dict(id=c.state.OWNER_ID),
                         private=False, full_name=c.state.REPOSITORY, default_branch='main')
        self.event = dict(schedule=c.DAILY, repository=self.repo)
        self.manifest = c.validate.load_json(c.ROOT/'config/backend-compatibility.json')
        fixture = c.discover.FixtureSource(c.validate.load_json(c.ROOT/'test/fixtures/compatibility/releases.json'))
        fixture.origin = 'github'
        releases = c.discover.poll(self.manifest, c.discover.initial_state(self.manifest), fixture, NOW)
        self.snapshot = dict(head='b'*40, state=releases)

    def test_policy_restricts_runner_and_splits_permissions(self):
        policy = c.expected_workflow()
        from compatibility import entrypoints as e
        self.assertEqual(e.monitor_policy(), c.validate.load_json(c.ROOT/'.github/workflows'/c.NAME))
        for name, job in policy['jobs'].items():
            self.assertEqual(job['runs-on'], 'ubuntu-24.04')
            self.assertIn('vars.MAILBURROW_FREE_ACTIONS_SHA == github.sha', job['if'])
            self.assertIn("github.actor_id == '42720570'", job['if'])
            self.assertNotIn('actions:write', json.dumps(job).replace(' ', '').replace('"', ''))
            self.assertLessEqual(list(job['permissions'].values()).count('write'), 1)
            if name in c.validate.BACKENDS:
                self.assertEqual(job['permissions'], {'contents':'read'})
                self.assertIn('acknowledge', job['needs'])
                self.assertNotIn('github.token', json.dumps(job))
                self.assertIn('--cleanup', job['steps'][-1]['run'])
        self.assertNotIn('secrets.', json.dumps(policy))

    def test_manual_is_preview_even_with_variables(self):
        env = dict(self.env, GITHUB_EVENT_NAME='workflow_dispatch')
        event = dict(repository=self.repo, sender=dict(id=c.state.OWNER_ID))
        self.assertEqual(c.authorize(env, event), 'preview')
        with self.assertRaises(ValueError):
            c.authorize(env, dict(event, inputs={'publish':True}))

    def test_schedule_context_cannot_be_replayed(self):
        self.assertEqual(c.authorize(self.env, self.event), 'compare')
        self.assertEqual(c.authorize(self.env, dict(self.event, schedule=c.WEEKLY)), 'weekly')
        for key in self.env:
            with self.subTest(key=key), self.assertRaises(ValueError):
                c.authorize(dict(self.env, **{key:''}), self.event)
        for event in (dict(self.event, schedule='* * * * *'), dict(self.event, repository=dict(self.repo, private=True)),
                      dict(self.event, repository=dict(self.repo, default_branch='test'))):
            with self.assertRaises(ValueError):
                c.authorize(self.env, event)

    def test_exact_target_only_and_no_weekly_comparison(self):
        for backend, pins in c.watchdog.candidate_pins().items():
            for pin in pins:
                env = dict(self.env, CYCLE_TARGET=f"{backend}/{pin['version']}/{pin['release_id']}")
                self.assertEqual(c.comparison_mode(env, self.event, backend), pin['version'])
                for change in (dict(CYCLE_LEVEL='observe'), dict(CYCLE_LEVEL='report'),
                               dict(CYCLE_TARGET=env['CYCLE_TARGET']+'1')):
                    with self.assertRaises(ValueError):
                        c.comparison_mode(dict(env, **change), self.event, backend)
                with self.assertRaises(ValueError):
                    c.comparison_mode(env, dict(self.event, schedule=c.WEEKLY), backend)

    def test_next_pending_unpinned_release_gets_no_execution_target(self):
        plan, target = c.next_release(self.snapshot, self.manifest, self.env, NOW)
        self.assertEqual(target, '')
        self.assertTrue(c.report.validate_plan(plan, self.snapshot, self.manifest, self.env, NOW))
        with patch.object(c.discover, 'report_status', return_value='reported'):
            self.assertEqual(c.next_release(self.snapshot, self.manifest, self.env, NOW), (None, ''))

    def test_no_scan_on_exhausted_budget(self):
        with patch.object(c, 'budget', return_value=(108,0)), patch.object(c, 'summary'), \
                patch.object(c.discover, 'poll') as poll, self.assertRaises(ValueError):
            c.scan(dict(self.env, GITHUB_TOKEN='fixture'), 'compare', Mock(), Mock(), self.manifest, NOW)
        poll.assert_not_called()

    def test_preview_and_weekly_never_emit_writer_inputs(self):
        history = c.history.initial(self.manifest)
        with tempfile.TemporaryDirectory() as directory:
            env = dict(self.env, GITHUB_STEP_SUMMARY=str(Path(directory)/'log'), GITHUB_TOKEN='fixture')
            for level in ('preview','weekly','observe'):
                store = Mock()
                store.read.return_value = self.snapshot
                prior = Mock()
                prior.read.return_value = dict(head=None, state=history)
                with patch.object(c, 'budget', return_value=(95,0)), patch.object(c.discover,'poll',return_value=self.snapshot['state']), \
                        patch.object(c.monitor.advisories,'poll',return_value=[]), patch.object(c.watchdog,'compare_live'), \
                        patch.object(c.monitor,'WorkflowSource'), patch.object(c.monitor,'assessment',return_value=dict(discovery={'sources':[]}, reasons=[])), \
                        patch.object(c.history, 'make_proposal',return_value={}), patch.object(c.state,'make_proposal',return_value={}), \
                        patch.object(c,'output') as out:
                    c.scan(env, level, store, prior, self.manifest, NOW)
                    if level == 'observe':
                        out.assert_any_call(env, 'room', 'no')
                    else:
                        out.assert_not_called()
                    store.publish.assert_not_called()
                    prior.publish.assert_not_called()

    def test_weekly_history_warns_but_current_health_decides(self):
        store, prior = Mock(), Mock()
        store.read.return_value = self.snapshot
        prior.read.return_value = dict(state=c.history.initial(self.manifest))
        env = dict(self.env, GITHUB_TOKEN='fixture')
        for failed in (0, 5):
            for signals in ([], ['stale_heartbeat']):
                rows = [dict(backend_id='bichon', pending_reports=1, reasons=signals)]
                with self.subTest(failed=failed, signals=signals), \
                        patch.object(c, 'budget', return_value=(46, failed)), \
                        patch.object(c.discover, 'poll'), patch.object(c.monitor.advisories, 'poll'), \
                        patch.object(c.watchdog, 'queues', return_value=rows), \
                        patch.object(c.watchdog, 'compare_live') as compare, \
                        patch.object(c, 'summary') as summary, patch('builtins.print') as warning:
                    self.assertEqual(c.scan(env, 'weekly', store, prior, self.manifest, NOW), bool(signals))
                    compare.assert_called_once()
                    self.assertIn(f'{failed} unsuccessful runs', summary.call_args_list[0].args[1])
                    self.assertEqual(warning.called, bool(failed))

    def test_failure_diagnostic_is_closed(self):
        value = dict(status='infrastructure_failed', compatibility='untested', error='open_archiver_adapter_failed',
                     phase='candidate', stage='expiry', baseline_passed=True)
        self.assertEqual(oa.failure_detail(json.dumps(value).encode()), 'candidate/expiry')
        for raw in [b'fixture-private', json.dumps(dict(value, extra='fixture-private')).encode(),
                    json.dumps(dict(value, stage='fixture-private')).encode()]:
            self.assertEqual(oa.failure_detail(raw), 'unclassified')

    def test_eligible_but_deferred_release_is_not_acknowledged(self):
        store, advisory_store = Mock(), Mock()
        store.publish.return_value = self.snapshot['head']
        store.read.return_value = self.snapshot
        pin = c.watchdog.candidate_pins()['bichon'][0]
        target = f"bichon/{pin['version']}/{pin['release_id']}"
        env = dict(self.env, RELEASES='r', ADVISORIES='a', ROOM='no')
        with patch.object(c.state, 'decode_proposal', return_value={'backends':sorted(c.validate.BACKENDS)}), \
                patch.object(c.state, 'validate_proposal'), patch.object(c.history, 'validate_proposal'), \
                patch.object(c, 'summary'), patch.object(c, 'output') as out, \
                patch.object(c, 'next_release', return_value=({'backend_id':'bichon','release_id':pin['release_id']}, target)):
            c.save(env, 'compare', store, advisory_store, self.manifest, NOW)
            out.assert_called_once_with(env, 'target', target)

    def test_notification_and_acknowledgement_are_separate_and_bound(self):
        plan = {'backend_id':'bichon'}
        receipt = {'plan':plan, 'issue_number':123}
        env = dict(self.env, GITHUB_TOKEN='fixture', PLAN=c.report.encode(plan), GITHUB_EVENT_PATH='event',
                   RECEIPT=c.report.encode(receipt))
        load = c.validate.load_json
        with patch.object(c.validate, 'load_json', side_effect=lambda p: self.event if p == 'event' else load(p)), \
                patch.object(c.subprocess, 'check_output', return_value=env['GITHUB_SHA']), \
                patch.object(c.state.StateStore, 'head', return_value=env['GITHUB_SHA']), \
                patch.object(c, 'summary'), patch.object(c, 'output') as out, \
                patch.object(c.report, 'publish', return_value=receipt) as publish, \
                patch.object(c.report, 'acknowledge') as ack:
            c.run(env, 'notify')
            out.assert_called_once_with(env, 'receipt', env['RECEIPT'])
            self.assertTrue(publish.call_args.args[2].writer)
            self.assertFalse(publish.call_args.args[1].client.writer)
            ack.assert_not_called()
            with self.assertRaises(ValueError):
                c.run(dict(env, RECEIPT=c.report.encode(dict(receipt, plan={}))), 'acknowledge')
            ack.assert_not_called()
            c.run(env, 'acknowledge')
            self.assertFalse(ack.call_args.args[2].writer)
            self.assertTrue(ack.call_args.args[1].client.writer)

    def test_only_current_active_cycle_is_excluded_from_estimate(self):
        path = '.github/workflows/' + c.NAME
        run = dict(id=23, path=path, repository=dict(id=c.state.REPOSITORY_ID), workflow_id=42,
                   status='in_progress', created_at=NOW, run_attempt=1)
        for exclude in (None, 22, 23):
            client = Mock()
            client._request.side_effect = [dict(id=42, path=path, state='active'),
                                           dict(total_count=1, workflow_runs=[run]), dict(total_count=0, workflow_runs=[])]
            if exclude == 23:
                row = c.watchdog.activity(client, c.NAME, c.discover._timestamp_value(NOW), exclude=exclude)
                self.assertEqual(row['estimated_job_minutes'], 0)
            else:
                with self.assertRaises(ValueError):
                    c.watchdog.activity(client, c.NAME, c.discover._timestamp_value(NOW), exclude=exclude)
