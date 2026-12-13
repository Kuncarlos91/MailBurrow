"""Fictional GitHub objects; no repository mutation or workflow dispatch."""
import base64
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from compatibility import matrix_drafts as d, sampled_publication as p, report, state, workflow
from test_sampled_publication import Client as SampleClient, ENV, NOW, PAIRS


def sha(value):return hashlib.sha1(str(value).encode(),usedforsecurity=False).hexdigest()


class Client(SampleClient):
    def __init__(self,backend='bichon',passed=True):
        super().__init__(backend,passed)
        self.matrices={'a'*40:copy.deepcopy(d.EMPTY)};self.blobs={};self.trees={};self.refs={};self.prs=[]
        self.commits={'a'*40:{'sha':'a'*40,'tree':{'sha':'b'*40}}};self.pages=None;self.bad_diff=False;self.bad_readback=False

    def call(self,method,suffix,payload=None):
        if method=='GET':
            if '/contents/' in suffix:
                source=suffix.split('ref=')[1];raw=d.encoded(self.matrices[source])
                return {'type':'file','path':d.PATH,'encoding':'base64','size':len(raw),'sha':state.blob_sha(raw),'content':base64.b64encode(raw).decode()}
            if '/git/ref/' in suffix:
                name=suffix.split('/heads/')[1]
                if name not in self.refs:raise p.discover.DiscoveryError('source_unavailable',404)
                return {'ref':'refs/heads/'+name,'object':{'type':'commit','sha':self.refs[name]}}
            if '/git/commits/' in suffix:return copy.deepcopy(self.commits[suffix.rsplit('/',1)[1]])
            if '/compare/' in suffix:
                source,head=suffix.split('/compare/')[1].split('...')
                return {'status':'ahead','ahead_by':1,'behind_by':0,'base_commit':{'sha':source},
                        'files':[{'filename':'fixture.txt' if self.bad_diff else d.PATH,'status':'modified','sha':state.blob_sha(d.encoded(self.matrices[head]))}]}
            if '?' in suffix:
                page=int(suffix.rsplit('=',1)[1]);return copy.deepcopy(self.pages[page-1] if self.pages else self.prs)
            row=copy.deepcopy(next(row for row in self.prs if row['number']==int(suffix.rsplit('/',1)[1])))
            if self.bad_readback:row['draft']=False
            return row
        self.writes.append((method,suffix,copy.deepcopy(payload)))
        if suffix=='/git/blobs':
            raw=base64.b64decode(payload['content']);identity=state.blob_sha(raw);self.blobs[identity]=raw;return {'sha':identity}
        if suffix=='/git/trees':
            identity=sha(payload);self.trees[identity]=json.loads(self.blobs[payload['tree'][0]['sha']]);return {'sha':identity}
        if suffix=='/git/commits':
            identity=sha(payload);self.commits[identity]={'sha':identity,'message':payload['message'],'tree':{'sha':payload['tree']},'parents':[{'sha':v} for v in payload['parents']]}
            self.matrices[identity]=self.trees[payload['tree']];return {'sha':identity}
        if suffix=='/git/refs':self.refs[payload['ref'].removeprefix('refs/heads/')]=payload['sha'];return {}
        if suffix=='/pulls':
            number=len(self.prs)+1;repo={'id':state.REPOSITORY_ID,'full_name':state.REPOSITORY}
            row={**payload,'number':number,'id':number+10,'state':'open','locked':False,'merged_at':None,'auto_merge':None,
                 'html_url':f'https://github.com/{state.REPOSITORY}/pull/{number}','user':copy.deepcopy(report.BOT),
                 'base':{'ref':'main','repo':repo},'head':{'ref':payload['head'],'sha':self.refs[payload['head']],'repo':repo}}
            self.prs.append(row);return copy.deepcopy(row)
        raise AssertionError('Unexpected fixture route')


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.out=contextlib.redirect_stdout(io.StringIO());self.out.__enter__();self.addCleanup(self.out.__exit__,None,None,None)

    def test_all_backends_and_controls_create_single_file_draft_and_recover_get_only(self):
        for backend,mode in PAIRS:
            for mode in (mode,'baseline-control'):
                client=Client(backend)
                self.assertEqual(d.publish(client,ENV,backend,mode,NOW),{'action':'created','pr_number':1})
                self.assertEqual([row[1] for row in client.writes],['/git/blobs','/git/trees','/git/commits','/git/refs','/pulls'])
                self.assertEqual(client.writes[1][2]['tree'][0]['path'],d.PATH)
                self.assertTrue(client.writes[-1][2]['draft']);self.assertFalse(client.writes[-1][2]['maintainer_can_modify'])
                self.assertEqual(d.publish(client,ENV,backend,mode,NOW),{'action':'unchanged','pr_number':1})
                self.assertEqual(len(client.writes),5)
                matrix=client.matrices[next(iter(client.refs.values()))]
                self.assertFalse(matrix['support_change']);self.assertEqual(matrix['entries'][0]['compatibility'],'untested')
                self.assertEqual(matrix['entries'][0]['status'],'review_required')
                self.assertEqual(len(matrix['entries'][0]['phases']),2)

    def test_failed_or_stale_execution_cannot_create_any_git_objects(self):
        client=Client(passed=False)
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)
        client=Client();client.head='b'*40
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_all_eight_modes_fit_and_cross_candidate_receipts_are_refused(self):
        entries = [d.entry(backend, choice, 'a'*40, '123')
                   for backend, mode in PAIRS for choice in (mode, 'baseline-control')]
        entries.extend(d.entry('bichon', version, 'a'*40, '123') for version in ('2.4.8', '2.4.9'))
        entries.sort(key=lambda row: (row['backend_id'], row['mode']))
        self.assertEqual(len(d.validate({**d.EMPTY, 'entries': entries})['entries']), 8)
        self.assertEqual(len({item['fingerprint'] for item in entries}), 8)
        receipt = d.results.expected('bichon', '2.4.8')
        with self.assertRaises(ValueError):
            d.results.build_report('bichon', '2.4.9', 'a'*40, receipt)
        with self.assertRaises(ValueError):
            d.validate({**d.EMPTY, 'entries': entries + entries[:1]})

    def test_existing_record_is_noop_without_rewriting_evidence(self):
        client=Client();row=d.entry('bichon','2.4.6','a'*40,'122');client.matrices['a'*40]=d.updated(d.EMPTY,row)
        self.assertEqual(d.publish(client,ENV,'bichon','2.4.6',NOW),{'action':'already_recorded','pr_number':None})
        self.assertFalse(client.writes);self.assertEqual(client.matrices['a'*40]['entries'][0]['run_id'],'122')

    def test_updates_only_selected_row_preserving_other_reviewed_entries(self):
        a=d.entry('bichon','2.4.6','a'*40,'123');b=d.entry('open-archiver','0.7.0','a'*40,'123')
        old=d.updated(d.EMPTY,b);new=d.updated(old,a)
        self.assertEqual(next(r for r in new['entries'] if r['backend_id']=='open-archiver'),b)
        self.assertEqual(old['entries'],[b])

    def test_matrix_schema_types_support_unknown_fields_counts_and_duplicates_refuse(self):
        d.validate(json.loads((d.m.ROOT/d.PATH).read_text()))
        matrix=d.updated(d.EMPTY,d.entry('bichon','2.4.6','a'*40,'123'))
        for key,value in [('support_change',True),('schema_version',True),('extra','fixture'),('scope','supported')]:
            with self.assertRaises(ValueError):d.validate({**matrix,key:value})
        for change in ('compatibility','counts','duplicate','extra','phase_type'):
            bad=copy.deepcopy(matrix)
            if change=='compatibility':bad['entries'][0]['compatibility']='host_compatible'
            elif change=='counts':bad['entries'][0]['phases'][0]['live_groups']=100
            elif change=='duplicate':bad['entries']*=2
            elif change=='phase_type':bad['entries'][0]['phases'][0]['authorization_probes']=True
            else:bad['entries'][0]['extra']='fixture'
            with self.assertRaises(ValueError):d.validate(bad)

    def existing(self):
        client=Client();d.publish(client,ENV,'bichon','2.4.6',NOW);client.writes=[];return client

    def test_ready_merged_closed_auto_merge_foreign_modified_and_fork_proposals_refuse(self):
        for key,value in [('draft',False),('state','closed'),('auto_merge',{}),('merged_at',NOW),('locked',True),('user',{'id':1}),('body','fixture-edited')]:
            client=self.existing();client.prs[0][key]=value
            with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)
        client=self.existing();client.prs[0]['state']='closed';client.prs[0]['body']='fixture-damaged'
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)
        client=self.existing();old=d.entry('bichon','2.4.6','a'*40,'122');old['fingerprint']='sha256:'+'0'*64
        client.prs[0].update(d.text(old));client.prs[0]['state']='closed';client.prs[0]['head']['ref']=d.branch(old['fingerprint'])
        self.assertEqual(d.publish(client,ENV,'bichon','2.4.6',NOW)['action'],'created')
        for name in ('base','head'):
            client=self.existing();client.prs[0][name]['repo']={'id':1}
            with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)

    def test_wrong_branch_parent_diff_and_content_refuse_without_overwrite(self):
        for change in ('head','parent','diff','content'):
            client=self.existing();head=next(iter(client.refs.values()))
            if change=='head':client.prs[0]['head']['ref']='main'
            elif change=='parent':client.commits[head]['parents']=[{'sha':'c'*40}]
            elif change=='diff':client.bad_diff=True
            else:client.matrices[head]['entries'][0]['run_id']='124'
            with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(client.writes)

    def test_branch_created_before_pr_can_be_recovered_but_never_force_updated(self):
        client=self.existing();client.prs=[]
        self.assertEqual(d.publish(client,ENV,'bichon','2.4.6',NOW)['action'],'created')
        self.assertEqual([row[1] for row in client.writes],['/pulls'])
        client=self.existing();client.prs=[];head=next(iter(client.refs.values()));client.matrices[head]['support_change']=True
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_duplicate_prs_and_incomplete_pagination_refuse_before_writes(self):
        client=self.existing();second=copy.deepcopy(client.prs[0]);second['number']=2;second['id']=12;second['html_url']='https://github.com/Kuncarlos91/MailBurrow/pull/2';client.prs.append(second)
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)
        client=Client();client.pages=[[{'number':d.PR_PAGE_SIZE*page+i+1,'body':None} for i in range(d.PR_PAGE_SIZE)] for page in range(d.MAX_PR_PAGES)]
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_changed_fingerprint_active_draft_requires_reconciliation(self):
        client=self.existing();body=client.prs[0]['body'];current=d.entry('bichon','2.4.6','a'*40,'123')['fingerprint']
        client.prs[0]['body']=body.replace(current,'sha256:'+'0'*64)
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)

    def test_other_backend_open_draft_does_not_block_independent_key(self):
        client=self.existing();client.run['path']='.github/workflows/backend-compatibility-open-archiver.yml'
        self.assertEqual(d.publish(client,ENV,'open-archiver','0.7.0',NOW)['action'],'created')
        self.assertEqual(len(client.prs),2)

    def test_readback_failure_is_reported_after_write_without_retry(self):
        client=Client();client.bad_readback=True
        with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertEqual(sum(row[1]=='/pulls' for row in client.writes),1)

    def test_transport_cannot_patch_delete_merge_write_inventory_or_use_foreign_refs(self):
        client=d.Client('fixture-token',writer=True)
        for method,path,payload in [('PATCH','/git/refs/heads/main',{}),('DELETE','/git/refs/heads/fixture',None),
                                    ('POST','/pulls/1/merge',{}),('POST','/issues',{}),('GET','/contents/fixture?ref='+'a'*40,None)]:
            with self.assertRaises(ValueError):client.call(method,path,payload)
        tree={'base_tree':'a'*40,'tree':[{'path':'config/backend-compatibility.json','mode':'100644','type':'blob','sha':'b'*40}]}
        with self.assertRaises(ValueError):client.call('POST','/git/trees',tree)
        for change in ({'draft':False},{'base':'fixture'},{'head':'main'}):
            payload={**d.text(d.entry('bichon','2.4.6','a'*40,'123')),'head':'compatibility-review/'+'a'*64,'base':'main','draft':True,'maintainer_can_modify':False,**change}
            with self.assertRaises(ValueError):client.call('POST','/pulls',payload)
        with self.assertRaises(ValueError):d.Client().call('POST','/git/blobs',{})

    def test_policy_default_off_separate_grants_and_parser(self):
        from compatibility import bichon_workflow,mail_archiver_workflow,open_archiver_workflow
        for host in (bichon_workflow,mail_archiver_workflow,open_archiver_workflow):
            policy=host.expected_workflow();self.assertFalse(policy['on']['workflow_dispatch']['inputs']['draft_matrix']['default'])
            self.assertEqual(policy['jobs']['matrix']['permissions'],{'contents':'write','actions':'read','pull-requests':'write'})
            self.assertEqual(policy['jobs']['comparison']['permissions'],{'contents':'read'})
            self.assertNotIn('GITHUB_TOKEN',str(policy['jobs']['comparison']))
            self.assertNotIn('issues',policy['jobs']['matrix']['permissions'])
            for choice in (False,True,'false','true'):
                self.assertEqual(p.inputs({'inputs':{'mode':host.MODES[0],'draft_matrix':choice}},host.MODES),(host.MODES[0],False))
            for choice in (1,None,[], 'yes'):
                with self.assertRaises(ValueError):p.inputs({'inputs':{'mode':host.MODES[0],'draft_matrix':choice}},host.MODES)

    def test_realistic_pr_objects_fit_small_pages_without_relaxing_decoder_limits(self):
        rows=[{'number':n+1,'body':None,'fixture_metadata':{f'fixture_field_{i}':'fixture' for i in range(250)}} for n in range(100)]
        with self.assertRaises(ValueError):d.m.decode_json(json.dumps(rows).encode())
        for row in rows:row['body']='fixture '*3000
        oversized=json.dumps(rows).encode()
        self.assertGreater(len(oversized),d.m.MAX_BYTES)
        with self.assertRaises(ValueError):d.m.decode_json(oversized)
        client=d.Client();routes=[]
        def response(method,path,payload=None):
            self.assertEqual(method,'GET');self.assertIsNone(payload)
            self.assertIn('per_page=20',path);routes.append(path)
            page=int(path.rsplit('=',1)[1]);start=(page-1)*d.PR_PAGE_SIZE
            return d.m.decode_json(json.dumps(rows[start:start+d.PR_PAGE_SIZE]).encode())
        with patch.object(client,'_request',side_effect=response):
            self.assertIsNone(d.find(client,d.entry('bichon','2.4.6','a'*40,'123')))
        self.assertEqual(len(routes),6)
        with self.assertRaises(ValueError):client.call('GET','/pulls?state=all&per_page=100&page=1')
        with self.assertRaises(ValueError):client.call('GET','/pulls?state=all&per_page=20&page=41')

    def test_matrix_only_context_requires_its_own_opt_in(self):
        event={'repository':{'id':1451770492,'private':False,'full_name':'Kuncarlos91/MailBurrow','owner':{'id':42720570}},
               'sender':{'id':42720570},'inputs':{'mode':'2.4.6','draft_matrix':True,'publish':False}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'event.json';env={**ENV,'GITHUB_EVENT_PATH':str(path)};path.write_text(json.dumps(event))
            def run(args,**kwargs):return type('Result',(),{'stdout':'a'*40 if 'rev-parse' in args else ''})()
            with patch.object(p.subprocess,'run',side_effect=run):
                self.assertEqual(p.checked_context(env,'bichon',opt_in='draft_matrix'),'2.4.6')
                with self.assertRaises(ValueError):p.checked_context(env,'bichon')
                event['inputs']['draft_matrix']=False;event['inputs']['publish']=True;path.write_text(json.dumps(event))
                with self.assertRaises(ValueError):p.checked_context(env,'bichon',opt_in='draft_matrix')

    def test_generated_payloads_pass_real_transport_and_corrupt_blob_identity_refuses(self):
        client=self.existing();calls=Client();d.publish(calls,ENV,'bichon','2.4.6',NOW)
        transport=d.Client('fixture-token',writer=True)
        with patch.object(transport,'_request',return_value={}):
            for method,path,payload in calls.writes:transport.call(method,path,payload)
        real=client.call
        def corrupt(method,path,payload=None):
            value=real(method,path,payload)
            if '/contents/' in path:value['sha']='0'*40
            return value
        client.call=corrupt
        with self.assertRaises(ValueError):d.matrix_at(client,'a'*40)

    def test_source_or_branch_races_prevent_pr_creation(self):
        for change in ('source','branch'):
            client=Client();real=client.call;scans=[]
            def changed(method,path,payload=None):
                value=real(method,path,payload)
                if change=='source' and method=='POST' and path=='/git/commits':client.head='c'*40
                if change=='branch' and method=='GET' and '/pulls?' in path:
                    scans.append(path)
                    if len(scans)==2:
                        name=next(iter(client.refs));client.refs[name]='c'*40
                return value
            client.call=changed
            with self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
            self.assertFalse(any(row[1]=='/pulls' for row in client.writes))

    def test_privacy_guard_precedes_remote_mutations_and_cli_redacts(self):
        client=Client()
        with patch.object(d.check_pr_text,'main',return_value=1),self.assertRaises(ValueError):d.publish(client,ENV,'bichon','2.4.6',NOW)
        self.assertFalse(client.writes)
        with patch.object(p,'checked_context',side_effect=ValueError('fixture-sensitive')),contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(d.main(['--backend','bichon']),1)
        self.assertNotIn('fixture-sensitive',err.getvalue())
        with patch.object(p,'checked_context',side_effect=d.discover.DiscoveryError('malformed_response')),contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(d.main(['--backend','bichon']),1)
        self.assertIn('(malformed_response)',err.getvalue())

if __name__=='__main__':unittest.main()
