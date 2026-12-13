"""Local Open Archiver upgrade rehearsal with a single fictional archive."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import bichon_upgrade, open_archiver_recipe as recipe, upgrade_control

TARGET = '0.7.0'
DATA = '/var/data/open-archiver'
require = recipe.require


class Server(recipe.preflight.Sandbox):
    def __init__(self, archive, settings):
        super().__init__(archive.docker, settings, allow_candidate=settings['version'] == TARGET)
        self.archive = archive

    def mount_args(self, role, mounts):
        if role not in ('app', 'transport'):
            return super().mount_args(role, mounts)
        self.archive.verify()
        # Keep the RAM mount alive via the restricted read-only transport between apps.
        rest = [m for m in mounts if not m.startswith(DATA + ':')]
        spec = 'type=volume,volume-nocopy,src=' + self.archive.name + ',dst=' + DATA
        return super().mount_args(role, rest) + ['--mount', spec + (',readonly' if role == 'transport' else '')]

    def mounts_valid(self, role, mounts):
        if role not in ('app', 'transport'):
            return super().mounts_valid(role, mounts)
        volumes = [m for m in mounts if m['Type'] != 'tmpfs']
        return (len(volumes) == 1 and volumes[0]['Type'] == 'volume' and volumes[0]['Name'] == self.archive.name
                and volumes[0]['Destination'] == DATA and volumes[0]['RW'] is (role == 'app')
                and (role != 'transport' or len(mounts) == 1))

    def create(self, role, environment, mounts=(), command=(), *, entrypoint=None):
        if role == 'app':
            self.launch = (dict(environment), tuple(mounts), command)
        super().create(role, environment, mounts, command, entrypoint=entrypoint)


def inventory(server):
    # Compare encrypted bytes independently of the API. Reject unexpected links or files.
    script = r"""
const fs=require('fs'), crypto=require('crypto'), root='/var/data/open-archiver/fixture';
const hash=crypto.createHash('sha256');
for (const [folder, count] of [['messages',60],['attachments',9]]) {
  const dir=root+'/'+folder;
  if (!fs.lstatSync(dir).isDirectory()) process.exit(1);
  const files=fs.readdirSync(dir).sort();
  if (files.length!==count) process.exit(1);
  for (const name of files) {
    const path=dir+'/'+name, stat=fs.lstatSync(path);
    if (!stat.isFile() || !stat.size || stat.size>2097152) process.exit(1);
    hash.update(JSON.stringify([folder,name,stat.size])).update(fs.readFileSync(path));
  }
}
process.stdout.write(hash.digest('hex'));
"""
    digest = server.docker.call('exec', server.ids['app'], 'node', '-e', script)
    require(re.fullmatch(rb'[0-9a-f]{64}', digest), 'archive_inventory_refused')
    return digest


def run(flutter):
    settings = recipe.preflight.config()
    selected = recipe.selected_settings(settings, TARGET)
    docker = recipe.Docker()

    def fingerprint():
        return recipe.contracts.digest({'inputs': recipe.execution_inputs(settings, TARGET),
            'upgrade': [recipe.contracts.byte_digest(Path(path).read_bytes())
                        for path in (__file__, upgrade_control.__file__, bichon_upgrade.__file__)]})

    inputs = fingerprint()
    recipe.preflight.images(docker, settings)
    recipe.preflight.images(docker, selected, allow_candidate=True)
    archive = bichon_upgrade.Archive(docker)
    with archive.allocated():
        old, new = Server(archive, settings), Server(archive, selected)
        try:
            old.start()
            context = recipe.seed(old, recipe.fixtures.data())
            original = inventory(old)
            require(recipe.check_adapter(old, context, flutter) == recipe.phase_receipt(settings), 'baseline_failed')
            require(fingerprint() == inputs and inventory(old) == original, 'baseline_changed')
            # The pinned pnpm/concurrently supervisor exits 1 on Docker stop. Record
            # interruption explicitly. This path cannot attest a graceful shutdown.
            exit_code = upgrade_control.stop_app(old, recipe.preflight.LABEL, settings['images']['app'],
                                                 accepted_exits=(0, 1, 143))
            new.ids.update({key: old.ids[key] for key in ('database', 'transport', 'cache', 'search')})
            new.deadline = time.monotonic() + selected['readiness_seconds']
            new.create('app', *old.launch)
            new.verify_app()
            require(inventory(new) == original, 'migration_changed_files')
            require(recipe.check_adapter(new, dict(context, server_version=TARGET), flutter)
                    == recipe.phase_receipt(selected), 'candidate_failed')
            require(inventory(new) == original and fingerprint() == inputs, 'candidate_changed')
        finally:
            try:
                new.cleanup()
            finally:
                old.cleanup()
    return {'schema_version': 1, 'scope': 'local_open_archiver_upgrade', 'status': 'sampled_upgrade_passed',
            'versions': [settings['version'], TARGET], 'inputs_digest': inputs, 'preserved_files': 69,
            'baseline_exit_code': exit_code, 'shutdown': 'interrupted' if exit_code == 1 else 'stopped',
            'cleanup': 'completed', 'compatibility': 'untested'}


def main(argv=None):
    return upgrade_control.execute(run, __doc__, '0.6.2', TARGET, argv)


if __name__ == '__main__':
    raise SystemExit(main())
