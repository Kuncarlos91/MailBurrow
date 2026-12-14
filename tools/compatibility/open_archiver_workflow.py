"""Owner-operated public Linux execution of the fixed fictional Open Archiver recipe."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import time
import sys
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import open_archiver_recipe as recipe, contracts, validate as metadata, workflow, sampled_publication

runtime = recipe.runtime
ROOT = metadata.ROOT

WORKFLOW_NAME = 'backend-compatibility-open-archiver.yml'
MODES = ('0.7.0', 'baseline-control')
FLUTTER = 'subosito/flutter-action@1a449444c387b1966244ae4d4f8c696479add0b2'
RECORD = 'mailburrow-open-archiver-workflow.json'
# Cleanup uses fixed reviewed identities even if a tracked config drifts mid-run.
IMAGE_CONFIGS = {row['image']: row['image_config'] for row in recipe.preflight.EXPECTED['images'].values()}
IMAGE_CONFIGS[recipe.open_archiver_image.EXPECTED['image']] = recipe.open_archiver_image.EXPECTED['image_config']
ROLE_IMAGES = {role: {row['image']} for role,row in recipe.preflight.EXPECTED['images'].items()}
ROLE_IMAGES['app'].add(recipe.open_archiver_image.EXPECTED['image'])
SETTLE_SECONDS = 30



def expected_workflow():
    policy = {
        'name': 'Open Archiver adapter comparison',
        'on': {'workflow_dispatch': {'inputs': {'mode': {
            'description': 'Fixed reviewed candidate or identical-image control',
            'required': True, 'type': 'choice', 'default': '0.7.0', 'options': list(MODES),
        }}}},
        'permissions': {'contents': 'read'},
        'concurrency': {'group': 'backend-compatibility-open-archiver', 'cancel-in-progress': False},
        'jobs': {'comparison': {
            'if': '${{ ' + workflow.GUARD + ' }}', 'runs-on': 'ubuntu-24.04',
            'timeout-minutes': 25, 'permissions': {'contents': 'read'},
            'steps': [
                {'name': 'Check out run source', 'uses': workflow.CHECKOUT,
                 'with': {'persist-credentials': False, 'ref': '${{ github.sha }}', 'fetch-depth': 1}},
                {'name': 'Validate owner, source and workflow policy',
                 'run': 'python3 tools/compatibility/open_archiver_workflow.py --prepare'},
                {'name': 'Set up Flutter', 'uses': FLUTTER,
                 'with': {'flutter-version': '3.47.8', 'channel': 'stable', 'cache': False}},
                {'name': 'Resolve locked dependencies', 'run': 'flutter pub get --enforce-lockfile'},
                {'name': 'Run fixed fictional adapter checks',
                 'run': 'python3 tools/compatibility/open_archiver_workflow.py --run'},
                {'name': 'Verify owned resource cleanup', 'if': '${{ always() }}',
                 'run': 'python3 tools/compatibility/open_archiver_workflow.py --cleanup'},
            ],
        }},
    }

    return sampled_publication.attach_policy(policy, 'open-archiver')


def context(environment, *, check_source=True):
    event = metadata.load_json(environment['GITHUB_EVENT_PATH'])
    if environment.get('GITHUB_EVENT_NAME') == 'schedule':
        from compatibility import cycle
        mode = cycle.comparison_mode(environment, event, 'open-archiver')
    else:
        workflow.authorize_context(environment, event)
        if 'backend' in event.get('inputs', {}):
            from compatibility.entrypoints import test_event
            event = test_event(event, 'open-archiver')
        try:
            mode, _ = sampled_publication.inputs(event, MODES)
        except ValueError:
            recipe.require(False, 'mode_refused')
    recipe.require(re.fullmatch('[1-9][0-9]{0,19}', environment.get('GITHUB_RUN_ID', '')) is not None, 'run_identity_refused')
    if check_source:
        workflow.check_policy()
        head = runtime.execute(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
        recipe.require(head == environment['GITHUB_SHA'], 'source_refused')
        # Dependencies/build outputs may be ignored; all tracked inputs must match.
        recipe.require(not runtime.execute(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=ROOT).strip(), 'dirty_source_refused')
    return mode


def temporary_root(environment):
    value = Path(environment['RUNNER_TEMP'])
    recipe.require(value.is_absolute() and value.is_dir() and not value.is_symlink() and value.resolve() == value, 'temporary_root_refused')
    return value


def binding(environment, mode):
    return {'schema_version': 1, 'run_id': environment['GITHUB_RUN_ID'],
            'source_sha': environment['GITHUB_SHA'], 'mode': mode}


def private_path(path, *, directory=False):
    details = path.lstat()
    recipe.require((stat.S_ISDIR(details.st_mode) if directory else stat.S_ISREG(details.st_mode)) and
                   details.st_uid == os.getuid() and stat.S_IMODE(details.st_mode) == (0o700 if directory else 0o600), 'private_path_refused')


def read_record(environment, mode):
    root = temporary_root(environment)
    path = root / RECORD
    if not path.exists() and not path.is_symlink(): return None
    private_path(path)
    value = metadata.load_json(path)
    recipe.require(isinstance(value, dict) and set(value) == {*binding(environment, mode), 'scope', 'state'}, 'record_refused')
    recipe.require(all(type(value[key]) is type(expected) and value[key] == expected for key, expected in binding(environment, mode).items()), 'record_binding_refused')
    recipe.require(isinstance(value['scope'], str) and re.fullmatch('[0-9a-f]{32}', value['scope']) is not None and value['state'] in ('prepared', 'running'), 'record_refused')
    directory = root / ('mailburrow-open-archiver-' + value['scope'])
    private_path(directory, directory=True)
    return value, directory


def prepare(environment):
    mode = context(environment)
    root = temporary_root(environment)
    path = root / RECORD
    # Exclusive creation also refuses a stale record or a symlink.
    with path.open('x', encoding='utf-8') as stream:
        path.chmod(0o600)
        scope = uuid.uuid4().hex
        directory = root / ('mailburrow-open-archiver-' + scope)
        directory.mkdir(mode=0o700)
        json.dump({**binding(environment, mode), 'scope': scope, 'state': 'prepared'}, stream)
    print(f'Open Archiver workflow prepared. Mode: {mode}. Source: {environment["GITHUB_SHA"]}.')
    return 0


def scoped_docker(environment, directory):
    docker = recipe.Docker()
    # Public anonymous pulls; no host credential-helper/config inheritance.
    docker.env = runtime.adapter_environment()
    docker.env['DOCKER_CONFIG'] = str(directory / 'docker-config')
    return docker


def cleanup_scope(docker, scope):
    recipe.require(isinstance(scope, str) and re.fullmatch('[0-9a-f]{32}', scope) is not None, 'run_scope_refused')
    selector = 'label=' + recipe.RUN_LABEL + '=' + scope
    def containers():
        rows = docker.call('container', 'ls', '-aq', '--no-trunc', '--filter', selector).decode().splitlines()
        recipe.require(len(rows) <= 10 and len(rows) == len(set(rows)) and
                       all(re.fullmatch('[0-9a-f]{64}', row) for row in rows), 'cleanup_inventory_refused')
        return rows
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        owned = []
        for identity in containers():
            details = docker.inspect('container', identity)
            labels = details['Config']['Labels']; nonce = labels.get(recipe.preflight.LABEL, '')
            name = details['Name']; image = details['Config']['Image']
            role = next((role for role in ROLE_IMAGES if name == '/mailburrow-oa-' + str(nonce) + '-' + role), None)
            recipe.require(isinstance(nonce, str) and re.fullmatch('[0-9a-f]{32}', nonce) is not None and
                           labels.get(recipe.RUN_LABEL) == scope and details['Id'] == identity and role is not None and
                           image in ROLE_IMAGES[role] and details['Image'] == IMAGE_CONFIGS[image], 'cleanup_ownership_refused')
            owned.append((role, identity))
        # Refuse the entire inventory before deleting anything. Namespace holder last.
        for role in ('app', 'search', 'cache', 'transport', 'database'):
            for actual_role, identity in owned:
                if actual_role == role: docker.call('container', 'rm', '--force', '--volumes', identity)
        if time.monotonic() >= deadline:
            recipe.require(not containers(), 'cleanup_failed')
            return
        time.sleep(0.25)


def cleanup(environment):
    # Cleanup remains available after tracked-input drift; event/run ownership still applies.
    mode = context(environment, check_source=False)
    owned = read_record(environment, mode)
    if owned is None: return 0
    value, directory = owned
    if value['state'] == 'running':
        docker = scoped_docker(environment, directory)
        cleanup_scope(docker, value['scope'])
    shutil.rmtree(directory)
    (temporary_root(environment) / RECORD).unlink()
    return 0


def expected_result(settings, mode):
    recipe.require(mode in MODES, 'mode_refused')
    candidate = None if mode == 'baseline-control' else mode
    selected = recipe.selected_settings(settings, candidate)
    phases = {'baseline': recipe.phase_receipt(settings),
              'candidate' if candidate else 'identical_image_control': recipe.phase_receipt(selected)}
    return {'schema_version': 3, 'backend_id': 'open-archiver', 'status': 'adapter_checks_passed',
            'scope': recipe.CANDIDATE_SCOPE if candidate else recipe.SCOPE, 'version': settings['version'],
            'candidate_version': candidate, 'inputs_digest': recipe.execution_inputs(settings, candidate), 'phases': phases,
            'structural_review': recipe.open_archiver_contracts.review()['comparison'] if candidate else None,
            'cleanup': 'completed', 'compatibility': 'untested', 'candidate_version_tested': candidate is not None}


def write_summary(environment, mode, passed):
    # Render only constants, validated source/mode and known public digests.
    # Raw child output, including failure reports, never reaches logs or summaries.
    from compatibility import results
    receipt = expected_result(recipe.preflight.config(), mode) if passed else None
    summary = results.markdown(results.build_report('open-archiver', mode, environment['GITHUB_SHA'], receipt))
    if passed:
        summary += '\nBoth phases verified a restricted reader before expiry and HTTP 401 after expiry with the original key record intact.\n'
    summary += '\nIndependent owned-container and temporary-data cleanup verified.\n'
    root = temporary_root(environment)
    path = Path(environment['GITHUB_STEP_SUMMARY'])
    recipe.require(path.is_absolute() and path.resolve().is_relative_to(root) and not path.is_symlink() and path.is_file(), 'summary_path_refused')
    with path.open('a', encoding='utf-8') as stream: stream.write(summary)


def failure_detail(raw):
    # Never interpolate child-provided prose, exception text, paths or service output.
    try:
        value = metadata.decode_json(raw)
        for phase in ('baseline', 'candidate', 'identical_image_control'):
            for stage in ('inputs', 'execution', 'startup', 'fixture', 'expiry', 'adapter'):
                if value == {'status': 'infrastructure_failed', 'compatibility': 'untested',
                             'error': 'open_archiver_adapter_failed', 'phase': phase, 'stage': stage,
                             'baseline_passed': phase != 'baseline'}:
                    return phase + '/' + stage
    except (ValueError, TypeError, UnicodeError):
        pass
    return 'unclassified'


def run(environment):
    mode = context(environment)
    owned = read_record(environment, mode)
    recipe.require(owned is not None and owned[0]['state'] == 'prepared', 'prepared_run_required')
    value, directory = owned
    settings = recipe.preflight.config()
    expected = expected_result(settings, mode)
    child_environment = runtime.adapter_environment()
    (directory / 'docker-config').mkdir(mode=0o700)
    child_environment.update(TMPDIR=str(directory), TMP=str(directory), TEMP=str(directory),
                             DOCKER_CONFIG=str(directory / 'docker-config'), MAILBURROW_OA_RUN_SCOPE=value['scope'])
    args = [sys.executable, str(ROOT / 'tools/compatibility/open_archiver_recipe.py'), '--run']
    if mode != 'baseline-control': args += ['--candidate', mode]
    value['state'] = 'running'
    # Commit the running marker atomically before creating any resources.
    pending = directory / 'running.json'
    with pending.open('x', encoding='utf-8') as stream:
        pending.chmod(0o600)
        json.dump(value, stream)
    pending.replace(temporary_root(environment) / RECORD)
    passed = False
    try:
        status, raw = runtime.execute_result(args, timeout=900, env=child_environment, cwd=ROOT)
        if status == 0:
            observed = metadata.decode_json(raw)
            passed = contracts.digest(observed) == contracts.digest(expected)
        if not passed:
            print('Comparison diagnostic: ' + (failure_detail(raw) if status else 'receipt_mismatch'))
        # Recheck tracked source as well as receipt-bound fixtures/adapter inputs.
        context(environment)
        recipe.require(recipe.execution_inputs(settings, None if mode == 'baseline-control' else mode) == expected['inputs_digest'], 'execution_inputs_changed')
    finally:
        cleanup(environment)
    write_summary(environment, mode, passed)
    print(f'Open Archiver mode: {mode}. ' + ('Sampled checks and version-bound receipts verified; compatibility remains untested.' if passed else 'Sampled execution or receipt failed; inspect the fixed recipe locally.'))
    return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for option in ('prepare', 'run', 'cleanup'): group.add_argument('--' + option, action='store_true')
    args = parser.parse_args(argv)
    previous = {}
    try:
        def interrupted(signum, frame): raise runtime.RecipeError('interrupted')
        for signum in (signal.SIGTERM, signal.SIGINT): previous[signum] = signal.signal(signum, interrupted)
        return (prepare if args.prepare else run if args.run else cleanup)(os.environ)
    except (runtime.RecipeError, metadata.ValidationError, OSError, ValueError, KeyError, TypeError):
        print('Open Archiver workflow refused or failed; no compatibility claim was published.')
        return 1
    finally:
        for signum, handler in previous.items(): signal.signal(signum, handler)


if __name__ == '__main__': raise SystemExit(main())
