"""Fictional Docker/receipt boundary checks; no upstream image is executed."""
import contextlib
import copy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from compatibility import open_archiver_preflight as p


class Docker:
    def __init__(self):
        self.settings = p.config(); self.calls = []; self.containers = {}; self.fail_create = None
        self.bad_invalid = False; self.migrations = b'47\n'; self.empty = b'0|0|0\n'; self.bad_assets = False

    def inspect(self, kind, name):
        if kind == 'image':
            role = next(role for role,row in self.settings['images'].items() if row['image'] == name)
            row = self.settings['images'][role]
            env = {'app':'NODE_VERSION=', 'database':'PG_VERSION=', 'cache':'VALKEY_VERSION='}
            labels = {}
            if role == 'search': labels = {'org.opencontainers.image.version':'v1.38.2', 'org.opencontainers.image.revision':'238de27be5bf7331f449d2d6ea44011745f2319b', 'org.opencontainers.image.source':'https://github.com/meilisearch/meilisearch'}
            if role == 'transport': labels = {'version':'8.23.0', 'org.opencontainers.image.source':'https://github.com/curl/curl-container'}
            return {'Id':row['image_config'], 'Os':'linux', 'Architecture':'amd64', 'Config': {'Env':[env[role]+row['version']] if role in env else [],
                    'Labels':labels, 'Entrypoint':['docker-entrypoint.sh'], 'Cmd':['pnpm','docker-start:oss']}}
        return self.containers.get(name) or next(v for v in self.containers.values() if v['Id'] == name)

    def call(self, *args, **options):
        self.calls.append((args,options))
        if args[:2] == ('container','create'):
            name = args[args.index('--name')+1]; role = name.rsplit('-',1)[-1]; row = self.settings['images'][role]
            label,nonce = args[args.index('--label')+1].split('=',1)
            self.containers[name] = {'Id':{'app':'a','database':'d','cache':'c','search':'e','transport':'f'}[role]*64, 'Name':'/'+name,
                'Image':row['image_config'], 'Config':{'Image':row['image'], 'Labels':{label:nonce}, 'User':args[args.index('--user')+1],
                'Env':[args[i+1] for i,x in enumerate(args) if x == '--env'], 'Healthcheck':{'Test':['NONE']}},
                'HostConfig':{'NetworkMode':args[args.index('--network')+1], 'PortBindings':None, 'ReadonlyRootfs':True,
                'Privileged':False,'Binds':None,'CapDrop':['ALL'],'CapAdd':None,'SecurityOpt':['no-new-privileges'],
                'Memory':int(args[args.index('--memory')+1][:-1])*1024*1024,'NanoCpus':int(float(args[args.index('--cpus')+1])*1000000000),
                'PidsLimit':int(args[args.index('--pids-limit')+1]),'LogConfig':{'Type':'none'}},
                'Mounts':[{'Type':'tmpfs'} for x in args if x=='--tmpfs'],'State':{'Running':True}}
            if role == self.fail_create: raise p.runtime.RecipeError('command_failed')
        if args[:2] == ('container','ls'):
            name = args[-1].removeprefix('name=^/').removesuffix('$')
            return self.containers[name]['Id'].encode() if name in self.containers else b''
        if args[:2] == ('container','rm'):
            for name,v in list(self.containers.items()):
                if v['Id'] == args[-1]: del self.containers[name]
        if args[0] == 'exec':
            if 'psql' in args:
                statement = options['data'].decode()
                if statement == 'SELECT 1;': return b'1\n'
                if '__drizzle_migrations' in statement: return self.migrations
                return self.empty
            if 'postgres' in args and '--version' in args: return b'postgres (PostgreSQL) 17.12\n'
            if 'valkey-server' in args: return b'Valkey server v=8.1.12 sha=fixture\n'
            if 'valkey-cli' in args: return b'OK\nPONG\n'
            if '/bin/meilisearch' in args: return b'meilisearch 1.38.2\n'
            if 'node' in args:
                value = {'assets':self.settings['assets'],'node':'22.23.4','version':'0.6.2'}
                if self.bad_assets: value['version']='fixture-other'
                return json.dumps(value).encode()
            if 'curl' in args:
                if '--version' in args: return b'curl 8.23.0 fixture\n'
                if ':7700/' in args[-1]: return b'{"status":"available"}\n200'
                if self.bad_invalid and options.get('data'): return b'{}\n200'
                return b'{}\n401'
        return b''


class PreflightTests(unittest.TestCase):
    def test_offline_preview_never_constructs_docker(self):
        out=io.StringIO()
        with patch.object(p.runtime,'Docker',side_effect=AssertionError('must not execute')),contextlib.redirect_stdout(out):self.assertEqual(p.main([]),0)
        value=json.loads(out.getvalue());self.assertEqual(value['status'],'not_executed');self.assertIs(value['dart_executed'],False)

    def test_closed_config_types_pins_limits_and_unknown_fields_are_refused(self):
        original=p.config()
        for key,value in (('schema_version',True),('readiness_seconds',600),('migration_count',46),('source_commit','a'*40),('fixture','fixture-extra')):
            with patch.object(p.metadata,'load_json',return_value={**original,key:value}),self.assertRaises(p.runtime.RecipeError):p.config()
        for role in original['images']:
            value=copy.deepcopy(original);value['images'][role]['image']='fixture/image:latest'
            with self.assertRaises(p.runtime.RecipeError):p.Sandbox(None,value)

    def test_source_profile_drift_refuses_before_any_image(self):
        profiles,_=p.contracts.profiles();profiles=copy.deepcopy(profiles);profiles['backends'][1]['source_commit']='a'*40
        with patch.object(p.contracts,'profiles',return_value=(profiles,None)),self.assertRaises(p.runtime.RecipeError):p.config()

    def test_platform_config_or_source_metadata_drift_refuses_images(self):
        for role in p.config()['images']:
            for field in ('Architecture','Id','version'):
                docker=Docker();inspect=docker.inspect
                def changed(kind,name):
                    value=inspect(kind,name)
                    if name==docker.settings['images'][role]['image']:
                        if field in ('Architecture','Id'):value[field]='fixture-drift'
                        elif role=='app':value['Config']['Cmd']=['fixture-command']
                        elif role in ('database','cache'):value['Config']['Env']=[]
                        else:value['Config']['Labels']={}
                    return value
                with patch.object(docker,'inspect',side_effect=changed),self.assertRaises(p.runtime.RecipeError):p.images(docker,p.config())
                self.assertFalse(docker.containers)

    def test_two_fresh_empty_phases_are_not_dart_reader_or_candidate_coverage(self):
        docker=Docker()
        with patch.object(p.runtime,'Docker',return_value=docker):value=p.run(p.config())
        self.assertEqual(set(value['phases']),{'baseline_bootstrap','identical_bootstrap_control'})
        self.assertEqual(value['cleanup'],'completed');self.assertEqual(value['compatibility'],'untested');self.assertIs(value['candidate_version_tested'],False)
        for phase in value['phases'].values():self.assertEqual(phase,p.PHASE_RECEIPT)
        self.assertEqual(sum(args[:2]==('container','create') for args,_ in docker.calls),10)
        self.assertFalse(docker.containers)

    def test_five_resources_have_isolation_limits_empty_proxies_and_no_host_secrets(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config())
        with patch.dict('os.environ',{'HTTP_PROXY':'fixture-host-proxy','GITHUB_TOKEN':'fixture-host-token','SIGNING_KEY':'fixture-signing'}):sandbox.start()
        creates=[args for args,_ in docker.calls if args[:2]==('container','create')]
        self.assertEqual(len(creates),5)
        for args in creates:
            for option in ('--read-only','--no-healthcheck','--log-driver','--memory','--cpus','--pids-limit','--ulimit'):self.assertIn(option,args)
            for name in p.PROXIES:self.assertIn(name+'=',args)
            self.assertFalse(any('fixture-host' in item or 'fixture-signing' in item for item in args))
            self.assertNotIn('--publish',args);self.assertNotIn('--mount',args)
        app=next(args for args in creates if docker.settings['images']['app']['image'] in args)
        self.assertNotIn('--entrypoint',app)
        self.assertIn('ENABLE_DELETION=false',app);self.assertIn('INDEX_RECONCILE_ENABLED=false',app)
        sandbox.cleanup();self.assertFalse(docker.containers)
        self.assertEqual([args[-1] for args,_ in docker.calls if args[:2]==('container','rm')],['a'*64,'e'*64,'c'*64,'f'*64,'d'*64])

    def test_lost_network_mount_user_caps_logs_limits_or_proxy_isolation_is_refused(self):
        for field in ('network','mount','user','caps','logs','memory','pids','health','proxy'):
            docker=Docker();inspect=docker.inspect
            def changed(kind,name):
                value=inspect(kind,name)
                if kind=='container':
                    if field=='network':value['HostConfig']['NetworkMode']='host'
                    elif field=='mount':value['Mounts'].append({'Type':'bind'})
                    elif field=='user':value['Config']['User']='0:0'
                    elif field=='caps':value['HostConfig']['CapDrop']=[]
                    elif field=='logs':value['HostConfig']['LogConfig']['Type']='json-file'
                    elif field=='memory':value['HostConfig']['Memory']=0
                    elif field=='pids':value['HostConfig']['PidsLimit']=0
                    elif field=='health':value['Config']['Healthcheck']['Test']=['CMD','fixture']
                    else:value['Config']['Env'].append('HTTP_PROXY=fixture-credential')
                return value
            sandbox=p.Sandbox(docker,p.config())
            with patch.object(docker,'inspect',side_effect=changed),self.assertRaises(p.runtime.RecipeError):sandbox.start()
            sandbox.cleanup();self.assertFalse(docker.containers)

    def test_uncertain_partial_create_is_owned_and_cleaned_for_every_role(self):
        for role in p.config()['images']:
            docker=Docker();docker.fail_create=role;sandbox=p.Sandbox(docker,p.config())
            with self.assertRaises(p.runtime.RecipeError):sandbox.start()
            sandbox.cleanup();self.assertFalse(docker.containers)

    def test_foreign_label_name_image_config_or_id_is_not_removed(self):
        for field in ('label','name','image','config','id'):
            docker=Docker();sandbox=p.Sandbox(docker,p.config());sandbox.start();name=sandbox.names['app'];value=docker.containers[name]
            if field=='label':value['Config']['Labels'][p.LABEL]='fixture-foreign'
            elif field=='name':value['Name']='/fixture-foreign'
            elif field=='image':value['Config']['Image']='fixture/image:latest'
            elif field=='config':value['Image']='sha256:'+'0'*64
            else:value['Id']='fixture-invalid'
            with self.assertRaises(p.runtime.RecipeError):sandbox.cleanup()
            self.assertEqual(set(docker.containers),{name})

    def test_reader_refusal_migration_asset_and_empty_inventory_failures_cleanup(self):
        for field,value in (('bad_invalid',True),('migrations',b'46\n'),('empty',b'1|0|0\n'),('bad_assets',True)):
            docker=Docker();setattr(docker,field,value)
            with self.assertRaises(p.runtime.RecipeError):p.phase(docker,p.config())
            self.assertFalse(docker.containers)

    def test_read_routes_keys_and_status_envelopes_are_bounded(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config());sandbox.ids['transport']='f'*64
        for target in ('https://fixture.example','/v1/users','search?fixture',None):
            with self.assertRaises(p.runtime.RecipeError):sandbox.read(target)
        for target,key in (('search',True),('backend',True),('frontend',1)):
            with self.assertRaises(p.runtime.RecipeError):sandbox.read(target,invalid_key=key)
        for raw in (b'fixture-sensitive',b'{}\nfixture',b' '* (p.MAX_HTTP+1)+b'\n200'):
            with patch.object(docker,'call',return_value=raw),self.assertRaises(p.runtime.RecipeError):sandbox.read('frontend')

    def test_http_uses_fixed_loopback_no_redirects_and_header_data_only_on_stdin(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config());sandbox.ids['transport']='f'*64
        self.assertEqual(sandbox.read('frontend',invalid_key=True)[0],401)
        args,options=docker.calls[-1]
        self.assertEqual(args[-1],p.TARGETS['frontend']);self.assertNotIn('fixture-invalid-key',args)
        self.assertIn(b'fixture-invalid-key',options['data']);self.assertIn('--disable',args);self.assertIn('--noproxy',args)
        self.assertNotIn('--location',args)

    def test_cache_auth_ping_quit_wire_requires_only_the_two_real_acknowledgements(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config());sandbox.start()
        args,options=next((args,options) for args,options in docker.calls if 'valkey-cli' in args)
        self.assertEqual(args[-2:],('valkey-cli','--raw'))
        lines=options['data'].splitlines();self.assertEqual(lines[1:],[b'PING',b'QUIT']);self.assertTrue(lines[0].startswith(b'AUTH '))
        self.assertNotIn(lines[0][5:].decode(),args)
        sandbox.cleanup()

    def test_readiness_timeout_and_stopped_process_are_visible(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config());sandbox.deadline=0
        with self.assertRaises(p.runtime.RecipeError):sandbox.wait(lambda:False)
        sandbox.start();docker.containers[sandbox.names['app']]['State']['Running']=False
        with self.assertRaises(p.runtime.RecipeError):sandbox.wait(lambda:False)
        sandbox.cleanup()

    def test_baseline_failure_stops_control_and_receipt_type_changes_cannot_pass(self):
        for result in ({}, {**p.PHASE_RECEIPT,'mail_fixtures':False}, {**p.PHASE_RECEIPT,'dart_executed':True}):
            with patch.object(p.runtime,'Docker'),patch.object(p,'images'),patch.object(p,'phase',return_value=result) as phase,self.assertRaises(p.runtime.RunFailure) as error:p.run(p.config())
            self.assertEqual(phase.call_count,1);self.assertFalse(error.exception.baseline_passed)

    def test_input_drift_stops_comparison_before_a_passing_receipt(self):
        with patch.object(p.runtime,'Docker'),patch.object(p,'images'),patch.object(p,'phase',return_value=p.PHASE_RECEIPT) as phase,patch.object(p,'inputs',side_effect=['fixture-a','fixture-a','fixture-b']),self.assertRaises(p.runtime.RunFailure) as error:p.run(p.config())
        self.assertEqual(phase.call_count,1);self.assertEqual(error.exception.stage,'inputs')

    def test_interruptions_cleanup_even_when_only_partially_created(self):
        docker=Docker();sandbox=p.Sandbox(docker,p.config())
        def stop():sandbox.create('database',{});raise KeyboardInterrupt()
        with patch.object(p,'Sandbox',return_value=sandbox),patch.object(sandbox,'start',side_effect=stop),self.assertRaises(KeyboardInterrupt):p.phase(docker,p.config())
        self.assertFalse(docker.containers)

    def test_code_or_settings_change_invalidates_shared_fingerprint(self):
        before=p.inputs(p.config());read=Path.read_bytes
        for changed in ('open_archiver_preflight.py','bichon_recipe.py','bounded_command.py'):
            with patch.object(Path,'read_bytes',lambda path:read(path)+b'\n# fixture-change\n' if path.name==changed else read(path)):
                self.assertNotEqual(p.inputs(p.config()),before)

    def test_cli_failure_never_prints_exception_prose_or_sensitive_values(self):
        out=io.StringIO()
        with patch.object(p,'run',side_effect=ValueError('fixture-sensitive-value')),contextlib.redirect_stdout(out):self.assertEqual(p.main(['--run']),1)
        self.assertNotIn('fixture-sensitive-value',out.getvalue());self.assertEqual(json.loads(out.getvalue())['status'],'infrastructure_failed')


if __name__=='__main__':unittest.main()
