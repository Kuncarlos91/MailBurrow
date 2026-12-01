"""Synthetic history and Git APIs; no workflow, issue or remote state is mutated."""
import contextlib
import copy
from datetime import datetime,timezone
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compatibility import advisories,advisory_history as history,discover,monitor,state,validate as metadata,workflow
from test_backend_durable_state import FakeGit,ENV,NOW,LATER
from test_backend_monitor import AdvisoryPages,Workflows,advisory

ROOT=Path(__file__).resolve().parents[1]
T3='2026-12-01T01:02:00Z'
T4='2026-12-01T01:03:00Z'


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.manifest=metadata.load_json(ROOT/'config/backend-compatibility.json')
        self.git=FakeGit();self.store=history.AdvisoryStore(self.git,self.manifest)
        self.empty=history.initial(self.manifest)

    def polls(self,selected=None,rows=True,now=NOW,error=None):
        result=[]
        for backend in self.manifest['backends']:
            if selected and backend['id'] not in selected:continue
            raw=advisory(backend['repository'])
            result.append({'backend_id':backend['id'],'origin':'github','poll_complete':error is None,'error_code':error,'advisories':[advisories.normalize(raw,backend['repository'],now)] if rows and error is None else []})
        return result

    def proposal(self,polls=None,selected=None,now=NOW,env=None):
        selected=selected or list(metadata.BACKENDS)
        return history.make_proposal(self.store.read(),polls if polls is not None else self.polls(selected,now=now),self.manifest,env or ENV,selected,now)

    def first(self,rows=True):
        self.store.publish(self.proposal(self.polls(rows=rows)),ENV,NOW)
        return self.store.read()['state']

    def test_missing_branch_has_all_three_empty_sources_and_never_uses_discovery_seed(self):
        snapshot=self.store.read();self.assertIsNone(snapshot['head']);self.assertEqual(snapshot['state'],self.empty)
        self.assertTrue(all('advisories' in row and 'candidates' not in row for row in snapshot['state']['sources']))
        self.assertTrue(all(method=='GET' for method,_,_ in self.git.calls))

    def test_first_and_repeat_save_keep_distinct_observations_and_one_file_parent_chain(self):
        before=self.first();old_head=self.git.head
        env={**ENV,'GITHUB_RUN_ID':'124'}
        self.store.publish(self.proposal(now=LATER,env=env),env,LATER)
        after=self.store.read()['state']
        self.assertEqual(after['generation'],2);self.assertEqual(self.git.commits[self.git.head]['parents'],[old_head])
        tree=self.git.trees[self.git.commits[self.git.head]['tree']['sha']]['tree']
        self.assertEqual([(row['path'],row['mode']) for row in tree],[(history.STATE_PATH,'100644')])
        self.assertEqual(history.compare(before,after,list(metadata.BACKENDS)),[{'backend_id':name,'new':0,'changed':0,'withdrawn':0,'reappeared':0,'no_longer_listed':0,'retained_review_required':1} for name in metadata.BACKENDS])
        for row in after['sources']:
            value=row['advisories'][0];self.assertEqual(value['first_seen'],NOW);self.assertEqual(value['last_seen'],LATER)
            self.assertEqual(len(value['observations']),1);self.assertEqual(value['presence'],[{'at':NOW,'listed':True}])

    def test_changed_and_withdrawn_metadata_append_without_erasing_prior_observation(self):
        before=self.first();polls=self.polls(['bichon'],now=LATER)
        raw=advisory();raw.update(description='Changed synthetic prose',updated_at=LATER,withdrawn_at=LATER)
        polls[0]['advisories']=[advisories.normalize(raw,'rustmailer/bichon',LATER)]
        after=history.advance(before,polls,self.manifest,['bichon'],LATER)
        value=after['sources'][2]['advisories'][0]
        self.assertEqual(value['observations'][0],before['sources'][2]['advisories'][0]['observations'][0])
        self.assertEqual(len(value['observations']),2)
        change=history.compare(before,after,['bichon'])[0]
        self.assertEqual((change['changed'],change['withdrawn']),(1,1))
        self.assertTrue(all(item['metadata']['assessment']=='review_required' for item in value['observations']))

    def test_absence_and_reappearance_keep_metadata_and_presence_history_without_resolution(self):
        before=self.first()
        absent=history.advance(before,self.polls(['bichon'],rows=False,now=LATER),self.manifest,['bichon'],LATER)
        again=history.advance(absent,self.polls(['bichon'],rows=False,now=T3),self.manifest,['bichon'],T3)
        restored=history.advance(again,self.polls(['bichon'],now=T4),self.manifest,['bichon'],T4)
        entry=restored['sources'][2]['advisories'][0]
        self.assertEqual(entry['presence'],[{'at':NOW,'listed':True},{'at':LATER,'listed':False},{'at':T4,'listed':True}])
        self.assertEqual(len(entry['observations']),1);self.assertEqual(entry['first_seen'],NOW)
        self.assertEqual(history.compare(before,absent,['bichon'])[0]['no_longer_listed'],1)
        self.assertEqual(history.compare(again,restored,['bichon'])[0]['reappeared'],1)
        self.assertEqual(absent['sources'][2]['advisories'][0]['last_seen'],NOW)

    def test_failed_poll_preserves_success_observations_and_presence_and_can_be_saved(self):
        before=self.first();polls=self.polls(['bichon'],now=LATER,error='rate_limited')
        self.store.publish(self.proposal(polls,['bichon'],LATER),ENV,LATER)
        after=self.store.read()['state'];previous=before['sources'][2];current=after['sources'][2]
        self.assertEqual(current['advisories'],previous['advisories']);self.assertEqual(current['last_success'],previous['last_success'])
        self.assertEqual(current['last_error'],{'at':LATER,'code':'rate_limited'})
        self.assertEqual(after['sources'][:2],before['sources'][:2])
        self.assertEqual(history.compare(before,after,['bichon'])[0]['changed'],0)

    def test_failed_initial_poll_and_later_success_never_manufacture_advisories(self):
        polls=self.polls(['bichon'],now=NOW,error='source_unavailable')
        failed=history.advance(self.empty,polls,self.manifest,['bichon'],NOW)
        self.assertIsNone(failed['sources'][2]['last_success']);self.assertEqual(failed['sources'][2]['advisories'],[])
        after=history.advance(failed,self.polls(['bichon'],rows=False,now=LATER),self.manifest,['bichon'],LATER)
        self.assertIsNone(after['sources'][2]['last_error']);self.assertEqual(after['sources'][2]['last_success'],{'at':LATER,'origin':'github'})

    def test_capacity_limits_never_prune_old_advisories_observations_or_presence(self):
        before=self.first()
        cases=[('MAX_TRACKED',0,self.empty,self.polls()),('MAX_OBSERVATIONS',1,before,self.polls(['bichon'],now=LATER)),('MAX_PRESENCE',1,before,self.polls(['bichon'],rows=False,now=LATER))]
        cases[1][3][0]['advisories'][0]['metadata_digest']='sha256:'+'b'*64
        for name,limit,old,polls in cases:
            selected=[row['backend_id'] for row in polls]
            with patch.object(history,name,limit),self.assertRaisesRegex(state.StateError,'state_capacity'):history.advance(old,polls,self.manifest,selected,LATER)
        with patch.object(state,'MAX_STATE_BYTES',1),self.assertRaisesRegex(state.StateError,'state_capacity'):history.encoded(before,self.manifest)

    def test_closed_schema_rejects_raw_fields_bad_fingerprints_clocks_and_assessment(self):
        original=self.first()
        for kind in ('extra','hash','clock','resolved','duplicate','presence'):
            value=copy.deepcopy(original);entry=value['sources'][2]['advisories'][0]
            if kind=='extra':entry['private_endpoint']='synthetic'
            elif kind=='hash':entry['current_fingerprint']='sha256:'+'b'*64
            elif kind=='clock':entry['last_seen']='2025-01-01T00:00:00Z'
            elif kind=='resolved':entry['observations'][0]['metadata']['assessment']='resolved'
            elif kind=='duplicate':value['sources'][2]['advisories'].append(copy.deepcopy(entry))
            else:entry['presence'].append({'at':NOW,'listed':True})
            with self.subTest(kind=kind),self.assertRaises((state.StateError,metadata.ValidationError)):history.validate(value,self.manifest)

    def test_wrong_selection_incomplete_polls_and_fixture_proposals_are_rejected(self):
        for kind in ('selection','duplicate','partial','fixture','extra'):
            polls=self.polls(['bichon'])
            if kind=='selection':polls[0]['backend_id']='mail-archiver'
            elif kind=='duplicate':polls.append(copy.deepcopy(polls[0]))
            elif kind=='partial':polls[0].update(poll_complete=False,error_code='rate_limited')
            elif kind=='fixture':polls[0]['origin']='fixture'
            else:polls[0]['synthetic_raw']='do not store'
            with self.subTest(kind=kind),self.assertRaises((state.StateError,metadata.ValidationError)):self.proposal(polls,['bichon'])
        self.assertTrue(all(method=='GET' for method,_,_ in self.git.calls))

    def test_same_run_source_inventory_clock_and_head_are_bound_before_writes(self):
        proposal=self.proposal()
        for key,value in (('kind','release_history'),('repository','example/synthetic'),('run_id','999'),('run_attempt','2'),('source_sha','b'*40),('manifest_digest','sha256:'+'b'*64),('expected_state_digest','sha256:'+'b'*64),('extra','synthetic')):
            with self.subTest(key=key),self.assertRaises((state.StateError,metadata.ValidationError)):self.store.publish({**proposal,key:value},ENV,NOW)
        for now in ('2026-12-01T00:59:59Z','2026-12-01T01:15:01Z'):
            with self.assertRaises(state.StateError):self.store.publish(proposal,ENV,now)
        self.git.main='b'*40
        with self.assertRaisesRegex(state.StateError,'state_source_changed'):self.store.publish(proposal,ENV,NOW)
        self.assertTrue(all(method=='GET' for method,_,_ in self.git.calls))

    def test_replay_and_concurrent_forward_update_are_refused_without_force(self):
        old=self.proposal();self.store.publish(old,ENV,NOW)
        with self.assertRaisesRegex(state.StateError,'state_conflict'):self.store.publish(old,ENV,NOW)
        proposal=self.proposal(now=LATER);self.git.before_ref_write=lambda git:setattr(git,'head','d'*40)
        with self.assertRaisesRegex(state.StateError,'state_conflict'):self.store.publish(proposal,ENV,LATER)
        self.assertEqual(self.git.head,'d'*40)
        self.assertTrue(all(payload['force'] is False for method,_,payload in self.git.calls if method=='PATCH'))

    def test_unexpected_tree_and_wrong_repository_are_never_replaced_by_empty_history(self):
        self.first();tree=self.git.trees[self.git.commits[self.git.head]['tree']['sha']]
        tree['tree'][0]['path']=state.STATE_PATH
        with self.assertRaises(state.StateError):self.store.read()
        self.git.repo['private']=True
        with self.assertRaisesRegex(state.StateError,'state_public_repository_required'):self.store.read()

    def test_clients_and_stores_cannot_cross_the_two_fixed_data_targets(self):
        original=state.StateClient(writer=True);advisory_client=history.AdvisoryStateClient(writer=True)
        with self.assertRaises(state.StateError):history.AdvisoryStore(original,self.manifest)
        with self.assertRaises(state.StateError):state.StateStore(advisory_client,self.manifest)
        for client,other in ((original,history.BRANCH),(advisory_client,state.BRANCH)):
            with self.assertRaises(state.StateError):client.call('GET','/git/ref/heads/'+other)
            with self.assertRaises(state.StateError):client.call('PATCH','/git/refs/heads/'+other,{'sha':'a'*40,'force':False})
        with self.assertRaises(state.StateError):advisory_client.call('POST','/git/trees',{'tree':[{'path':state.STATE_PATH,'mode':'100644','type':'blob','sha':'a'*40}]})
        with self.assertRaisesRegex(state.StateError,'state_read_only'):history.AdvisoryStateClient().call('POST','/git/blobs',{'encoding':'base64','content':'e30='})

    def test_retained_missing_advisory_still_requires_attention_when_live_feed_is_empty(self):
        old=self.first();fixture=metadata.load_json(ROOT/'test/fixtures/compatibility/releases.json')
        source=discover.FixtureSource(fixture);source.origin='github'
        discovery_snapshot={'head':'d'*40,'state':discover.poll(self.manifest,discover.initial_state(self.manifest),source,NOW)}
        result=monitor.inspect(discovery_snapshot,self.manifest,AdvisoryPages(),Workflows(),LATER,['bichon'],{'head':self.git.head,'state':old})
        self.assertIn('retained_advisory_review_required',result['reasons'])
        self.assertEqual(result['advisories'][0]['advisories'],[])
        self.assertEqual(result['advisory_history']['changes'][0]['no_longer_listed'],1)
        self.assertEqual(result['health_proposal']['action'],'create_or_update')

    def test_empty_history_signal_ignores_normal_clock_and_generation_changes(self):
        first=history.advance(self.empty,self.polls(rows=False),self.manifest,list(metadata.BACKENDS),NOW)
        second=history.advance(first,self.polls(rows=False,now=LATER),self.manifest,list(metadata.BACKENDS),LATER)
        self.assertEqual(history.signals(first,list(metadata.BACKENDS)),history.signals(second,list(metadata.BACKENDS)))

    def test_monitor_default_off_and_only_separate_writer_has_contents_write(self):
        policy=monitor.expected_workflow();inputs=policy['on']['workflow_dispatch']['inputs']
        self.assertFalse(inputs['persist_advisories']['default'])
        self.assertEqual(policy['jobs']['inspect']['permissions'],{'contents':'read','actions':'read'})
        writer=policy['jobs']['persist'];self.assertEqual(writer['permissions'],{'contents':'write'})
        self.assertEqual(writer['needs'],'inspect');self.assertIn('inputs.persist_advisories == true',writer['if'])
        self.assertIn("needs.inspect.result == 'failure'",writer['if']);self.assertIn(workflow.GUARD,writer['if'])
        self.assertEqual(set(policy['on']),{'workflow_dispatch'});self.assertNotIn('issues',writer['permissions'])

    def test_reader_transfer_then_writer_recomputes_one_history_state_without_discovery_writes(self):
        discovery_git=FakeGit();fixture=metadata.load_json(ROOT/'test/fixtures/compatibility/releases.json')
        source=discover.FixtureSource(fixture);source.origin='github'
        after=discover.poll(self.manifest,discover.initial_state(self.manifest),source,NOW)
        discovery_git_store=state.StateStore(discovery_git,self.manifest)
        discovery_git_store.publish(state.make_proposal(discovery_git_store.read(),after,self.manifest,ENV,list(metadata.BACKENDS),NOW),ENV,NOW)
        discovery_head=discovery_git.head
        event={'repository':{'id':state.REPOSITORY_ID,'private':False,'full_name':state.REPOSITORY,'owner':{'id':state.OWNER_ID}},'sender':{'id':state.OWNER_ID},'inputs':{'backend':'all','persist_advisories':'true'}}
        with tempfile.TemporaryDirectory() as directory:
            event_path,output,summary=[Path(directory)/name for name in ('event.json','output.txt','summary.md')]
            event_path.write_text(json.dumps(event));env={**ENV,'GITHUB_EVENT_PATH':str(event_path),'GITHUB_OUTPUT':str(output),'GITHUB_STEP_SUMMARY':str(summary),'GITHUB_TOKEN':'synthetic-sensitive-token'}
            with patch.object(workflow.subprocess,'run',return_value=SimpleNamespace(stdout=ENV['GITHUB_SHA'])),patch.object(monitor.durable,'StateClient',return_value=discovery_git),patch.object(monitor.history,'AdvisoryStateClient',return_value=self.git),patch.object(monitor.advisories,'GitHubAdvisories',return_value=AdvisoryPages()),patch.object(monitor,'WorkflowSource',return_value=Workflows()),patch.object(monitor,'datetime') as clock,contextlib.redirect_stdout(io.StringIO()) as stdout:
                clock.now.return_value=datetime(2026,12,1,1,0,tzinfo=timezone.utc)
                self.assertEqual(monitor.run(env),0)
                self.assertTrue(all(method=='GET' for method,_,_ in self.git.calls))
                env['ADVISORY_PROPOSAL']=output.read_text().split('=',1)[1].strip()
                self.assertEqual(monitor.persist(env),0)
            self.assertEqual(self.store.read()['state']['generation'],1);self.assertEqual(discovery_git.head,discovery_head)
            self.assertIn('"save_requested": true',stdout.getvalue())
            self.assertIn('"backend_id": "bichon"',stdout.getvalue())
            self.assertNotIn('synthetic-sensitive-token',output.read_text()+summary.read_text()+stdout.getvalue())

    def test_writer_requires_explicit_saving_and_fixed_diagnostics_do_not_claim_no_writes(self):
        event={'repository':{'id':state.REPOSITORY_ID,'private':False,'full_name':state.REPOSITORY,'owner':{'id':state.OWNER_ID}},'sender':{'id':state.OWNER_ID},'inputs':{'backend':'all'}}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'event.json';path.write_text(json.dumps(event));env={**ENV,'GITHUB_EVENT_PATH':str(path)}
            with patch.object(workflow.subprocess,'run',return_value=SimpleNamespace(stdout=ENV['GITHUB_SHA'])),patch.object(monitor.history,'AdvisoryStateClient') as client,self.assertRaises(metadata.ValidationError):monitor.persist(env)
            client.assert_not_called()
            for value in (1,'yes',None):
                event['inputs']['persist_advisories']=value;path.write_text(json.dumps(event))
                with self.assertRaises(metadata.ValidationError):monitor.checked_context(env)
        stderr=io.StringIO()
        with patch.object(monitor,'persist',side_effect=OSError('synthetic-sensitive-token')),contextlib.redirect_stderr(stderr):self.assertEqual(monitor.main(['--persist']),1)
        self.assertNotIn('synthetic-sensitive-token',stderr.getvalue());self.assertIn('a write may have completed',stderr.getvalue())


if __name__=='__main__':unittest.main()
