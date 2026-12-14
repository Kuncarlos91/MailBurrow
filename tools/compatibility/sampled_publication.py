"""Opt-in managed issues for sampled comparisons; never promote support."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import discover, report, results, state, validate as m, workflow

FILES = {'bichon': 'bichon', 'mail-archiver': 'mail_archiver', 'open-archiver': 'open_archiver'}
STATUSES = ('sampled_checks_passed', 'evidence_incomplete')


def inputs(event, modes):
    value = event.get('inputs')
    report.require(isinstance(value, dict) and {'mode'} <= set(value) <= {'mode', 'publish', 'draft_matrix'})
    report.require(isinstance(value['mode'], str) and value['mode'] in modes)
    for name in ('publish', 'draft_matrix'):
        boolean(value.get(name, False))
    return value['mode'], boolean(value.get('publish', False))


def boolean(value):
    report.require(type(value) is bool or (isinstance(value, str) and value in ('true', 'false')))
    return value is True or value == 'true'


def attach_policy(policy, backend):
    """Give only the isolated publisher issue-write and Actions-read grants."""
    policy['on']['workflow_dispatch']['inputs']['publish'] = {
        'description': 'Publish this sampled result to one managed issue; no support change',
        'required': True, 'type': 'boolean', 'default': False}
    policy['jobs']['report'] = {
        'needs': 'comparison',
        'if': '${{ always() && (' + workflow.GUARD + ") && inputs.publish == true && (needs.comparison.result == 'success' || needs.comparison.result == 'failure') }}",
        'runs-on': 'ubuntu-24.04', 'timeout-minutes': 3,
        'permissions': {'contents': 'read', 'actions': 'read', 'issues': 'write'},
        'steps': [
            {'name': 'Check out run source', 'uses': workflow.CHECKOUT,
             'with': {'persist-credentials': False, 'ref': '${{ github.sha }}', 'fetch-depth': 1}},
            {'name': 'Publish verified sampled result',
             'env': {'GITHUB_TOKEN': '${{ github.token }}'},
             'run': 'python3 tools/compatibility/sampled_publication.py --backend ' + backend},
        ]}
    policy['on']['workflow_dispatch']['inputs']['draft_matrix'] = {
        'description': 'Open a draft sampled-evidence matrix PR after successful checks; no support promotion',
        'required': True, 'type': 'boolean', 'default': False}
    policy['jobs']['matrix'] = {
        'needs': 'comparison',
        'if': '${{ ' + workflow.GUARD + " && inputs.draft_matrix == true && needs.comparison.result == 'success' }}",
        'runs-on': 'ubuntu-24.04', 'timeout-minutes': 3,
        'permissions': {'contents': 'write', 'actions': 'read', 'pull-requests': 'write'},
        'steps': [
            {'name': 'Check out run source', 'uses': workflow.CHECKOUT,
             'with': {'persist-credentials': False, 'ref': '${{ github.sha }}', 'fetch-depth': 1}},
            {'name': 'Create verified sampled matrix draft',
             'env': {'GITHUB_TOKEN': '${{ github.token }}'},
             'run': 'python3 tools/compatibility/matrix_drafts.py --backend ' + backend},
        ]}
    return policy


class Client(report.IssueClient):
    def read(self, suffix):
        report.require(suffix == '/git/ref/heads/main' or
                       re.fullmatch(r'/actions/runs/[1-9][0-9]{0,19}(?:/attempts/1/jobs\?per_page=100)?', suffix))
        return self._request('GET', state.PREFIX + suffix)


def checked_context(environment, backend, *, opt_in='publish'):
    workflow.check_policy()
    event = m.load_json(environment['GITHUB_EVENT_PATH'])
    workflow.authorize_context(environment, event)
    report.require(backend in FILES)
    # Use the exact same closed modes as the receipt validator.
    from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
    host = {'bichon': bichon_workflow, 'mail-archiver': mail_archiver_workflow, 'open-archiver': open_archiver_workflow}[backend]
    if 'backend' in event.get('inputs', {}):
        from compatibility.entrypoints import test_event
        event = test_event(event, backend)
    mode, opted = inputs(event, host.MODES)
    report.require(opt_in in ('publish', 'draft_matrix'))
    report.require(opted if opt_in == 'publish' else boolean(event['inputs'].get('draft_matrix', False)), 'report_read_only')
    run_id = environment.get('GITHUB_RUN_ID')
    report.require(isinstance(run_id, str) and re.fullmatch(r'[1-9][0-9]{0,19}', run_id))
    checkout = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=m.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=m.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    report.require(checkout == environment['GITHUB_SHA'] and not dirty, 'report_stale')
    return mode


def verify_execution(client, environment, backend, now):
    """Read this run's exact attempt and completed comparison, never log prose."""
    sha, run_id = environment['GITHUB_SHA'], environment['GITHUB_RUN_ID']
    head = client.read('/git/ref/heads/main')
    report.require(isinstance(head, dict) and isinstance(head.get('object'), dict) and head['object'].get('sha') == sha, 'report_stale')
    run = client.read('/actions/runs/' + run_id)
    report.require(isinstance(run, dict) and type(run.get('id')) is int and str(run['id']) == run_id and
                   type(run.get('run_attempt')) is int and run['run_attempt'] == 1 and
                   run.get('head_sha') == sha and run.get('head_branch') == 'main' and
                   run.get('event') == 'workflow_dispatch' and
                   run.get('path') == '.github/workflows/backend-compatibility-test.yml')
    repository = run.get('repository', {})
    report.require(isinstance(repository, dict) and type(repository.get('id')) is int and repository['id'] == state.REPOSITORY_ID and
                   repository.get('full_name') == state.REPOSITORY and repository.get('private') is False)
    for field in ('actor', 'triggering_actor'):
        actor = run.get(field, {})
        report.require(isinstance(actor, dict) and type(actor.get('id')) is int and actor['id'] == state.OWNER_ID and actor.get('login') == workflow.OWNER)
    payload = client.read('/actions/runs/' + run_id + '/attempts/1/jobs?per_page=100')
    report.require(isinstance(payload, dict) and type(payload.get('total_count')) is int and
                   isinstance(payload.get('jobs'), list) and len(payload['jobs']) == payload['total_count'] <= 100, 'report_scan_incomplete')
    matches = [job for job in payload['jobs'] if isinstance(job, dict) and job.get('name') == f'comparison ({backend})']
    report.require(len(matches) == 1)
    job = matches[0]
    report.require(type(job.get('run_id')) is int and str(job['run_id']) == run_id and
                   type(job.get('run_attempt')) is int and job['run_attempt'] == 1 and job.get('head_sha') == sha and
                   job.get('status') == 'completed' and job.get('conclusion') in ('success', 'failure'))
    age = (discover._timestamp_value(now) - discover._timestamp_value(job.get('completed_at'))).total_seconds()
    report.require(0 <= age <= state.MAX_PROPOSAL_AGE_SECONDS, 'report_expired')
    steps = job.get('steps')
    report.require(isinstance(steps, list) and len(steps) <= 30)
    def conclusion(name):
        rows = [step for step in steps if isinstance(step, dict) and step.get('name') == name]
        report.require(len(rows) == 1 and rows[0].get('status') == 'completed')
        return rows[0].get('conclusion')
    # Failure/cancellation of independent cleanup must never permit publication.
    report.require(conclusion('Verify owned resource cleanup') == 'success')
    passed = job['conclusion'] == 'success'
    if passed:
        for name in ('Check out run source', 'Validate owner, source and workflow policy',
                     'Set up Flutter', 'Resolve locked dependencies', 'Run fixed fictional adapter checks'):
            report.require(conclusion(name) == 'success')
    return passed


def document(backend, mode, source, run_id, status, fingerprint):
    # Closed templates permit verification of older fingerprints without trusting
    # arbitrary saved report text or reinterpreting old coverage under new recipes.
    results.expected(backend, mode)
    report.require(status in STATUSES and re.fullmatch(discover.SHA_PATTERN, source) and
                   re.fullmatch(r'[1-9][0-9]{0,19}', run_id) and re.fullmatch(discover.DIGEST_PATTERN, fingerprint))
    key = results.build_report(backend, mode, source)['issue_proposal']['key']
    body = (f'<!-- mailburrow-sampled:v1:{key} -->\n\n'
            f'Backend: `{backend}`. Mode: `{mode}`.\n\nResult: **{status}**. Compatibility: **untested**.\n\n'
            f'Evidence fingerprint: `{fingerprint}`.\n\nAutomation source: `{source}`.\n\n'
            f'Comparison report: https://github.com/{state.REPOSITORY}/actions/runs/{run_id}\n\n'
            'The linked workflow summary records sampled version, live/fault/authorization coverage and structural review. '
            'Incomplete evidence receives zero passing credit; no regression or infrastructure diagnosis is inferred. '
            'Complete contracts, native transport, released-adapter/device, existing-data upgrades, genuine expiry and explicit support review remain separate. '
            'This issue changes no supported versions, application release or customer server.\n')
    report.require(len(body.encode()) <= 4096)
    return {'title': f'Sampled backend comparison: {backend} {mode}', 'body': body}


def inspect(issue, backend, mode):
    report.require(isinstance(issue, dict) and report.positive(issue.get('number')) and report.positive(issue.get('id')) and 'pull_request' not in issue, 'report_issue_conflict')
    number = issue['number']
    report.require(issue.get('url') == 'https://api.github.com' + state.PREFIX + '/issues/' + str(number) and
                   issue.get('html_url') == f'https://github.com/{state.REPOSITORY}/issues/{number}', 'report_issue_conflict')
    author = issue.get('user', {})
    report.require(isinstance(author, dict) and all(type(author.get(k)) is type(v) and author[k] == v for k,v in report.BOT.items()), 'report_issue_conflict')
    report.require(issue.get('state') == 'open' and issue.get('locked') is False, 'report_issue_closed')
    body = issue.get('body')
    report.require(isinstance(body, str) and len(body.encode()) <= 4096, 'report_issue_modified')
    patterns = [r'^Automation source: `([0-9a-f]{40})`\.$',
                r'^Comparison report: https://github\.com/Kuncarlos91/MailBurrow/actions/runs/([1-9][0-9]{0,19})$',
                r'^Result: \*\*(sampled_checks_passed|evidence_incomplete)\*\*\. Compatibility: \*\*untested\*\*\.$',
                r'^Evidence fingerprint: `(sha256:[0-9a-f]{64})`\.$']
    values = [re.findall(pattern, body, re.MULTILINE) for pattern in patterns]
    report.require(all(len(rows) == 1 for rows in values), 'report_issue_modified')
    source, run_id, status, fingerprint = (rows[0] for rows in values)
    report.require({'title': issue.get('title'), 'body': body} == document(backend, mode, source, run_id, status, fingerprint), 'report_issue_modified')
    return fingerprint, status


def find(client, backend, mode, desired):
    matches, seen = [], set()
    marker = desired['body'].splitlines()[0]
    for page in range(1, report.MAX_ISSUE_PAGES + 1):
        rows = client.call('GET', page=page)
        report.require(isinstance(rows, list) and len(rows) <= 100, 'report_scan_incomplete')
        for row in rows:
            report.require(isinstance(row, dict) and report.positive(row.get('number')) and row['number'] not in seen, 'report_scan_incomplete')
            seen.add(row['number'])
            body = row.get('body')
            report.require(body is None or isinstance(body, str), 'report_scan_incomplete')
            if (body and marker in body) or row.get('title') == desired['title']:
                inspect(row, backend, mode)
                matches.append(row)
        if len(rows) < 100: break
    else: raise report.ReportError('report_scan_incomplete')
    report.require(len(matches) <= 1, 'report_issue_conflict')
    if not matches: return None
    issue = client.call('GET', matches[0]['number'])
    report.require(isinstance(issue, dict) and issue.get('number') == matches[0]['number'] and issue.get('id') == matches[0]['id'], 'report_issue_conflict')
    inspect(issue, backend, mode)
    return issue


def publish(client, environment, backend, mode, now):
    report.require(client.writer, 'report_read_only')
    passed = verify_execution(client, environment, backend, now)
    value = results.build_report(backend, mode, environment['GITHUB_SHA'], results.expected(backend, mode) if passed else None)
    fingerprint = value['issue_proposal']['fingerprint']
    desired = document(backend, mode, environment['GITHUB_SHA'], environment['GITHUB_RUN_ID'], value['status'], fingerprint)
    issue = find(client, backend, mode, desired)
    # Shared non-cancelling workflow concurrency serializes each backend's writer.
    # Recheck remote main/run/cleanup before mutation; issue APIs have no CAS.
    report.require(verify_execution(client, environment, backend, now) == passed, 'report_stale')
    if issue is not None:
        current = client.call('GET', issue['number'])
        report.require(isinstance(current, dict) and current.get('id') == issue['id'] and
                       current.get('number') == issue['number'] and current.get('title') == issue.get('title') and
                       current.get('body') == issue.get('body'), 'report_issue_modified')
        inspect(current, backend, mode)
    if issue is None:
        issue = client.call('POST', payload=desired); action = 'created'
    elif inspect(issue, backend, mode) != (fingerprint, value['status']):
        issue = client.call('PATCH', issue['number'], desired); action = 'updated'
    else: action = 'unchanged'
    report.require(isinstance(issue, dict) and report.positive(issue.get('number')))
    verified = client.call('GET', issue['number'])
    report.require(isinstance(verified, dict) and verified.get('number') == issue['number'] and verified.get('id') == issue.get('id'), 'report_issue_conflict')
    report.require(inspect(verified, backend, mode) == (fingerprint, value['status']), 'report_issue_modified')
    return {'issue_number': verified['number'], 'action': action}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', choices=list(FILES), required=True)
    args = parser.parse_args(argv)
    try:
        mode = checked_context(os.environ, args.backend)
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        receipt = publish(Client(os.environ.get('GITHUB_TOKEN'), writer=True), os.environ, args.backend, mode, now)
        summary = f"## Sampled issue publication\n\nAction: **{receipt['action']}**. Issue: https://github.com/{state.REPOSITORY}/issues/{receipt['issue_number']}\n\nNo support change or matrix PR was published.\n"
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a', encoding='utf-8') as stream: stream.write(summary)
        print('Sampled issue delivery verified.'); return 0
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        print('Sampled publication refused; inspect the managed issue before another dispatch. A remote write may have completed.', file=sys.stderr)
        return 1


if __name__ == '__main__': raise SystemExit(main())
