import contextlib
import io
import json
import tarfile
import unittest
from unittest.mock import Mock,patch
from compatibility import open_archiver_image as p


def archive(raw=b'fixture-data',name='package.json',kind=tarfile.REGTYPE):
    output=io.BytesIO()
    with tarfile.open(fileobj=output,mode='w') as tar:
        member=tarfile.TarInfo(name);member.type=kind;member.size=len(raw) if kind==tarfile.REGTYPE else 0
        tar.addfile(member,io.BytesIO(raw) if kind==tarfile.REGTYPE else None)
    return output.getvalue()


class ImageTests(unittest.TestCase):
    def test_offline_preview_never_constructs_docker_or_credits_execution(self):
        with patch.object(p.r,'Docker') as docker,contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(p.main([]),0)
        docker.assert_not_called();value=json.loads(out.getvalue());self.assertEqual(value['status'],'not_executed');self.assertFalse(value['candidate_version_tested'])

    def test_closed_identity_refuses_extra_wrong_type_and_source_drift(self):
        load=p.m.load_json
        for change in ({'version':'0.6.2'},{'migration_count':True},{'extra':1},{'image':'fixture-image'}):
            with patch.object(p.m,'load_json',side_effect=lambda path: {**p.EXPECTED,**change} if path==p.CONFIG else load(path)),self.assertRaises(p.r.RecipeError):p.config()

    def test_schema_source_must_agree(self):
        load=p.m.load_json
        with patch.object(p.m,'load_json',side_effect=lambda path: load(path) if path==p.CONFIG else {'source_commit':'fixture-other','version':'0.7.0'}),self.assertRaises(p.r.RecipeError):p.config()

    def test_tar_regular_single_bounded_asset(self):
        self.assertEqual(p.asset(archive(),'/app/package.json'),b'fixture-data')
        for raw in (archive(name='../package.json'),archive(kind=tarfile.SYMTYPE),archive(b'x'*65537),b'x'*262145):
            with self.assertRaises(p.r.RecipeError):p.asset(raw,'/app/package.json')
        with self.assertRaises(tarfile.TarError):p.asset(b'fixture-bad','/app/package.json')

    def test_image_platform_config_and_command_drift_refused_before_creation(self):
        good={'Id':p.EXPECTED['image_config'],'Os':'linux','Architecture':'amd64','Config':{'Env':['NODE_VERSION=22.23.5'],'Entrypoint':['docker-entrypoint.sh'],'Cmd':['pnpm','docker-start:oss']}}
        import copy
        for field,value in [('Id','fixture-other'),('Architecture','arm64'),('Os','fixture-other')]:
            changed=copy.deepcopy(good);changed[field]=value;docker=Mock();docker.inspect.return_value=changed
            with self.assertRaises(p.r.RecipeError):p.inspect(docker,p.config())
            self.assertEqual(docker.call.call_count,1)
        changed=copy.deepcopy(good);changed['Config']['Cmd']=['fixture-other'];docker=Mock();docker.inspect.return_value=changed
        with self.assertRaises(p.r.RecipeError):p.inspect(docker,p.config())

    def test_asset_failure_still_removes_owned_unstarted_container(self):
        import re
        docker=Mock();state={'exists':False}
        image={'Id':p.EXPECTED['image_config'],'Os':'linux','Architecture':'amd64','Config':{'Env':['NODE_VERSION=22.23.5'],'Entrypoint':['docker-entrypoint.sh'],'Cmd':['pnpm','docker-start:oss']}}
        def call(*args,**kw):
            if args[:2]==('container','create'):
                state['exists']=True;state['name']=args[args.index('--name')+1];state['nonce']=args[args.index('--label')+1].split('=')[1]
                self.assertIn('--read-only',args);self.assertIn('none',args);self.assertNotIn('--publish',args);return b'fixture-created'
            if args[:2]==('container','ls'):return b'fixture-created' if state['exists'] else b''
            if args[:2]==('container','rm'):state['exists']=False;return b''
            if args[:2]==('container','cp'):raise p.r.RecipeError('fixture-copy-failed')
            self.assertEqual(args[0],'pull');return b''
        def inspect(kind,name):
            if kind=='image':return image
            return {'Id':'a'*64,'Name':'/'+state['name'],'Image':p.EXPECTED['image_config'],'Config':{'Labels':{p.LABEL:state['nonce']},'Image':p.EXPECTED['image'],'User':'1000:1000','Env':[key+'=' for key in p.base.PROXIES]},'State':{'Status':'created','Running':False},'Mounts':[], 'HostConfig':{'NetworkMode':'none','Binds':None,'PortBindings':{},'ReadonlyRootfs':True,'Privileged':False,'CapDrop':['ALL'],'CapAdd':None,'SecurityOpt':['no-new-privileges']}}
        docker.call.side_effect=call;docker.inspect.side_effect=inspect
        with self.assertRaises(p.r.RecipeError):p.inspect(docker,p.config())
        self.assertFalse(state['exists'])
        self.assertFalse(any(c.args[:2]==('container','start') for c in docker.call.call_args_list))

    def test_failed_metadata_or_cleanup_cannot_emit_success(self):
        with patch.object(p,'inspect',side_effect=p.r.RecipeError('fixture-private-error')),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(['--inspect']),1)
        value=json.loads(out.getvalue());self.assertEqual(value['status'],'infrastructure_failed');self.assertNotIn('fixture-private-error',out.getvalue())

if __name__=='__main__':unittest.main()
