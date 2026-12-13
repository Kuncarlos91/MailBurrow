"""Shared local upgrade process controls. No hosted entry point."""
import argparse
import json
import re
import shutil
import signal

from compatibility import bichon_recipe as runtime

require = runtime.require


def stop_app(server, label, app, *, accepted_exits=(0, 143)):
    identity = server.ids['app']
    require(re.fullmatch('[0-9a-f]{64}', identity), 'app_identity_refused')
    info = server.docker.inspect('container', identity)
    require(info['Id'] == identity and info['Config']['Labels'].get(label) == server.nonce
            and info['Image'] == app['image_config'] and info['State']['Running'] is True,
            'app_identity_refused')
    server.docker.call('container', 'stop', '--time', '30', identity, timeout=45)
    state = server.docker.inspect('container', identity)['State']
    require(state['Status'] == 'exited' and type(state['ExitCode']) is int and state['ExitCode'] in accepted_exits
            and state['OOMKilled'] is False, 'app_shutdown_failed')
    return state['ExitCode']


def execute(run, description, baseline, candidate, argv):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--flutter', default='flutter')
    args = parser.parse_args(argv)
    if not args.run:
        print(json.dumps({'baseline': baseline, 'candidate': candidate, 'status': 'not_executed'}))
        return 0
    def interrupt(*_):
        raise runtime.RecipeError('interrupted')
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)
    previous = {sig: signal.signal(sig, interrupt) for sig in signals}
    try:
        signal.alarm(1440)
        flutter = shutil.which(args.flutter)
        require(flutter is not None, 'flutter_unavailable')
        print(json.dumps(run(flutter), sort_keys=True))
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, runtime.RecipeError) else 'upgrade_unverified'
        print(json.dumps({'status': 'upgrade_incomplete', 'compatibility': 'untested', 'error': code}))
        return 1
    finally:
        signal.alarm(0)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
