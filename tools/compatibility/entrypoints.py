"""Two Actions entry points over the fixed, independently guarded operations."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import validate, workflow

MONITOR = 'backend-compatibility-cycle.yml'
TEST = 'backend-compatibility-test.yml'
OPERATIONS = ('preview', 'discovery', 'health', 'release', 'incidents')
require = validate.require


def choice(description, values):
    return dict(description=description, type='choice', required=True, default=values[0], options=list(values))


def flag(description):
    return dict(description=description, type='boolean', required=True, default=False)


def monitor_event(event, operation):
    """Project only the selected operation's inputs into its existing validator."""
    require(isinstance(event, dict) and operation in OPERATIONS, 'Invalid monitor operation')
    raw = event.get('inputs', {})
    require(isinstance(raw, dict) and raw.get('operation', 'preview') == operation
            and set(raw) <= {'operation', 'backend', 'release_id', 'save', 'publish'}, 'Invalid monitor selection')
    backend = raw.get('backend', 'all')
    identity = raw.get('release_id', '')
    require(isinstance(backend, str) and backend in ('all', *validate.BACKENDS), 'Unknown backend')
    for key in ('save', 'publish'):
        value = raw.get(key, False)
        require(type(value) is bool or value in ('true', 'false'), 'Invalid write option')
        if value in (True, 'true'):
            allowed = ('discovery', 'health') if key == 'save' else ('release', 'incidents')
            require(operation in allowed, 'Write option does not apply to this operation')
    if operation != 'release':
        require(identity == '', 'Release ID only applies to release reporting')
    if operation in ('preview', 'incidents'):
        require(backend == 'all', 'This operation covers all backends')
    inputs = {
        'preview': {},
        'discovery': {'backend': backend, 'persist_state': raw.get('save', False)},
        'health': {'backend': backend, 'persist_advisories': raw.get('save', False)},
        'incidents': {'publish': raw.get('publish', False)},
        'release': {'backend': backend, 'release_id': identity, 'publish': raw.get('publish', False)},
    }
    return {**event, 'inputs': inputs[operation]}


def manual_jobs(operation, template):
    """Namespace each job and every needs reference without changing grants."""
    names = {key: operation + '_' + key for key in template['jobs']}

    def rewrite(value):
        if isinstance(value, dict):
            return {key: rewrite(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        if isinstance(value, str) and '${{' in value:
            value = re.sub(r'needs\.([a-z_]+)\.', lambda m: 'needs.' + names[m[1]] + '.', value)
            return value.replace('inputs.persist_state', 'inputs.save').replace('inputs.persist_advisories', 'inputs.save')
        return value

    for key, original in template['jobs'].items():
        job = rewrite(original)
        if 'needs' in job:
            needs = job['needs']
            job['needs'] = [names[n] for n in needs] if isinstance(needs, list) else names[needs]
        require(workflow.GUARD in job['if'], 'Missing owner guard')
        job['if'] = job['if'].replace(workflow.GUARD, workflow.GUARD + f" && inputs.operation == '{operation}'")
        yield names[key], job


def monitor_policy():
    from compatibility import cycle, monitor, incident_workflow, report_workflow
    policy = cycle.expected_workflow()
    policy['name'] = 'Backend Compatibility Monitor'
    policy['run-name'] = "Monitor · ${{ inputs.operation || github.event.schedule }} · ${{ inputs.backend || 'all' }}"

    policy['on']['workflow_dispatch'] = {'inputs': {
        'operation': choice('Operation (preview is read only)', OPERATIONS),
        'backend': choice('Backend (use all for preview or incidents)', ('all', *validate.BACKENDS)),
        'release_id': dict(description='Release only — numeric GitHub release ID', type='string', required=False, default=''),
        'save': flag('Discovery or health only — save history'),
        'publish': flag('Release or incidents only — publish and verify the issue'),
    }}
    scan = policy['jobs']['scan']
    manual = "github.event_name == 'workflow_dispatch'"
    require(manual in scan['if'], 'Missing preview condition')
    scan['if'] = scan['if'].replace(manual, "(" + manual + " && inputs.operation == 'preview')")
    for operation, module in [('discovery', workflow), ('health', monitor), ('release', report_workflow),
                              ('incidents', incident_workflow)]:
        policy['jobs'].update(manual_jobs(operation, module.expected_workflow()))
    return policy


def hosts():
    from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
    return {'bichon': bichon_workflow, 'mail-archiver': mail_archiver_workflow, 'open-archiver': open_archiver_workflow}


def versions(host):
    return sorted((v for v in host.MODES if v != 'baseline-control'),
                  key=lambda v: tuple(map(int, v.split('.'))), reverse=True)


def test_event(event, backend):
    require(isinstance(event, dict) and isinstance(event.get('inputs'), dict), 'Missing test selection')
    raw = event['inputs']
    require(backend in validate.BACKENDS and raw.get('backend') == backend and
            {'backend', 'mode'} <= set(raw) <= {'backend', 'mode', 'publish', 'draft_matrix'}, 'Invalid backend selection')
    host = hosts()[backend]
    mode = versions(host)[0] if raw['mode'] == 'latest-reviewed' else raw['mode']
    require(mode in host.MODES, 'Version not reviewed for selected backend')
    return {**event, 'inputs': {**{k:v for k,v in raw.items() if k != 'backend'}, 'mode': mode}}


def test_policy():
    templates = hosts()
    policy = templates['bichon'].expected_workflow()
    policy['name'] = 'Backend Compatibility Test'
    policy['run-name'] = 'Test · ${{ inputs.backend }} · ${{ inputs.mode }}'

    policy['concurrency']['group'] = 'backend-compatibility-${{ inputs.backend }}'
    inputs = policy['on']['workflow_dispatch']['inputs']
    options = ['latest-reviewed', 'baseline-control']
    for host in templates.values():
        options.extend(v for v in versions(host) if v not in options)
    policy['on']['workflow_dispatch']['inputs'] = {
        'backend': choice('Backend', tuple(templates)),
        'mode': choice('Version for selected backend (latest-reviewed uses the newest reviewed pin)', options),
        'publish': inputs['publish'], 'draft_matrix': inputs['draft_matrix'],
    }
    # A single job keeps skipped backends out of the manual test run.
    policy['jobs']['comparison']['name'] = 'comparison (${{ inputs.backend }})'
    for key, job in policy['jobs'].items():
        for step in job['steps']:
            command = step.get('run', '')
            if command.startswith('python3 tools/compatibility/'):
                stage = command.split('--')[-1] if key == 'comparison' else key
                step['run'] = 'python3 tools/compatibility/entrypoints.py ' + stage
    return policy


def route(stage, env):
    from compatibility import matrix_drafts, sampled_publication
    event = validate.load_json(env['GITHUB_EVENT_PATH'])
    workflow.authorize_context(env, event)
    backend = event['inputs']['backend']
    selected = test_event(event, backend)
    host = hosts()[backend]
    sampled_publication.inputs(selected, host.MODES)
    if stage in ('prepare', 'run', 'cleanup'):
        return host.main(['--' + stage])
    require(stage in ('report', 'matrix'), 'Unknown test operation')
    publisher = sampled_publication if stage == 'report' else matrix_drafts
    return publisher.main(['--backend', backend])


if __name__ == '__main__':
    try:
        raise SystemExit(route(sys.argv[1], os.environ))
    except (ValueError, KeyError, TypeError, OSError):
        print('Test refused. Select latest-reviewed, baseline-control or a reviewed version for this backend.')
        raise SystemExit(1)
