"""Owner preview and gated public monitoring. Never dispatch another workflow."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import advisory_history as history, discover, monitor, report, state, validate, watchdog, workflow

NAME = 'backend-compatibility-cycle.yml'
DAILY = '17 13 * * *'
WEEKLY = '43 16 * * 1'
LEVELS = ('observe', 'report', 'compare')
ROOT = validate.ROOT
require = validate.require


def expected_workflow():
    from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
    base = workflow.GUARD.split(' && ', 1)[1]
    opt = ("github.event_name == 'schedule' && vars.MAILBURROW_FREE_ACTIONS_SHA == github.sha && "
           "contains(fromJSON('[\"observe\",\"report\",\"compare\"]'), vars.MAILBURROW_MONITOR)")
    daily = f"{base} && {opt} && github.event.schedule == '{DAILY}'"
    reports = daily + " && (vars.MAILBURROW_MONITOR == 'report' || vars.MAILBURROW_MONITOR == 'compare')"
    permissions = {'contents': 'read'}
    jobs = {}

    def job(name, guard, timeout, *, needs=(), grants=None, env=None, outputs=()):
        value = {'if': '${{ ' + guard + ' }}', 'runs-on': 'ubuntu-24.04', 'timeout-minutes': timeout,
                 'permissions': grants or permissions,
                 'steps': [{'name': 'Check out run source', 'uses': workflow.CHECKOUT,
                            'with': {'persist-credentials': False, 'ref': '${{ github.sha }}', 'fetch-depth': 1}},
                           {'id': 'task', 'name': 'Run guarded ' + name,
                            'env': {'GITHUB_TOKEN': '${{ github.token }}', **(env or {})},
                            'run': 'python3 tools/compatibility/cycle.py ' + name}]}
        if needs:
            value['needs'] = list(needs)
        if outputs:
            value['outputs'] = {key: '${{ steps.task.outputs.' + key + ' }}' for key in outputs}
        jobs[name] = value

    job('scan', f"{base} && (github.event_name == 'workflow_dispatch' || ({opt}))", 5,
        grants={'contents': 'read', 'actions': 'read'}, outputs=('releases', 'advisories', 'room', 'attention'))
    job('save', daily, 3, needs=('scan',), grants={'contents': 'write'},
        env={'ROOM': '${{ needs.scan.outputs.room }}', 'RELEASES': '${{ needs.scan.outputs.releases }}', 'ADVISORIES': '${{ needs.scan.outputs.advisories }}'},
        outputs=('plan', 'target'))
    job('notify', reports + " && needs.save.outputs.plan != ''", 2, needs=('save',),
        grants={'contents': 'read', 'issues': 'write'}, env={'PLAN': '${{ needs.save.outputs.plan }}'}, outputs=('receipt',))
    job('acknowledge', reports, 2, needs=('save', 'notify'), grants={'contents': 'write', 'issues': 'read'},
        env={'PLAN': '${{ needs.save.outputs.plan }}', 'RECEIPT': '${{ needs.notify.outputs.receipt }}'})
    jobs['attention'] = {
        'needs': ['scan', 'save'],
        'if': ("${{ " + daily + " && (needs.scan.outputs.attention == 'yes' || "
               "(needs.save.outputs.target != '' && needs.scan.outputs.room != 'yes')) }}"),
        'permissions': {}, 'runs-on': 'ubuntu-24.04', 'timeout-minutes': 1,
        'steps': [{'run': 'echo "::error::Review the compatibility scan for health signals or a deferred comparison."\nexit 1'}]}
    for backend, host in [('bichon', bichon_workflow), ('mail-archiver', mail_archiver_workflow),
                          ('open-archiver', open_archiver_workflow)]:
        comparison = host.expected_workflow()['jobs']['comparison']
        comparison.update(needs=['scan', 'save', 'acknowledge'],
                          env={'CYCLE_TARGET': '${{ needs.save.outputs.target }}'})
        comparison['if'] = ("${{ " + daily + " && vars.MAILBURROW_MONITOR == 'compare' && "
                            "needs.scan.outputs.room == 'yes' && startsWith(needs.save.outputs.target, '" + backend + "/') }}")
        jobs[backend] = comparison
    return {'name': 'Backend compatibility cycle',
            'on': {'workflow_dispatch': {}, 'schedule': [{'cron': DAILY}, {'cron': WEEKLY}]},
            'permissions': permissions,
            'env': {'CYCLE_LEVEL': '${{ vars.MAILBURROW_MONITOR }}', 'FREE_ACTIONS_SHA': '${{ vars.MAILBURROW_FREE_ACTIONS_SHA }}'},
            'concurrency': {'group': 'backend-compatibility-dry-run', 'cancel-in-progress': False}, 'jobs': jobs}


def authorize(env, event):
    sha = env.get('GITHUB_SHA', '')
    require(env.get('GITHUB_WORKFLOW_REF') == f'{state.REPOSITORY}/.github/workflows/{NAME}@refs/heads/main'
            and env.get('GITHUB_WORKFLOW_SHA') == sha and re.fullmatch(discover.SHA_PATTERN, sha)
            and re.fullmatch('[1-9][0-9]{0,19}', env.get('GITHUB_RUN_ID', '')), 'Wrong cycle source')
    if env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch':
        workflow.authorize_context(env, event)
        from compatibility.entrypoints import monitor_event
        monitor_event(event, 'preview')
        return 'preview'
    require(env.get('GITHUB_EVENT_NAME') == 'schedule' and event.get('schedule') in (DAILY, WEEKLY)
            and not event.get('inputs') and env.get('FREE_ACTIONS_SHA') == sha
            and env.get('CYCLE_LEVEL') in LEVELS, 'Schedule disabled')
    require(all(env.get(k) == v for k, v in workflow.CONTEXT.items() if k != 'GITHUB_EVENT_NAME')
            and env.get('GITHUB_ACTOR') == workflow.OWNER, 'Wrong schedule owner')
    repo = event['repository']
    require(repo['id'] == state.REPOSITORY_ID and repo['private'] is False and repo['full_name'] == state.REPOSITORY
            and repo['owner']['id'] == state.OWNER_ID and repo['default_branch'] == 'main', 'Wrong schedule repository')
    return 'weekly' if event['schedule'] == WEEKLY else env['CYCLE_LEVEL']


def comparison_mode(env, event, backend):
    require(authorize(env, event) == 'compare', 'Comparison disabled')
    target = env.get('CYCLE_TARGET')
    for pin in watchdog.candidate_pins()[backend]:
        if target == f"{backend}/{pin['version']}/{pin['release_id']}":
            return pin['version']
    raise ValueError('Unreviewed comparison')


def output(env, name, value):
    require(isinstance(value, str) and '\n' not in value and '\r' not in value, 'Invalid output')
    with Path(env['GITHUB_OUTPUT']).open('a', encoding='utf-8') as stream:
        stream.write(name + '=' + value + '\n')


def summary(env, text):
    require(len(text.encode()) <= 8192, 'Summary limit')
    with Path(env['GITHUB_STEP_SUMMARY']).open('a', encoding='utf-8') as stream:
        stream.write(text + '\n')


def next_release(snapshot, manifest, env, now):
    baseline = discover.reviewed_baseline()
    pending = []
    for source in snapshot['state']['sources']:
        if source['last_error'] or not source['last_success']:
            continue
        for item in source['candidates']:
            if (discover.report_status(item, baseline) == 'pending'
                    and item['last_seen'] == source['last_success']['at']):
                pending.append((item['first_seen'], source['backend_id'], item['release_id'], item))
    if not pending:
        return None, ''
    _, backend, identity, item = min(pending)
    plan = report.make_plan(snapshot, manifest, env, backend, identity, now)
    version = watchdog.matched_version(backend, item, watchdog.candidate_pins())
    return plan, f'{backend}/{version}/{identity}' if version else ''


def budget(token, now, run_id):
    client = discover.GitHubSource(token)
    minutes = 0
    failed = 0
    for path in sorted((ROOT / '.github/workflows').glob('backend-compatibility-*.yml')):
        row = watchdog.activity(client, path.name, now, exclude=run_id if path.name == NAME else None)
        require(row['active'], 'Inactive workflow')
        minutes += row['estimated_job_minutes']
        failed += row['unsuccessful']
    return minutes, failed


def scan(env, level, store, advisory_store, manifest, stamp):
    token = env['GITHUB_TOKEN']
    before = store.read()
    prior = advisory_store.read()
    selected = list(validate.BACKENDS)
    minutes, failed = budget(token, discover._timestamp_value(stamp), int(env['GITHUB_RUN_ID']))
    summary(env, f'## Compatibility cycle\n\nMode `{level}`. Estimated prior seven-day usage {minutes} of '
                 f'{watchdog.CAP} job minutes. {failed} unsuccessful runs. Billing is not verified by this estimate.')
    require(minutes + 13 <= watchdog.CAP, 'Insufficient weekly headroom')
    releases = discover.poll(manifest, before['state'], discover.GitHubSource(token), stamp)
    polls = monitor.advisories.poll(manifest, monitor.advisories.GitHubAdvisories(token), stamp, selected)
    if level == 'weekly':
        rows = watchdog.queues(before['state'], prior['state'], manifest, stamp)
        watchdog.compare_live(rows, before['state'], releases, polls)
        for row in rows:
            summary(env, f"- {row['backend_id']} pending {row['pending_reports']}, signals {', '.join(row['reasons']) or 'none'}")
        if failed:
            summary(env, 'Prior failures remain in the seven-day usage history. Review the original runs.')
            print('::warning::Prior compatibility runs were unsuccessful. See the seven-day history in the summary.')
        return any(row['reasons'] for row in rows)
    result = monitor.assessment({'state': releases}, manifest, polls, monitor.WorkflowSource(token).inspect(),
                                stamp, selected, prior)
    for row in result['discovery']['sources']:
        summary(env, f"- {row['backend_id']} pending {row['pending_reports']}, overdue {row['overdue_reports']}, "
                     f"signals {', '.join(row['reasons']) or 'none'}")
    summary(env, "Health signals " + (', '.join(result['reasons']) or 'none'))
    attention = bool(result['reasons'])
    if any(row['pending_reports'] for row in result['discovery']['sources']):
        print('::notice::New or changed releases await review. See the compatibility summary.')
    if level == 'preview':
        summary(env, 'Read only. No state, issue or comparison was requested.')
        return attention
    release = state.make_proposal(before, releases, manifest, env, selected, stamp)
    advisory = history.make_proposal(prior, polls, manifest, env, selected, stamp)
    output(env, 'releases', state.encode_proposal(release))
    output(env, 'advisories', state.encode_proposal(advisory))
    room = minutes + 13 + 25 <= watchdog.CAP
    output(env, 'room', 'yes' if room else 'no')
    output(env, 'attention', 'yes' if attention else 'no')
    return False


def save(env, level, store, advisory_store, manifest, stamp):
    releases, advisories = (state.decode_proposal(env[key]) for key in ('RELEASES', 'ADVISORIES'))
    for proposal in (releases, advisories):
        require(proposal['backends'] == sorted(validate.BACKENDS), 'All sources required')
    state.validate_proposal(releases, manifest, env, stamp)
    history.validate_proposal(advisories, manifest, env, stamp)
    head = store.publish(releases, env, stamp)
    advisory_store.publish(advisories, env, stamp)
    summary(env, 'Saved release and advisory history on their dedicated branches.')
    snapshot = store.read()
    require(snapshot['head'] == head, 'Discovery changed')
    plan, target = next_release(snapshot, manifest, env, stamp)
    if plan:
        summary(env, f"Oldest listed pending release {plan['backend_id']} #{plan['release_id']}.")
        if level == 'compare' and target and env.get('ROOM') != 'yes':
            output(env, 'target', target)
            summary(env, 'Insufficient comparison headroom. Release remains pending for another cycle.')
            return
        if level != 'observe':
            output(env, 'plan', report.encode(plan))
            if level == 'compare' and target:
                output(env, 'target', target)
                summary(env, f'Reviewed comparison target `{target}`. Check the comparison job for execution and cleanup.')


def run(env, task):
    workflow.check_policy()
    level = authorize(env, validate.load_json(env['GITHUB_EVENT_PATH']))
    require(task == 'scan' or (task == 'save' and level in LEVELS)
            or (task in ('notify', 'acknowledge') and level in ('report', 'compare')), 'Stage disabled')
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    require(head == env['GITHUB_SHA'], 'Wrong checkout')
    token = env['GITHUB_TOKEN']
    manifest = validate.load_json(ROOT / 'config/backend-compatibility.json')
    store = state.StateStore(state.StateClient(token, writer=task in ('save', 'acknowledge')), manifest)
    advisory_store = history.AdvisoryStore(history.AdvisoryStateClient(token, writer=task == 'save'), manifest)
    require(store.head('main') == head, 'Stale run')
    stamp = datetime.now(timezone.utc).strftime(watchdog.STAMP)
    if task == 'scan':
        attention = scan(env, level, store, advisory_store, manifest, stamp)
        if attention:
            print('::error::Review the compatibility summary for scan or workflow health signals.')
        return int(attention)
    if task == 'save':
        save(env, level, store, advisory_store, manifest, stamp)
    else:
        plan = report.decode(env['PLAN'])
        client = report.IssueClient(token, writer=task == 'notify')
        if task == 'notify':
            receipt = report.publish(plan, store, client, env, stamp)
            output(env, 'receipt', report.encode(receipt))
            summary(env, f"Verified GitHub delivery to issue #{receipt['issue_number']}. Personal receipt remains unverified.")
        else:
            receipt = report.decode(env['RECEIPT'])
            require(receipt['plan'] == plan, 'Delivery mismatch')
            report.acknowledge(receipt, store, client, env, stamp)
            summary(env, 'Acknowledged release delivery only. Compatibility is untested.')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(run(os.environ, sys.argv[1]))
    except Exception:
        print('::error::Compatibility cycle stopped. Check workflow policy, source, usage and delivery state before retrying.')
        raise SystemExit(1)
