"""Fictional advisory pages/workflow metadata; no remote service or mutations."""
import contextlib
import copy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import quote

from compatibility import advisories, discover, incident_workflow, monitor, report_workflow, state, validate as metadata, workflow
from test_backend_durable_state import FakeGit, ENV, NOW

ROOT=Path(__file__).resolve().parents[1]
LATER="2026-12-01T02:00:00Z"


def advisory(repository="rustmailer/bichon",identifier="GHSA-abcd-1234-efgh"):
    return {"ghsa_id":identifier,"cve_id":"CVE-2026-1234","state":"published","url":f"https://api.github.com/repos/{repository}/security-advisories/{identifier}","html_url":f"https://github.com/{repository}/security/advisories/{identifier}","published_at":NOW,"updated_at":NOW,"withdrawn_at":None,"severity":"high","summary":"Synthetic @everyone title","description":"<script>synthetic public prose</script>","vulnerabilities":[{"package":{"ecosystem":"other","name":"synthetic-package"},"vulnerable_version_range":"< 3.0.0","patched_versions":None}]}


class AdvisoryPages:
    origin="github"
    def __init__(self,pages=None):self.pages=pages or {};self.calls=[]
    def page(self,backend,cursor):
        self.calls.append((backend["id"],cursor))
        value=self.pages.get((backend["id"],cursor),{"rows":[],"next_cursor":None})
        if isinstance(value,Exception):raise value
        return copy.deepcopy(value)


class Workflows:
    def __init__(self,disabled=None):self.disabled=disabled
    def inspect(self):return [{"workflow":name,"state":"disabled_manually" if name==self.disabled else "active","error_code":None} for name in monitor.WORKFLOWS]


class AdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.manifest=metadata.load_json(ROOT/'config/backend-compatibility.json')
        self.backend=self.manifest['backends'][2]

    def poll(self,pages):return advisories.poll(self.manifest,AdvisoryPages(pages),LATER,['bichon'])[0]

    def test_public_metadata_is_hashed_without_retaining_raw_text_or_urls(self):
        value=advisories.normalize(advisory(),'rustmailer/bichon',LATER)
        self.assertTrue(value['metadata_complete'])
        self.assertEqual(value['assessment'],'review_required')
        self.assertEqual(value['affected_count'],1)
        encoded=json.dumps(value)
        for raw in ('@everyone','<script>','synthetic-package','< 3.0.0','https://api.github.com'):
            self.assertNotIn(raw,encoded)

    def test_affected_range_and_description_changes_change_metadata_hash(self):
        original=advisory();before=advisories.normalize(original,'rustmailer/bichon',LATER)
        for kind in ('range','prose','withdrawn'):
            raw=copy.deepcopy(original)
            if kind=='range':raw['vulnerabilities'][0]['vulnerable_version_range']='< 4.0.0'
            elif kind=='prose':raw['description']='Changed synthetic public prose'
            else:raw['withdrawn_at']=LATER
            value=advisories.normalize(raw,'rustmailer/bichon',LATER)
            self.assertNotEqual(value['metadata_digest'],before['metadata_digest'])
            self.assertEqual(value['assessment'],'review_required')

    def test_missing_affected_metadata_and_unknown_severity_remain_review_required(self):
        raw=advisory();raw.update(vulnerabilities=None,severity=None,cve_id=None)
        value=advisories.normalize(raw,'rustmailer/bichon',LATER)
        self.assertFalse(value['metadata_complete']);self.assertEqual(value['severity'],'unknown')
        self.assertEqual(value['assessment'],'review_required')
        raw=advisory();raw['vulnerabilities'][0]['vulnerable_version_range']=''
        self.assertFalse(advisories.normalize(raw,'rustmailer/bichon',LATER)['metadata_complete'])

    def test_unpublished_wrong_repo_malformed_and_future_records_are_refused(self):
        for field,value in (('state','draft'),('state','closed'),('ghsa_id','@everyone'),('url','https://example.invalid/private'),('published_at','2027-01-01T00:00:00Z'),('updated_at',None),('withdrawn_at',False),('cve_id','raw private prose'),('severity','unexpected'),('vulnerabilities',{})):
            raw={**advisory(),field:value}
            with self.subTest(field=field),self.assertRaises(advisories.AdvisoryError):advisories.normalize(raw,'rustmailer/bichon',LATER)

    def test_empty_three_feeds_are_observations_not_a_security_verdict(self):
        result=advisories.poll(self.manifest,AdvisoryPages(),LATER,list(metadata.BACKENDS))
        self.assertEqual(len(result),3)
        self.assertTrue(all(row['poll_complete'] and row['advisories']==[] for row in result))

    def test_cursor_pages_collect_distinct_advisories(self):
        result=self.poll({('bichon',None):{'rows':[advisory()],'next_cursor':'opaque/one+='},('bichon','opaque/one+='):{'rows':[advisory(identifier='GHSA-1234-abcd-5678')],'next_cursor':None}})
        self.assertTrue(result['poll_complete']);self.assertEqual(len(result['advisories']),2)

    def test_repeated_ids_cursors_empty_continuation_and_exhausted_pages_fail_closed(self):
        cases=[{('bichon',None):{'rows':[advisory()],'next_cursor':'one'},('bichon','one'):{'rows':[advisory()],'next_cursor':None}},{('bichon',None):{'rows':[],'next_cursor':'one'}},{('bichon',None):{'rows':[advisory()],'next_cursor':'one'},('bichon','one'):{'rows':[advisory(identifier='GHSA-1234-abcd-5678')],'next_cursor':'one'}}]
        for pages in cases:
            result=self.poll(pages);self.assertFalse(result['poll_complete']);self.assertEqual(result['advisories'],[])
        class Endless(AdvisoryPages):
            def page(self,_backend,cursor):
                number=int(cursor or '0')+1
                return {'rows':[advisory(identifier=f'GHSA-{number:04d}-abcd-1234')],'next_cursor':str(number)}
        result=advisories.poll(self.manifest,Endless(),LATER,['bichon'])[0]
        self.assertEqual(result['error_code'],'advisory_pagination_incomplete')

    def test_capacity_failure_never_reports_a_partial_source_as_complete(self):
        with patch.object(advisories,'MAX_ADVISORIES',1):
            result=self.poll({('bichon',None):{'rows':[advisory(),advisory(identifier='GHSA-1234-abcd-5678')],'next_cursor':None}})
        self.assertFalse(result['poll_complete']);self.assertEqual(result['error_code'],'advisory_capacity');self.assertEqual(result['advisories'],[])

    def test_auth_rate_limit_missing_source_and_malformed_pages_are_not_empty_successes(self):
        for value in (discover.DiscoveryError('authentication_failed',403),discover.DiscoveryError('rate_limited',429),discover.DiscoveryError('source_unavailable',404),{'rows':{},'next_cursor':None},None):
            result=self.poll({('bichon',None):value})
            self.assertFalse(result['poll_complete']);self.assertIsNotNone(result['error_code'])

    def link(self,**changes):
        values={'host':'api.github.com','path':'/repositories/123/security-advisories','query':'state=published&per_page=100&sort=published&direction=asc&after='+quote('cursor/safe+=&',safe='')}
        values.update(changes)
        return '<https://'+values['host']+values['path']+'?'+values['query']+'>; rel="next"'

    def test_link_cursor_accepts_verified_numeric_repo_alias_but_never_follows_its_url(self):
        self.assertEqual(advisories.pagination(self.link(),'rustmailer/bichon',123),'cursor/safe+=&')
        client=advisories.GitHubAdvisories();client.repositories['rustmailer/bichon']=123
        def response(method,path,payload=None):
            self.assertEqual(method,'GET');self.assertIn('/repos/rustmailer/bichon/security-advisories?',path)
            self.assertIn('&after=cursor%2Fsafe%2B%3D%26',path)
            client.last_link='';return []
        with patch.object(client,'_request',side_effect=response):self.assertEqual(client.page(self.backend,'cursor/safe+=&'),{'rows':[],'next_cursor':None})

    def test_link_host_path_controls_duplicate_keys_and_bad_relations_are_refused(self):
        links=[self.link(host='example.invalid'),self.link(path='/repositories/999/security-advisories'),self.link(path='/repos/example/synthetic/security-advisories'),self.link(query='state=draft&per_page=100&sort=published&direction=asc&after=x'),self.link(query='state=published&per_page=100&sort=published&direction=asc&after=x&after=y'),self.link()+','+self.link(),'unparseable']
        for link in links:
            with self.subTest(link=link),self.assertRaises(advisories.AdvisoryError):advisories.pagination(link,'rustmailer/bichon',123)

    def test_full_page_without_cursor_is_incomplete_and_private_repository_is_refused(self):
        client=advisories.GitHubAdvisories();client.repositories['rustmailer/bichon']=123
        def full(*_args):client.last_link='';return [{}]*100
        with patch.object(client,'_request',side_effect=full),self.assertRaises(advisories.AdvisoryError):client.page(self.backend,None)
        client.repositories.clear()
        with patch.object(client,'_request',return_value={'id':123,'private':True,'full_name':'rustmailer/bichon'}),self.assertRaises(advisories.AdvisoryError):client.page(self.backend,None)

    def test_transport_link_header_is_bounded_and_reset_after_request_failure(self):
        class Response:
            def __init__(self,link):self.headers={'Link':link};self.raw=b'[]'
            def __enter__(self):return self
            def __exit__(self,*_args):pass
            def read1(self,_size):raw,self.raw=self.raw,b'';return raw
        client=advisories.GitHubAdvisories()
        client.opener.open=Mock(return_value=Response(self.link()))
        self.assertEqual(client._request('GET','/synthetic'),[]);self.assertEqual(client.last_link,self.link())
        client.opener.open=Mock(side_effect=HTTPError('https://api.github.com',404,'Synthetic',{},None))
        with self.assertRaises(discover.DiscoveryError):client._request('GET','/synthetic')
        self.assertIsNone(client.last_link)
        client.opener.open=Mock(return_value=Response('x'*8193))
        with self.assertRaises(discover.DiscoveryError):client._request('GET','/synthetic')


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.manifest=metadata.load_json(ROOT/'config/backend-compatibility.json')
        fixture=metadata.load_json(ROOT/'test/fixtures/compatibility/releases.json')
        source=discover.FixtureSource(fixture);source.origin='github'
        self.snapshot={'head':'d'*40,'state':discover.poll(self.manifest,discover.initial_state(self.manifest),source,NOW)}

    def inspect(self,source=None,workflows=None,now=LATER):return monitor.inspect(self.snapshot,self.manifest,source or AdvisoryPages(),workflows or Workflows(),now,list(metadata.BACKENDS))

    def test_empty_public_feeds_and_fresh_state_are_limited_observations_only(self):
        result=self.inspect();self.assertEqual(result['status'],'observed_checks_ok')
        self.assertEqual(result['health_proposal']['action'],'none');self.assertFalse(result['health_proposal']['published'])
        text=monitor.render(result);self.assertIn('not proof of no vulnerabilities',text);self.assertIn('not an independently scheduled watchdog',text)

    def test_advisory_unavailable_fixture_stale_queue_and_disabled_workflow_are_attention(self):
        source=AdvisoryPages({('bichon',None):{'rows':[advisory()],'next_cursor':None}})
        self.assertIn('advisory_review_required',self.inspect(source)['reasons'])
        source=AdvisoryPages({('bichon',None):discover.DiscoveryError('rate_limited')})
        self.assertIn('advisory_source_unavailable',self.inspect(source)['reasons'])
        source=AdvisoryPages();source.origin='fixture'
        self.assertIn('fixture_advisory_source',self.inspect(source)['reasons'])
        self.assertIn('workflow_unavailable',self.inspect(workflows=Workflows(monitor.WORKFLOWS[0]))['reasons'])
        result=self.inspect(now='2026-12-09T01:00:00Z');self.assertIn('discovery_state_attention',result['reasons'])
        self.assertTrue(all('queue_overdue' in row['reasons'] for row in result['discovery']['sources']))

    def test_fixed_issue_key_and_fingerprint_ignore_poll_clock_but_change_with_incident(self):
        first=self.inspect();second=self.inspect(now='2026-12-01T03:00:00Z')
        self.assertEqual(first['health_proposal']['fingerprint'],second['health_proposal']['fingerprint'])
        disabled=self.inspect(workflows=Workflows(monitor.WORKFLOWS[0]))
        self.assertEqual(disabled['health_proposal']['issue_key'],'backend-compatibility-monitor-health')
        self.assertEqual(disabled['health_proposal']['action'],'create_or_update')
        self.assertNotEqual(first['health_proposal']['fingerprint'],disabled['health_proposal']['fingerprint'])

    def test_summary_bounds_rendered_records_and_never_renders_prose_or_opaque_ranges(self):
        records=[advisory(identifier=f'GHSA-{number:04d}-abcd-1234') for number in range(20)]
        result=self.inspect(AdvisoryPages({('bichon',None):{'rows':records,'next_cursor':None}}))
        text=monitor.render(result)
        self.assertIn('Displayed 10 of 20',text);self.assertEqual(text.count('review required.'),10)
        for raw in ('@everyone','<script>','synthetic-package','< 3.0.0'):self.assertNotIn(raw,text)
        self.assertLess(len(text.encode()),16*1024)

    def test_missing_or_malformed_workflow_metadata_keeps_other_checks_visible(self):
        client=monitor.WorkflowSource()
        def response(_method,path):
            name=path.rsplit('/',1)[1]
            if name==monitor.WORKFLOWS[0]:raise discover.DiscoveryError('source_unavailable',404)
            if name==monitor.WORKFLOWS[1]:return {'id':1,'path':'unexpected','state':'active'}
            return {'id':1,'path':'.github/workflows/'+name,'state':'active'}
        with patch.object(client,'_request',side_effect=response):rows=client.inspect()
        self.assertEqual([row['state'] for row in rows],['unavailable','unavailable','active'])
        self.assertEqual(rows[0]['error_code'],'source_unavailable');self.assertEqual(rows[1]['error_code'],'malformed_response')

    def test_policy_is_manual_read_only_owner_guarded_and_refuses_mutation_or_storage(self):
        policy=monitor.expected_workflow();job=policy['jobs']['inspect']
        self.assertEqual(job['permissions'],{'contents':'read','actions':'read'})
        self.assertEqual(set(policy['on']),{'workflow_dispatch'});self.assertIn(workflow.GUARD,job['if'])
        self.assertEqual(policy['concurrency'],workflow.expected_workflow()['concurrency'])
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'.github/workflows';path.mkdir(parents=True)
            (path/workflow.WORKFLOW_NAME).write_text(json.dumps(workflow.expected_workflow()))
            (path/report_workflow.WORKFLOW_NAME).write_text(json.dumps(report_workflow.expected_workflow()))
            (path/incident_workflow.WORKFLOW_NAME).write_text(json.dumps(incident_workflow.expected_workflow()))
            from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
            (path/bichon_workflow.WORKFLOW_NAME).write_text(json.dumps(bichon_workflow.expected_workflow()))
            (path/mail_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(mail_archiver_workflow.expected_workflow()))
            (path/open_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(open_archiver_workflow.expected_workflow()))
            from compatibility import cycle
            (path/cycle.NAME).write_text(json.dumps(cycle.expected_workflow()))
            for change in ('write','schedule','runner','upload','input'):
                altered=copy.deepcopy(policy)
                if change=='write':altered['jobs']['inspect']['permissions']['actions']='write'
                elif change=='schedule':altered['on']['schedule']=[{'cron':'0 * * * *'}]
                elif change=='runner':altered['jobs']['inspect']['runs-on']='self-hosted'
                elif change=='upload':altered['jobs']['inspect']['steps'].append({'uses':'actions/upload-artifact@synthetic'})
                else:altered['on']['workflow_dispatch']['inputs']['url']={'type':'string'}
                (path/monitor.WORKFLOW_NAME).write_text(json.dumps(altered))
                with self.assertRaises(metadata.ValidationError):workflow.check_policy(root)
            (path/monitor.WORKFLOW_NAME).write_text(json.dumps(policy));workflow.check_policy(root)

    def test_workflow_writes_only_bounded_summary_and_uses_no_remote_writer(self):
        git=FakeGit();git.head=self.snapshot['head']
        with tempfile.TemporaryDirectory() as directory:
            event_path,summary=[Path(directory)/name for name in ('event.json','summary.md')]
            event={'repository':{'id':state.REPOSITORY_ID,'private':False,'full_name':state.REPOSITORY,'owner':{'id':state.OWNER_ID}},'sender':{'id':state.OWNER_ID},'inputs':{'backend':'all'}}
            event_path.write_text(json.dumps(event));env={**ENV,'GITHUB_EVENT_PATH':str(event_path),'GITHUB_STEP_SUMMARY':str(summary),'GITHUB_TOKEN':'synthetic-sensitive-token'}
            with patch.object(workflow.subprocess,'run',return_value=SimpleNamespace(stdout=ENV['GITHUB_SHA'])),patch.object(monitor.durable,'StateClient',return_value=git) as client,patch.object(monitor.durable.StateStore,'read',return_value=self.snapshot),patch.object(monitor.history.AdvisoryStore,'read',return_value={'head':None,'state':monitor.history.initial(self.manifest)}),patch.object(monitor.advisories,'GitHubAdvisories',return_value=AdvisoryPages()),patch.object(monitor,'WorkflowSource',return_value=Workflows()),patch.object(monitor,'datetime') as clock,contextlib.redirect_stdout(io.StringIO()):
                clock.now.return_value=datetime(2026,12,1,2,0,tzinfo=timezone.utc)
                self.assertEqual(monitor.run(env),0);client.assert_called_once_with('synthetic-sensitive-token')
                event['inputs']['persist_state']='true';event_path.write_text(json.dumps(event))
                with self.assertRaises(metadata.ValidationError):monitor.run(env)
            self.assertNotIn('synthetic-sensitive-token',summary.read_text())
            self.assertTrue(all(method=='GET' for method,_,_ in git.calls))

    def test_main_failure_diagnostic_never_echoes_exception_values(self):
        stderr=io.StringIO()
        with patch.object(monitor,'run',side_effect=OSError('synthetic-sensitive-token')),contextlib.redirect_stderr(stderr):self.assertEqual(monitor.main(['--run']),1)
        self.assertNotIn('synthetic-sensitive-token',stderr.getvalue());self.assertIn('no remote writes',stderr.getvalue())


if __name__=='__main__':unittest.main()
