"""Exercise the public dispatch menus and the real per-operation input guards."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from compatibility import (cycle, entrypoints as menus, incident_workflow, monitor,
                           report_workflow, sampled_publication, watchdog, workflow)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'event.json'
        self.env = dict(workflow.CONTEXT, GITHUB_RUN_ID='123', GITHUB_SHA='a'*40,
                        GITHUB_EVENT_PATH=str(self.path))
        self.event = dict(repository=dict(id=1451770492, private=False, owner={'id':42720570},
                                          full_name='Kuncarlos91/MailBurrow'), sender=dict(id=42720570))
        self.manual = dict(backend='all', release_id='', save='false', publish='false')

    def select(self, **inputs):
        self.path.write_text(json.dumps(dict(self.event, inputs=inputs)))

    def test_two_workflows_and_closed_default_inputs(self):
        files = {p.name for p in (menus.validate.ROOT/'.github/workflows').glob('backend-compatibility-*')}
        self.assertEqual(files, {menus.MONITOR, menus.TEST})
        self.assertEqual(set(monitor.WORKFLOWS), files)
        workflow.check_policy()
        policy = menus.monitor_policy()
        for operation in menus.OPERATIONS[1:]:
            jobs = [job for key, job in policy['jobs'].items() if key.startswith(operation+'_')]
            self.assertTrue(jobs)
            for job in jobs:
                self.assertIn("inputs.operation == '" + operation + "'", job['if'])
                self.assertIn(workflow.GUARD, job['if'])
                self.assertLessEqual(list(job['permissions'].values()).count('write'), 1)
        self.assertIn("inputs.operation == 'preview'", policy['jobs']['scan']['if'])
        for item in (policy, menus.test_policy()):
            for value in item['on']['workflow_dispatch']['inputs'].values():
                if value['type'] == 'boolean':
                    self.assertIs(value['default'], False)

    def test_monitor_dispatch_filters_and_preserves_write_choices(self):
        with patch.object(workflow.subprocess, 'run') as run:
            run.return_value.stdout = self.env['GITHUB_SHA']
            self.select(**dict(self.manual, operation='discovery', save='true', backend='bichon'))
            event, backends = workflow.checked_context(self.env)
            self.assertTrue(workflow.persistence_requested(event))
            self.assertEqual(backends, ['bichon'])
            self.select(**dict(self.manual, operation='health', backend='open-archiver'))
            self.assertEqual(monitor.checked_context(self.env), (['open-archiver'], False))
            self.select(**dict(self.manual, operation='release', backend='mail-archiver', release_id='123', publish='true'))
            self.assertEqual(report_workflow.checked_context(self.env), ('mail-archiver',123,True))
            self.select(**dict(self.manual, operation='incidents'))
            self.assertFalse(incident_workflow.checked_context(self.env))
            self.assertEqual(menus.monitor_event(dict(inputs=dict(self.manual, operation='preview')), 'preview')['inputs'], {})

    def test_rejects_cross_operation_inputs_before_writes(self):
        for operation, changes in [('preview',dict(publish=True)), ('discovery',dict(publish=True)),
                                   ('health',dict(save='other')), ('incidents',dict(backend='bichon')),
                                   ('release',dict(save=True)), ('health',dict(release_id='123')),
                                   ('discovery',dict(operation='health')), ('health',dict(url='fixture'))]:
            value = dict(self.manual, operation=operation)
            value.update(changes)
            with self.subTest(value=value), self.assertRaises(ValueError):
                menus.monitor_event(dict(inputs=value), operation)

    def test_backend_and_version_bound_through_comparison_and_publishers(self):
        newest = {'bichon':'2.4.9', 'open-archiver':'0.7.0', 'mail-archiver':'2611.3'}
        for backend, host in menus.hosts().items():
            for mode in (*host.MODES, 'latest-reviewed'):
                self.select(backend=backend, mode=mode, publish='true', draft_matrix='true')
                expected = newest[backend] if mode == 'latest-reviewed' else mode
                self.assertEqual(host.context(self.env, check_source=False), expected)
                for flag in ('publish','draft_matrix'):
                    with patch.object(sampled_publication.subprocess,'run') as run:
                        run.side_effect = [type('Head',(),{'stdout':self.env['GITHUB_SHA']}),
                                           type('Clean',(),{'stdout':''})]
                        self.assertEqual(sampled_publication.checked_context(self.env,backend,opt_in=flag), expected)
                with patch.object(host,'main',return_value=0) as call:
                    self.assertEqual(menus.route('prepare', self.env), 0)
                    call.assert_called_once_with(['--prepare'])
            for bad in ('arbitrary', '2.4.9' if backend!='bichon' else '0.7.0'):
                self.select(backend=backend,mode=bad)
                with self.assertRaises(ValueError):
                    menus.route('run', self.env)
        self.select(backend='open-archiver',mode='baseline-control')
        with self.assertRaises(ValueError):
            menus.hosts()['bichon'].context(self.env,check_source=False)

    def test_retired_runs_count_once_and_incomplete_inventory_is_refused(self):
        now = watchdog.discover._timestamp_value('2026-12-13T12:00:00Z')
        page = [{'id':i, 'event':'workflow_dispatch','path':'other'} for i in range(1,22)]
        page[-1]['path'] = next(iter(watchdog.RETIRED))
        def get(path):
            return dict(total_count=21, workflow_runs=page[:20] if path.endswith('page=1') else page[20:])
        self.assertEqual(watchdog.retired_runs(get, now-watchdog.WINDOW, now), page[-1:])
        page[-1]['id'] = 1
        with self.assertRaises(ValueError):
            watchdog.retired_runs(get, now-watchdog.WINDOW, now)
