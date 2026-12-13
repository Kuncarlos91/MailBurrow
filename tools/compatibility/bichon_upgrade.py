"""Local, disposable Bichon upgrade rehearsal. No external archive or credentials."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import shutil
import signal
import sys
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import bichon_recipe as recipe, bichon_workflow, contracts

TARGET = '2.4.9'
OPTIONS = {'type': 'tmpfs', 'device': 'tmpfs', 'o': 'uid=1000,gid=1000,mode=0700,size=2147483648'}
require = recipe.require


class Archive:
    """A random, labelled RAM volume held open between two non-overlapping servers."""
    def __init__(self, docker):
        self.docker = docker
        self.nonce = uuid.uuid4().hex
        self.name = 'mailburrow-upgrade-' + self.nonce
        self.password = secrets.token_urlsafe(32)

    def present(self):
        names = self.docker.call('volume', 'ls', '-q', '--filter', 'name=^' + self.name + '$').split()
        require(not names or names == [self.name.encode()], 'volume_identity_refused')
        return bool(names)

    def verify(self):
        value = self.docker.inspect('volume', self.name)
        require(value.get('Name') == self.name and value.get('Driver') == 'local'
                and value.get('Labels') == {recipe.LABEL: self.nonce}
                and value.get('Options') == OPTIONS, 'volume_identity_refused')

    @contextmanager
    def allocated(self):
        require(not self.present(), 'volume_collision')
        try:
            args = [part for k, v in OPTIONS.items() for part in ('--opt', k + '=' + v)]
            self.docker.call('volume', 'create', '--driver', 'local', '--label',
                             recipe.LABEL + '=' + self.nonce, *args, self.name)
            self.verify()
            yield
        finally:
            if self.present():
                self.verify()
                self.docker.call('volume', 'rm', self.name)
                require(not self.present(), 'cleanup_failed')

    @contextmanager
    def opened(self):
        with self.allocated(), container(self, recipe.IMAGE, holder=True):
            yield


class Server(recipe.Sandbox):
    def __init__(self, archive, image, holder, native=False):
        super().__init__(archive.docker, image)
        require(not native or (not holder and image == recipe.CANDIDATES[TARGET]['image']), 'native_target_refused')
        self.native = native
        self.archive = archive
        self.holder = holder

    def data_options(self):
        self.archive.verify()
        mount = 'type=volume,volume-nocopy,src=' + self.archive.name + ',dst=/data'
        if self.holder:
            return ('--mount', mount + ',readonly')
        return ('--mount', mount, '--env', 'BICHON_ENCRYPT_PASSWORD=' + self.archive.password)

    def command(self):
        if self.holder:
            return ('--entrypoint', '/bin/sleep', self.image, '1500')
        if self.native:
            # The certificate and key never leave this disposable volume.
            return ('--env', 'BICHON_ENABLE_REST_HTTPS=true', self.image, '/bin/sh', '-ec',
                    'umask 077; test ! -e /data/key.pem; test ! -e /data/cert.pem; '
                    'openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost '
                    '-addext subjectAltName=IP:127.0.0.1 -keyout /data/key.pem -out /data/cert.pem; '
                    'exec /opt/bichon/bichon-server')
        return super().command()

    def owned(self):
        info = self.docker.inspect('container', self.container)
        require(re.fullmatch(r'[0-9a-f]{64}', info.get('Id') or '')
                and info['Config']['Labels'].get(recipe.LABEL) == self.nonce
                and info['Image'] == bichon_workflow.IMAGE_CONFIGS[self.image]
                and info['State']['Running'] is True, 'server_identity_refused')
        mounts = [m for m in info['Mounts'] if m['Destination'] == '/data']
        require(len(mounts) == 1 and mounts[0]['Type'] == 'volume'
                and mounts[0]['Name'] == self.archive.name and mounts[0]['RW'] is (not self.holder),
                'server_volume_refused')
        return info['Id']

    def stop(self):
        identity = self.owned()
        self.docker.call('container', 'stop', '--time', '30', identity, timeout=45)
        state = self.docker.inspect('container', identity)['State']
        require(state['Status'] == 'exited' and state['ExitCode'] in (0, 143)
                and state['OOMKilled'] is False, 'baseline_shutdown_failed')


@contextmanager
def container(archive, image, holder=False, native=False):
    server = Server(archive, image, holder, native)
    try:
        server.start()
        server.owned()
        yield server
    finally:
        server.cleanup()


class NativeApi(recipe.Api):
    """Two fixed read operations over Bichon's HTTPS listener, entirely inside Docker."""
    def command(self):
        return ['exec', '-i', self.sandbox.container, 'curl', '--disable', '--silent',
                '--noproxy', '*', '--proto', '=https', '--tlsv1.2', '--max-time', '10',
                '--max-filesize', str(recipe.MAX_RESPONSE), '--max-redirs', '0']

    def reject_untrusted(self):
        code, _ = recipe.execute_result(
            ['docker', '--host=unix:///var/run/docker.sock', *self.command(), '--output', '/dev/null',
             'https://127.0.0.1:15630/api/v1/minimal-account-list'],
            env=self.sandbox.docker.env, timeout=15)
        require(code == 60, 'native_trust_check_failed')

    def raw(self, method, path, body=None, token=None):
        require((method, path) in {('GET', '/api/v1/minimal-account-list'),
                                   ('POST', '/api/v1/search-messages')}, 'native_path_refused')
        require(isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{16,512}', token), 'token_shape_refused')
        args = self.command() + ['--cacert', '/data/cert.pem', '--request', method, '--header',
                                 'Authorization: Bearer ' + token, '--header', 'Content-Type: application/json']
        if body is not None:
            args.extend(['--data-binary', '@-'])
        raw = self.sandbox.docker.call(*args, '--write-out', '\n%{http_code} %{ssl_verify_result}',
                                       'https://127.0.0.1:15630' + path, data=body)
        payload, sep, result = raw.rpartition(b'\n')
        require(sep and re.fullmatch(rb'[1-5][0-9]{2} 0', result) and len(payload) <= recipe.MAX_RESPONSE,
                'native_response_invalid')
        return int(result[:3]), payload


def reader_inventory(api, context):
    token = context['reader_token']
    account = int(context['own_account'])
    recipe.bichon_authorization.reader_control(api, token, account)
    status, _ = api.raw('GET', '/api/v1/minimal-account-list', token=context['revoked_reader_token'])
    require(status in (401, 403), 'revocation_not_preserved')
    ids = set()
    for page, size in ((1, 25), (2, 15)):
        query = recipe.bichon_authorization.search_body(account, probe=False)
        query['page'] = page
        data = api.request('POST', '/api/v1/search-messages', query, token)
        require(data['total_items'] == 40 and len(data['items']) == size, 'message_count_changed')
        ids.update(item['id'] for item in data['items'])
    require(len(ids) == 40 and all(isinstance(i, str) and i for i in ids), 'message_ids_invalid')
    return ids


def run(flutter):
    settings = recipe.config()
    docker = recipe.Docker()
    identities = [settings, settings['candidates'][TARGET]]
    def fingerprint():
        return contracts.digest({'recipe': recipe.execution_inputs(recipe.config()),
                                 'upgrade': contracts.byte_digest(Path(__file__).read_bytes()),
                                 'image_configs': bichon_workflow.IMAGE_CONFIGS})
    inputs = fingerprint()
    for identity in identities:
        image = identity['image']
        docker.call('pull', '--platform', 'linux/amd64', image, timeout=180)
        info = docker.inspect('image', image)
        require(info['Id'] == bichon_workflow.IMAGE_CONFIGS[image] and info['Os'] == 'linux'
                and info['Architecture'] == 'amd64' and info['Config']['Labels']['version'] == identity['version'],
                'image_identity_refused')
    archive = Archive(docker)
    receipts = []
    with archive.opened():
        for index, identity in enumerate(identities):
            with container(archive, identity['image']) as server:
                api = recipe.Api(server)
                if index == 0:
                    context = recipe.bootstrap(api, settings['readiness_seconds'])
                    original = reader_inventory(api, context)
                else:
                    # Never bootstrap, reseed or issue a replacement credential after the upgrade.
                    recipe.wait_for(lambda: api.request('GET', '/api/v1/minimal-account-list',
                                                        token=context['reader_token']), settings['readiness_seconds'])
                    require(reader_inventory(api, context) == original, 'message_identity_changed')
                receipt = recipe.check_adapter(server, api, context, flutter, settings)
                require(receipt == recipe.bichon_contracts.expected(identity['image']), 'contract_receipt_invalid')
                require(fingerprint() == inputs, 'execution_inputs_changed')
                receipts.append(receipt['input_digest'])
                server.stop()
        with container(archive, identities[-1]['image'], native=True) as server:
            api = NativeApi(server)
            recipe.wait_for(lambda: api.request('GET', '/api/v1/minimal-account-list',
                                                token=context['reader_token']), settings['readiness_seconds'])
            api.reject_untrusted()
            require(reader_inventory(api, context) == original, 'native_inventory_changed')
            require(fingerprint() == inputs, 'execution_inputs_changed')
            server.stop()
    return {'schema_version': 1, 'scope': 'local_bichon_upgrade', 'versions': [i['version'] for i in identities],
            'status': 'sampled_upgrade_passed', 'compatibility': 'untested', 'cleanup': 'completed',
            'preserved_message_ids': len(original), 'reader_preserved': True, 'revocation_preserved': True,
            'schema_digests': receipts, 'adapter_groups_per_phase': len(recipe.CHECKS),
            'native_https': 'curl_verified_after_restart',
            'faults_per_phase': len(recipe.bichon_faults.CHECKS), 'inputs_digest': inputs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--flutter', default='flutter')
    args = parser.parse_args(argv)
    if not args.run:
        print(json.dumps({'baseline': '2.4.2', 'candidate': TARGET, 'status': 'not_executed'}))
        return 0
    def interrupt(*_):
        raise recipe.RecipeError('interrupted')
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)
    previous = {sig: signal.signal(sig, interrupt) for sig in signals}
    try:
        signal.alarm(1440)
        flutter = shutil.which(args.flutter)
        require(flutter is not None, 'flutter_unavailable')
        print(json.dumps(run(flutter), sort_keys=True))
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, recipe.RecipeError) else 'upgrade_unverified'
        print(json.dumps({'status': 'upgrade_incomplete', 'compatibility': 'untested', 'error': code}))
        return 1
    finally:
        signal.alarm(0)
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == '__main__':
    raise SystemExit(main())
