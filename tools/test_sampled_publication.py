"""Fictional GitHub responses only; no hosted dispatch or issue mutation."""
import copy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from compatibility import sampled_publication as p, results, report, workflow

ENV = {**workflow.CONTEXT, 'GITHUB_SHA':'a'*40, 'GITHUB_RUN_ID':'123'}
NOW = '2026-12-07T22:00:00Z'
PAIRS = [('bichon','2.4.6'),('mail-archiver','2611.3'),('open-archiver','0.7.0')]


def issue(document, number=1):
    return {**document, 'number':number, 'id':100+number, 'user':copy.deepcopy(report.BOT),
            'url':f'https://api.github.com/repos/Kuncarlos91/MailBurrow/issues/{number}',
            'html_url':f'https://github.com/Kuncarlos91/MailBurrow/issues/{number}',
            'state':'open', 'locked':False}


class Client:
    writer = True
    def __init__(self, backend='bichon', passed=True):
        self.run = {'id':123, 'run_attempt':1, 'head_sha':'a'*40, 'head_branch':'main',
                    'event':'workflow_dispatch', 'path':'.github/workflows/backend-compatibility-test.yml',
                    'repository':{'id':1451770492,'private':False,'full_name':'Kuncarlos91/MailBurrow'},
                    'actor':{'id':42720570,'login':'Kuncarlos91'}, 'triggering_actor':{'id':42720570,'login':'Kuncarlos91'}}
        names = ['Check out run source','Validate owner, source and workflow policy','Set up Flutter',
                 'Resolve locked dependencies','Run fixed fictional adapter checks','Verify owned resource cleanup']
        self.job = {'name':f'comparison ({backend})','run_id':123,'run_attempt':1,'head_sha':'a'*40,'status':'completed',
                    'conclusion':'success' if passed else 'failure','completed_at':NOW,
                    'steps':[{'name':name,'status':'completed','conclusion':'success' if passed or name!=names[4] else 'failure'} for name in names]}
        self.head='a'*40; self.rows=[]; self.writes=[]; self.reads=[]; self.pages=None; self.corrupt=False

    def read(self, suffix):
        self.reads.append(suffix)
        if suffix=='/git/ref/heads/main': return {'object':{'sha':self.head}}
        if suffix.endswith('/jobs?per_page=100'): return {'total_count':2,'jobs':[copy.deepcopy(self.job),{'name':'report'}]}
        return copy.deepcopy(self.run)

    def call(self, method, number=None, payload=None, *, page=None):
        if method=='GET':
            if page: return copy.deepcopy(self.pages[page-1] if self.pages else self.rows)
            row=next(row for row in self.rows if row['number']==number)
            result=copy.deepcopy(row)
            if self.corrupt: result['body']+='fixture-sensitive'
            return result
        self.writes.append((method,number,copy.deepcopy(payload)))
        if method=='POST': self.rows.append(issue(payload)); return copy.deepcopy(self.rows[-1])
        row=next(row for row in self.rows if row['number']==number);row.update(payload);return copy.deepcopy(row)


class PublicationTests(unittest.TestCase):
    def test_all_backends_create_readback_and_recover_without_duplicate_or_churn(self):
        for backend,mode in PAIRS:
            for mode in (mode,'baseline-control'):
                client=Client(backend)
                first=p.publish(client,ENV,backend,mode,NOW)
                self.assertEqual(first,{'issue_number':1,'action':'created'})
                self.assertEqual(len(client.writes),1)
                self.assertEqual(p.publish(client,ENV,backend,mode,NOW)['action'],'unchanged')
                self.assertEqual(len(client.writes),1)
                self.assertIn('Compatibility: **untested**',client.rows[0]['body'])
                self.assertTrue(any('/attempts/1/jobs' in url for url in client.reads))

    def test_failure_and_recovery_update_same_issue_without_claiming_regression(self):
        for backend,mode in PAIRS:
            client=Client(backend)
            p.publish(client,ENV,backend,mode,NOW)
            client.job['conclusion']='failure';client.job['steps'][4]['conclusion']='failure'
            self.assertEqual(p.publish(client,ENV,backend,mode,NOW)['action'],'updated')
            self.assertIn('**evidence_incomplete**',client.rows[0]['body'])
            self.assertEqual(p.publish(client,ENV,backend,mode,NOW)['action'],'unchanged')
            client.job['conclusion']='success';client.job['steps'][4]['conclusion']='success'
            self.assertEqual(p.publish(client,ENV,backend,mode,NOW)['action'],'updated')
            self.assertEqual([w[0] for w in client.writes],['POST','PATCH','PATCH'])

    def test_source_only_change_keeps_original_evidence_link(self):
        client=Client();p.publish(client,ENV,'bichon','2.4.6',NOW);original=copy.deepcopy(client.rows)
        env={**ENV,'GITHUB_SHA':'b'*40};client.head='b'*40;client.run['head_sha']='b'*40;client.job['head_sha']='b'*40
        self.assertEqual(p.publish(client,env,'bichon','2.4.6',NOW)['action'],'unchanged')
        self.assertEqual(client.rows,original);self.assertEqual(len(client.writes),1)

    def test_wrong_run_repository_owner_attempt_source_event_branch_and_path_refuse(self):
        changes=[('id',124),('run_attempt',2),('run_attempt',True),('head_sha','b'*40),('head_branch','fixture'),
                 ('event','pull_request'),('path','fixture.yml'),('repository',{'id':1}),
                 ('repository',[]),('actor',{'id':1}),('triggering_actor',{'id':42720570,'login':'fixture'})]
        for key,value in changes:
            client=Client();client.run[key]=value
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)

    def test_job_binding_missing_steps_cleanup_cancel_and_stale_evidence_refuse(self):
        changes=[('name','comparison (open-archiver)'),('run_id',124),('run_attempt',2),('head_sha','b'*40),('status','in_progress'),
                 ('conclusion','cancelled'),('completed_at','2026-12-07T21:44:59Z'),
                 ('completed_at','2026-12-07T22:00:01Z'),('steps',[])]
        for key,value in changes:
            client=Client();client.job[key]=value
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)
        for index in range(6):
            client=Client();client.job['steps'][index]['conclusion']='failure'
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)

    def test_incomplete_and_duplicate_job_inventory_refuse(self):
        for payload in [{'total_count':3,'jobs':[]},{'total_count':2,'jobs':[Client().job,Client().job]}, {'total_count':False,'jobs':[]}]:
            client=Client();read=client.read
            def altered(url):return payload if '/jobs?' in url else read(url)
            client.read=altered
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)

    def test_main_change_during_scan_refuses_before_mutation(self):
        for head in (None, [], {'object':None}, {'object':[]}):
            client=Client();read=client.read
            client.read=lambda url: head if url=='/git/ref/heads/main' else read(url)
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)
        client=Client();call=client.call
        def changed(*args,**kwargs):
            value=call(*args,**kwargs);client.head='b'*40;return value
        client.call=changed
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_closed_foreign_modified_locked_pr_duplicate_and_wrong_identity_refuse(self):
        value=results.build_report('bichon','2.4.6','a'*40)
        doc=p.document('bichon','2.4.6','a'*40,'123',value['status'],value['issue_proposal']['fingerprint'])
        for key,val in [('state','closed'),('locked',True),('user',{'id':1}),('body',doc['body']+'fixture'),
                        ('pull_request',{}),('html_url','https://fixture.example')]:
            client=Client();client.rows=[issue(doc)];client.rows[0][key]=val
            with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)
        client=Client();client.rows=[issue(doc),issue(doc,2)]
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_recognizable_marker_with_renamed_title_refuses(self):
        client=Client();p.publish(client,ENV,'bichon','2.4.6',NOW);client.writes=[]
        client.rows[0]['title']='fixture-renamed'
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_changed_fingerprint_and_status_update_but_unchanged_does_not_patch(self):
        client=Client();p.publish(client,ENV,'bichon','2.4.6',NOW);client.writes=[]
        current=results.build_report('bichon','2.4.6','a'*40,results.expected('bichon','2.4.6'))
        client.rows[0].update(p.document('bichon','2.4.6','a'*40,'122','evidence_incomplete',current['issue_proposal']['fingerprint']))
        self.assertEqual(p.publish(client,ENV,'bichon','2.4.6',NOW)['action'],'updated')
        self.assertEqual(client.writes[0][0],'PATCH')

    def test_issue_readback_and_incomplete_scan_refuse(self):
        client=Client();client.corrupt=True
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertEqual(len(client.writes),1)
        client=Client();client.pages=[[{'number':100*page+i+1,'body':None} for i in range(100)] for page in range(20)]
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_paginated_issue_recovery_and_duplicate_inventory(self):
        client=Client();p.publish(client,ENV,'bichon','2.4.6',NOW);client.writes=[]
        unrelated=[{'number':i+10,'body':None} for i in range(100)]
        client.pages=[unrelated,copy.deepcopy(client.rows)]
        self.assertEqual(p.publish(client,ENV,'bichon','2.4.6',NOW)['action'],'unchanged')
        self.assertFalse(client.writes)
        client.pages=[unrelated,unrelated]
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_human_edit_after_scan_refuses_before_patch(self):
        client=Client();p.publish(client,ENV,'bichon','2.4.6',NOW);client.writes=[]
        client.job['conclusion']='failure';read=client.read;reads=[]
        def changed(url):
            value=read(url)
            if '/attempts/' in url:
                reads.append(url)
                if len(reads)==2:client.rows[0]['body']+='fixture-edited'
            return value
        client.read=changed
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_transport_is_fixed_route_and_read_only_role_refuses(self):
        client=p.Client('fixture-token')
        for url in ['/issues/1','/actions/runs/1/logs','https://fixture.example','/actions/runs/1/attempts/2/jobs?per_page=100']:
            with self.assertRaises(ValueError):client.read(url)
        for method in ('POST','PATCH'):
            with self.assertRaises(ValueError):client.call(method,1 if method=='PATCH' else None,{'title':'fixture','body':'fixture'})
        with self.assertRaises(ValueError):p.publish(client,ENV,'bichon','2.4.6',NOW)

    def test_context_opt_in_checkout_and_owner_guards(self):
        event={'repository':{'id':1451770492,'private':False,'full_name':'Kuncarlos91/MailBurrow','owner':{'id':42720570}},
               'sender':{'id':42720570},'inputs':{'mode':'2.4.6','publish':True}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'event.json';env={**ENV,'GITHUB_EVENT_PATH':str(path)}
            path.write_text(json.dumps(event))
            def run(args,**kwargs):return type('Result',(),{'stdout':'a'*40 if 'rev-parse' in args else ''})()
            with patch.object(p.subprocess,'run',side_effect=run):
                self.assertEqual(p.checked_context(env,'bichon'),'2.4.6')
                for change in [{'publish':False},{'publish':'yes'},{'publish':1},{'mode':'latest'},{'extra':'fixture'}]:
                    changed=copy.deepcopy(event);changed['inputs'].update(change);path.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):p.checked_context(env,'bichon')
                path.write_text(json.dumps(event))
                with self.assertRaises(ValueError):p.checked_context({**env,'GITHUB_ACTOR_ID':'1'},'bichon')
            with patch.object(p.subprocess,'run',return_value=type('Result',(),{'stdout':'b'*40})()):
                with self.assertRaises(ValueError):p.checked_context(env,'bichon')

    def test_workflow_separates_writer_from_upstream_and_refuses_grant_drift(self):
        from compatibility import bichon_workflow,mail_archiver_workflow,open_archiver_workflow
        for host in (bichon_workflow,mail_archiver_workflow,open_archiver_workflow):
            from compatibility import entrypoints as e
            policy=e.test_policy();jobs=policy['jobs']
            self.assertFalse(policy['on']['workflow_dispatch']['inputs']['publish']['default'])
            self.assertEqual(jobs['comparison']['permissions'],{'contents':'read'})
            self.assertNotIn('GITHUB_TOKEN',str(jobs['comparison']))
            self.assertEqual(jobs['report']['permissions'],{'contents':'read','actions':'read','issues':'write'})
            self.assertNotIn('flutter',str(jobs['report']).lower());self.assertNotIn('docker',str(jobs['report']).lower())
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);directory=root/'.github/workflows';directory.mkdir(parents=True)
                for source in (p.m.ROOT/'.github/workflows').glob('backend-compatibility-*'):
                    (directory/source.name).write_bytes(source.read_bytes())
                policy['jobs']['report']['permissions']['contents']='write'
                (directory/e.TEST).write_text(json.dumps(policy))
                with self.assertRaises(ValueError):workflow.check_policy(root)

    def test_cli_redacts_failure_values(self):
        with patch.object(p,'checked_context',side_effect=ValueError('fixture-sensitive')),contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(p.main(['--backend','bichon']),1)
        self.assertNotIn('fixture-sensitive',err.getvalue())

if __name__=='__main__':unittest.main()
