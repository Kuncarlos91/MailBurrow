"""Pinned candidate image inspection without starting Open Archiver."""
import argparse
import io
import json
from pathlib import Path
import re
import signal
import sys
import tarfile
import uuid
if not __package__: sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import open_archiver_preflight as base
r, c, m = base.runtime, base.contracts, base.metadata
EXPECTED = {'image': 'logiclabshq/open-archiver@sha256:5d48dacd775e62e6b2afd3d7036db35f8c503bf37c206c3b42cf0b4cb6eca00e', 'image_config': 'sha256:8522ff8344ef0235bb05aee6e312fcd93e97170bcb00e66b9a90e0c3b53cbf3f', 'schema_version': 1, 'backend_id': 'open-archiver', 'version': '0.7.0', 'source_commit': '545813b558d03690ee242e72cf594fe63b723c56', 'platform': 'linux/amd64', 'node_version': '22.23.5', 'migration_count': 48, 'assets': {'package': 'sha256:153ecc73e1aa9783ca8c12743ca86f75b0c59300a824ef5b639eb75837b82219', 'entrypoint': 'sha256:91ecf0c22c4d9ae9efaba1f7e61b606a97b2e1b733e59af4e1b4f40f13c3d268', 'journal': 'sha256:834546774e9d9bcd3a26a7c6269bf5c3bba9c1a1c0dfd9c72ba798b8640a3f2d'}}
CONFIG = m.ROOT / 'config/open-archiver-image-candidate.json'
LABEL = 'org.mailburrow.open-archiver-image-inspection'
PATHS = {'package':'/app/package.json','entrypoint':'/usr/local/bin/docker-entrypoint.sh','journal':'/app/packages/backend/src/database/migrations/meta/_journal.json'}


def config():
    value=m.load_json(CONFIG)
    r.require(c.digest(value)==c.digest(EXPECTED),'image_candidate_identity_refused')
    schema=m.load_json(m.ROOT/'config/open-archiver-contract-candidate.json')
    r.require(schema['source_commit']==value['source_commit'] and schema['version']==value['version'],'image_candidate_source_drift')
    return value


def asset(raw, path):
    r.require(len(raw)<=256*1024,'image_asset_capacity')
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as archive:
        members=archive.getmembers()
        r.require(len(members)==1 and members[0].isreg() and members[0].name==Path(path).name and 0<members[0].size<=65536,'image_asset_refused')
        return archive.extractfile(members[0]).read(65537)


def inspect(docker, value):
    r.require(c.digest(value)==c.digest(config()),'image_candidate_identity_refused')
    docker.call('pull','--platform',value['platform'],value['image'],timeout=180)
    image=docker.inspect('image',value['image']); cfg=image['Config']
    r.require(image['Id']==value['image_config'] and image['Os']=='linux' and image['Architecture']=='amd64' and
              cfg['Entrypoint']==['docker-entrypoint.sh'] and cfg['Cmd']==['pnpm','docker-start:oss'] and
              'NODE_VERSION='+value['node_version'] in cfg['Env'],'image_candidate_metadata_refused')
    nonce=uuid.uuid4().hex; name='mailburrow-oa-image-'+nonce
    def owned():
        obj=docker.inspect('container',name)
        r.require(obj['Name']=='/'+name and obj['Config']['Labels'].get(LABEL)==nonce and obj['Config']['Image']==value['image'] and obj['Image']==value['image_config'] and re.fullmatch('[0-9a-f]{64}',obj['Id']) is not None,'image_inspection_ownership_refused')
        return obj
    try:
        proxies=[arg for key in base.PROXIES for arg in ('--env',key+'=')]
        docker.call('container','create','--name',name,'--label',LABEL+'='+nonce,'--platform',value['platform'],'--pull','never',
                    '--network','none','--user','1000:1000','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                    '--no-healthcheck','--log-driver','none','--memory','64m','--cpus','0.25','--pids-limit','16','--ulimit','core=0',
                    *proxies,'--entrypoint','/bin/true',value['image'],timeout=120)
        obj=owned(); host=obj['HostConfig']; env=dict(row.split('=',1) for row in obj['Config']['Env'])
        r.require(obj['State']['Status']=='created' and not obj['State']['Running'] and obj['Config']['User']=='1000:1000' and
                  host['NetworkMode']=='none' and not host['Binds'] and not host['PortBindings'] and not obj['Mounts'] and
                  host['ReadonlyRootfs'] and not host['Privileged'] and host['CapDrop']==['ALL'] and not host['CapAdd'] and
                  'no-new-privileges' in host['SecurityOpt'] and all(env.get(k)=='' for k in base.PROXIES),'image_inspection_isolation_refused')
        contents={key:asset(docker.call('container','cp',obj['Id']+':'+path,'-'),path) for key,path in PATHS.items()}
        r.require({key:c.byte_digest(raw) for key,raw in contents.items()}==value['assets'],'image_candidate_assets_refused')
        package=m.decode_json(contents['package']);journal=m.decode_json(contents['journal'])
        r.require(package['version']==value['version'] and len(journal['entries'])==value['migration_count'] and journal['entries'][-1]['tag']=='0047_keen_shotgun','image_candidate_release_refused')
    finally:
        if docker.call('container','ls','-aq','--filter','name=^/'+name+'$').strip():
            obj=owned();docker.call('container','rm','--force','--volumes',obj['Id'])
        r.require(not docker.call('container','ls','-aq','--filter','name=^/'+name+'$').strip(),'image_inspection_cleanup_failed')
    return {'status':'image_checks_passed','candidate':value,'container_started':False,'cleanup':'completed','compatibility':'untested','candidate_version_tested':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--inspect',action='store_true');args=parser.parse_args(argv)
    previous={}
    try:
        if args.inspect:
            def interrupted(signum,frame): raise r.RecipeError('interrupted')
            for sig in (signal.SIGTERM,signal.SIGINT): previous[sig]=signal.signal(sig,interrupted)
        value=config()
        result=inspect(r.Docker(),value) if args.inspect else {'status':'not_executed','candidate':value,'compatibility':'untested','candidate_version_tested':False}
        print(json.dumps(result,sort_keys=True));return 0
    except (r.RecipeError,OSError,ValueError,TypeError,KeyError,tarfile.TarError):
        print(json.dumps({'status':'infrastructure_failed','error':'image_candidate_inspection_refused','compatibility':'untested'}));return 1
    finally:
        for sig,handler in previous.items():signal.signal(sig,handler)
if __name__=='__main__':raise SystemExit(main())
