"""Create immutable, opt-in draft PRs for sampled evidence, never support claims."""
from __future__ import annotations
import argparse
import base64
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_pr_text
from compatibility import discover, report, results, sampled_publication as sampled, state, validate as m

PATH = 'config/backend-sampled-matrix.json'
MESSAGE = 'Record sampled backend review evidence'
MAX_BYTES = 32 * 1024
PR_PAGE_SIZE = 20
MAX_PR_PAGES = 40
EMPTY = {'schema_version':1, 'scope':'sampled_development_only', 'support_change':False, 'entries':[]}


def entry(backend, mode, source, run_id):
    report.require(isinstance(run_id, str) and re.fullmatch(r'[1-9][0-9]{0,19}', run_id))
    value = results.build_report(backend, mode, source, results.expected(backend, mode))
    return {key:value[key] for key in ('backend_id','mode','source_sha','adapter_track','platform','compatibility','phases','structural_review')} | {
        'run_id':run_id, 'fingerprint':value['issue_proposal']['fingerprint'],
        'status':'review_required', 'remaining_gates':list(results.GAPS)}


def encoded(matrix):
    return (json.dumps(matrix, indent=2, sort_keys=True)+'\n').encode()


def validate(matrix):
    m._bounded(matrix)
    report.require(isinstance(matrix, dict) and set(matrix)==set(EMPTY) and
                   type(matrix['schema_version']) is int and matrix['schema_version']==1 and
                   matrix['scope']==EMPTY['scope'] and matrix['support_change'] is False and
                   isinstance(matrix['entries'], list) and len(matrix['entries'])<=6)
    seen=[]
    for row in matrix['entries']:
        report.require(isinstance(row, dict))
        expected=entry(row['backend_id'],row['mode'],row['source_sha'],row['run_id'])
        report.require(isinstance(row.get('fingerprint'), str) and re.fullmatch(discover.DIGEST_PATTERN,row['fingerprint']))
        # Old input digests may differ; old versions/counts/limits must still match
        # this reviewed vocabulary. Recipe/schema drift needs manual reconciliation.
        expected['fingerprint']=row['fingerprint']
        report.require(discover.digest(expected)==discover.digest(row))
        seen.append((row['backend_id'],row['mode']))
    report.require(seen==sorted(set(seen)) and len(encoded(matrix))<=MAX_BYTES)
    return matrix


def updated(matrix, value):
    validate(matrix)
    after=copy.deepcopy(matrix)
    after['entries']=[row for row in after['entries'] if (row['backend_id'],row['mode'])!=(value['backend_id'],value['mode'])]+[value]
    after['entries'].sort(key=lambda row:(row['backend_id'],row['mode']))
    return validate(after)


def branch(fingerprint):
    report.require(isinstance(fingerprint,str) and re.fullmatch(discover.DIGEST_PATTERN,fingerprint))
    return 'compatibility-review/'+fingerprint.removeprefix('sha256:')


def text(value):
    key=results.build_report(value['backend_id'],value['mode'],value['source_sha'])['issue_proposal']['key']
    return {'title':f"Record sampled review: {value['backend_id']} {value['mode']}",
            'body':f"<!-- mailburrow-sampled-matrix:v1:{key}:{value['fingerprint']} -->\n\n"
                   f"Source: `{value['source_sha']}`.\n\nRun: `{value['run_id']}`.\n\nFingerprint: `{value['fingerprint']}`.\n\n"
                   f"Comparison: https://github.com/{state.REPOSITORY}/actions/runs/{value['run_id']}\n\n"
                   'Records successful sampled Linux/development checks only. Compatibility remains **untested**; review is required. '
                   'The sole changed file is config/backend-sampled-matrix.json. The released-support inventory is unchanged. '
                   'Complete contracts, native transport, released-adapter/device, existing-data upgrades, genuine expiry and support review remain separate. '
                   'This draft is never automatically marked ready, merged or used to expand support.\n'}


def guard_text(document):
    with tempfile.TemporaryDirectory(prefix='mailburrow-pr-text-') as directory:
        path=Path(directory)/'body.md';path.write_text(document['body'],encoding='utf-8')
        report.require(check_pr_text.main(['--title',document['title'],'--body-file',str(path)])==0)


class Client(discover.GitHubSource):
    def __init__(self, token=None, *, writer=False):
        report.require(type(writer) is bool);super().__init__(token);self.writer=writer

    read=sampled.Client.read

    def call(self, method, suffix, payload=None):
        sha=r'[0-9a-f]{40}'
        ref=r'/git/ref/heads/compatibility-review/[0-9a-f]{64}'
        read=method=='GET' and (re.fullmatch(ref,suffix) or re.fullmatch('/git/(?:commits|blobs)/'+sha,suffix) or
            re.fullmatch('/contents/'+re.escape(PATH)+r'\?ref='+sha,suffix) or
            re.fullmatch('/compare/'+sha+r'\.\.\.'+sha,suffix) or
            re.fullmatch(r'/pulls(?:/[1-9][0-9]*|\?state=all&per_page=20&page=(?:[1-9]|[1-3][0-9]|40))',suffix))
        report.require(bool(read) or (self.writer and method=='POST' and suffix in ('/git/blobs','/git/trees','/git/commits','/git/refs','/pulls')), 'report_read_only')
        if read: report.require(payload is None)
        elif suffix=='/git/blobs':
            report.require(isinstance(payload,dict) and set(payload)=={'encoding','content'} and payload['encoding']=='base64' and isinstance(payload['content'],str) and len(payload['content'])<=2*MAX_BYTES)
            raw=base64.b64decode(payload['content'],validate=True);report.require(len(raw)<=MAX_BYTES);validate(m.decode_json(raw))
        elif suffix=='/git/trees':
            report.require(isinstance(payload,dict) and set(payload)=={'base_tree','tree'} and isinstance(payload['tree'],list) and len(payload['tree'])==1)
            state.sha(payload['base_tree']);row=payload['tree'][0]
            report.require(isinstance(row,dict) and set(row)=={'path','mode','type','sha'} and row['path']==PATH and row['mode']=='100644' and row['type']=='blob');state.sha(row['sha'])
        elif suffix=='/git/commits':
            report.require(isinstance(payload,dict) and set(payload)=={'message','tree','parents'} and payload['message']==MESSAGE and isinstance(payload['parents'],list) and len(payload['parents'])==1)
            state.sha(payload['tree']);state.sha(payload['parents'][0])
        elif suffix=='/git/refs':
            report.require(isinstance(payload,dict) and set(payload)=={'ref','sha'} and re.fullmatch(r'refs/heads/compatibility-review/[0-9a-f]{64}',payload['ref']));state.sha(payload['sha'])
        else:
            report.require(isinstance(payload,dict) and set(payload)=={'title','body','head','base','draft','maintainer_can_modify'} and
                           payload['base']=='main' and payload['draft'] is True and payload['maintainer_can_modify'] is False and
                           re.fullmatch(r'compatibility-review/[0-9a-f]{64}',payload['head']) and
                           isinstance(payload['title'],str) and len(payload['title'])<=160 and isinstance(payload['body'],str) and len(payload['body'].encode())<=4096)
            guard_text(payload)
        return self._request(method,state.PREFIX+suffix,payload)


def matrix_at(client, source):
    state.sha(source)
    blob=client.call('GET','/contents/'+PATH+'?ref='+source)
    report.require(isinstance(blob,dict) and blob.get('type')=='file' and blob.get('path')==PATH and blob.get('encoding')=='base64' and
                   type(blob.get('size')) is int and 0<=blob['size']<=MAX_BYTES and isinstance(blob.get('content'),str) and len(blob['content'])<=2*MAX_BYTES)
    raw=base64.b64decode(blob['content'].replace('\n',''),validate=True)
    report.require(len(raw)==blob['size'] and state.blob_sha(raw)==blob.get('sha'))
    return validate(m.decode_json(raw))


def ref(client, name):
    try: value=client.call('GET','/git/ref/heads/'+name)
    except discover.DiscoveryError as error:
        if error.http_status==404:return None
        raise
    report.require(isinstance(value,dict) and value.get('ref')=='refs/heads/'+name and isinstance(value.get('object'),dict) and value['object'].get('type')=='commit')
    return state.sha(value['object'].get('sha'))


def verify_branch(client, value, head):
    source=value['source_sha'];state.sha(head)
    comparison=client.call('GET','/compare/'+source+'...'+head)
    report.require(isinstance(comparison,dict) and comparison.get('status')=='ahead' and
                   type(comparison.get('ahead_by')) is int and comparison['ahead_by']==1 and type(comparison.get('behind_by')) is int and comparison['behind_by']==0 and
                   isinstance(comparison.get('base_commit'),dict) and comparison['base_commit'].get('sha')==source and
                   isinstance(comparison.get('files'),list) and len(comparison['files'])==1)
    row=comparison['files'][0]
    report.require(isinstance(row,dict) and row.get('filename')==PATH and row.get('status')=='modified')
    original=matrix_at(client,source)
    expected=updated(original,value)
    report.require(row.get('sha')==state.blob_sha(encoded(expected)) and discover.digest(matrix_at(client,head))==discover.digest(expected))
    commit=client.call('GET','/git/commits/'+head)
    report.require(isinstance(commit,dict) and commit.get('sha')==head and commit.get('message')==MESSAGE and
                   isinstance(commit.get('parents'),list) and len(commit['parents'])==1 and
                   isinstance(commit['parents'][0],dict) and commit['parents'][0].get('sha')==source)


def pr_value(pr,desired):
    body=pr.get('body');report.require(isinstance(body,str) and len(body.encode())<=4096)
    source=re.findall(r'^Source: `([0-9a-f]{40})`\.$',body,re.MULTILINE)
    run=re.findall(r'^Run: `([1-9][0-9]{0,19})`\.$',body,re.MULTILINE)
    fingerprints=re.findall(r'^Fingerprint: `(sha256:[0-9a-f]{64})`\.$',body,re.MULTILINE)
    report.require(len(source)==len(run)==len(fingerprints)==1)
    value=entry(desired['backend_id'],desired['mode'],source[0],run[0])
    value['fingerprint']=fingerprints[0]
    report.require({'title':pr.get('title'),'body':body}==text(value))
    return value



def inspect_pr(client, pr, desired):
    report.require(isinstance(pr,dict) and report.positive(pr.get('number')) and report.positive(pr.get('id')))
    author=pr.get('user',{})
    report.require(isinstance(author,dict) and all(type(author.get(k)) is type(v) and author[k]==v for k,v in report.BOT.items()),'report_issue_conflict')
    report.require(pr.get('state')=='open' and pr.get('draft') is True and pr.get('locked') is False and pr.get('merged_at') is None and pr.get('auto_merge') is None,'report_issue_closed')
    report.require(pr.get('html_url')==f"https://github.com/{state.REPOSITORY}/pull/{pr['number']}")
    value=pr_value(pr,desired)
    report.require(value['fingerprint']==desired['fingerprint'])
    for name in ('base','head'):
        part=pr.get(name,{})
        report.require(isinstance(part,dict) and isinstance(part.get('repo'),dict) and part['repo'].get('id')==state.REPOSITORY_ID and part['repo'].get('full_name')==state.REPOSITORY)
    report.require(pr['base'].get('ref')=='main' and pr['head'].get('ref')==branch(value['fingerprint']))
    head=state.sha(pr['head'].get('sha'))
    report.require(ref(client,branch(value['fingerprint']))==head)
    verify_branch(client,value,head)
    return pr['number']


def find(client, desired):
    document=text(desired);prefix=document['body'].splitlines()[0].rsplit(':sha256:',1)[0]+':'
    matches=[];seen=set()
    for page in range(1,MAX_PR_PAGES+1):
        rows=client.call('GET',f'/pulls?state=all&per_page={PR_PAGE_SIZE}&page={page}')
        report.require(isinstance(rows,list) and len(rows)<=PR_PAGE_SIZE,'report_scan_incomplete')
        for row in rows:
            report.require(isinstance(row,dict) and report.positive(row.get('number')) and row['number'] not in seen,'report_scan_incomplete');seen.add(row['number'])
            body=row.get('body');report.require(body is None or isinstance(body,str))
            if (body and prefix in body) or row.get('title')==document['title']:
                # A closed different-fingerprint proposal is history. Active ones
                # must be reconciled manually before a replacement is created.
                if row.get('state')=='closed' and body and document['body'].splitlines()[0] not in body:
                    old=pr_value(row,desired);author=row.get('user',{})
                    report.require(old['fingerprint']!=desired['fingerprint'] and isinstance(author,dict) and
                                   all(type(author.get(k)) is type(v) and author[k]==v for k,v in report.BOT.items()))
                    for side in ('base','head'):
                        part=row.get(side,{})
                        report.require(isinstance(part,dict) and isinstance(part.get('repo'),dict) and
                                       part['repo'].get('id')==state.REPOSITORY_ID and part['repo'].get('full_name')==state.REPOSITORY)
                    report.require(row['base'].get('ref')=='main' and row['head'].get('ref')==branch(old['fingerprint']))
                    continue
                inspect_pr(client,row,desired);matches.append(row)
        if len(rows)<PR_PAGE_SIZE:break
    else:raise report.ReportError('report_scan_incomplete')
    report.require(len(matches)<=1,'report_issue_conflict')
    if not matches:return None
    pr=client.call('GET','/pulls/'+str(matches[0]['number']))
    report.require(isinstance(pr,dict) and pr.get('id')==matches[0]['id'] and pr.get('number')==matches[0]['number'])
    inspect_pr(client,pr,desired)
    return pr


def publish(client, environment, backend, mode, now):
    report.require(client.writer,'report_read_only')
    report.require(sampled.verify_execution(client,environment,backend,now),'report_invalid')
    value=entry(backend,mode,environment['GITHUB_SHA'],environment['GITHUB_RUN_ID'])
    document=text(value);guard_text(document)
    original=matrix_at(client,value['source_sha'])
    previous=next((row for row in original['entries'] if (row['backend_id'],row['mode'])==(backend,mode)),None)
    if previous is not None and previous['fingerprint']==value['fingerprint']:
        return {'action':'already_recorded','pr_number':None}
    existing=find(client,value)
    report.require(sampled.verify_execution(client,environment,backend,now),'report_invalid')
    if existing is not None:
        current=client.call('GET','/pulls/'+str(existing['number']))
        report.require(isinstance(current,dict) and current.get('id')==existing['id'] and current.get('number')==existing['number'])
        inspect_pr(client,current,value)
        return {'action':'unchanged','pr_number':existing['number']}
    name=branch(value['fingerprint']);head=ref(client,name)
    if head is None:
        raw=encoded(updated(original,value));blob_sha=state.blob_sha(raw)
        source=client.call('GET','/git/commits/'+value['source_sha'])
        report.require(isinstance(source,dict) and source.get('sha')==value['source_sha'] and isinstance(source.get('tree'),dict))
        tree_sha=state.sha(source['tree'].get('sha'))
        blob=client.call('POST','/git/blobs',{'encoding':'base64','content':base64.b64encode(raw).decode()})
        report.require(isinstance(blob,dict) and blob.get('sha')==blob_sha)
        tree=client.call('POST','/git/trees',{'base_tree':tree_sha,'tree':[{'path':PATH,'mode':'100644','type':'blob','sha':blob_sha}]})
        tree_sha=state.sha(tree.get('sha') if isinstance(tree,dict) else None)
        commit=client.call('POST','/git/commits',{'message':MESSAGE,'tree':tree_sha,'parents':[value['source_sha']]})
        head=state.sha(commit.get('sha') if isinstance(commit,dict) else None)
        report.require(sampled.verify_execution(client,environment,backend,now),'report_invalid')
        report.require(ref(client,name) is None,'report_issue_conflict')
        client.call('POST','/git/refs',{'ref':'refs/heads/'+name,'sha':head})
    report.require(ref(client,name)==head)
    verify_branch(client,value,head)
    # No automatic retry, ref update, force push, ready conversion or merge route.
    report.require(sampled.verify_execution(client,environment,backend,now),'report_invalid')
    report.require(find(client,value) is None,'report_issue_conflict')
    report.require(ref(client,name)==head,'report_issue_conflict')
    verify_branch(client,value,head)
    pr=client.call('POST','/pulls',{**document,'head':name,'base':'main','draft':True,'maintainer_can_modify':False})
    report.require(isinstance(pr,dict) and report.positive(pr.get('number')) and report.positive(pr.get('id')))
    verified=client.call('GET','/pulls/'+str(pr['number']))
    report.require(isinstance(verified,dict) and verified.get('id')==pr['id'] and verified.get('number')==pr['number'])
    inspect_pr(client,verified,value)
    return {'action':'created','pr_number':verified['number']}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--backend',choices=list(sampled.FILES),required=True);args=parser.parse_args(argv)
    try:
        mode=sampled.checked_context(os.environ,args.backend,opt_in='draft_matrix')
        now=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        receipt=publish(Client(os.environ.get('GITHUB_TOKEN'),writer=True),os.environ,args.backend,mode,now)
        summary=f"## Sampled matrix draft\n\nAction: **{receipt['action']}**. Compatibility remains untested.\n"
        if receipt['pr_number'] is not None:summary+=f"\nDraft: https://github.com/{state.REPOSITORY}/pull/{receipt['pr_number']}\n"
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a',encoding='utf-8') as stream:stream.write(summary)
        print('Sampled matrix draft stage verified.');return 0
    except (ValueError,TypeError,KeyError,OSError,subprocess.SubprocessError) as error:
        reason=error.code if isinstance(error,(discover.DiscoveryError,report.ReportError,state.StateError)) else 'invalid_or_unavailable'
        print(f'Sampled matrix draft refused ({reason}); inspect any branch/PR before another dispatch. A remote write may have completed.',file=sys.stderr);return 1


if __name__=='__main__':raise SystemExit(main())
