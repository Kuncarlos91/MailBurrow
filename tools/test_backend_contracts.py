"""Fictional schemas prove structural classification, not server compatibility."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from compatibility import contracts, validate as metadata

ROOT = Path(__file__).resolve().parents[1]


def synthetic_document(profile, backend):
    def graft(node, components):
        if not components: return
        component, *rest = components
        if component == "[]":
            if node.get("type") != "array": node.clear(); node.update(type="array", items={"type":"object", "properties":{}})
            graft(node["items"], rest); return
        is_array = component.endswith("[]")
        name = component.removesuffix("[]")
        child = node.setdefault("properties", {}).setdefault(name, {"type":"string"})
        if is_array:
            if child.get("type") != "array": child.clear(); child.update(type="array", items={"type":"object", "properties":{}})
            graft(child["items"], rest)
        elif rest:
            if child.get("type") != "object": child.clear(); child.update(type="object", properties={})
            graft(child, rest)
    document = {"openapi":"3.1.0", "paths":{}, "components":{"securitySchemes":{"Reader":{"type":"http","scheme":"bearer"} if backend["contract"]["credential_scheme"] == "Bearer" else {"type":"apiKey","in":"header","name":"X-API-KEY"}}}, "security":[{"Reader":[]}]}
    for operation in backend["contract"]["operations"]:
        path = operation["path"].removeprefix(profile["schema_prefix"])
        node = {"type":"object", "properties":{}}
        for field in profile["response_fields"][operation["id"]]: graft(node,field.split("."))
        binary = operation["id"] == "attachment"
        if binary: node = {"type":"string","format":"binary"}
        elif not profile["response_fields"][operation["id"]]: node = {"type":"string"}
        parameters = [{"name":name,"in":"path","required":True,"schema":{"type":"string"}} for name in contracts.route(path)[1]]
        data = {"parameters":parameters,"responses":{"200":{"content":{"application/octet-stream" if binary else "application/json":{"schema":node}}}}}
        if operation["method"] == "POST": data["requestBody"]={"required":True,"content":{"application/json":{"schema":{"type":"object","properties":{"filter":{"type":"string"}},"required":["filter"]}}}}
        document["paths"].setdefault(path,{})[operation["method"].lower()] = data
    return document


class ContractTests(unittest.TestCase):
    def setUp(self):
        config,self.manifest=contracts.profiles()
        self.profile=config["backends"][0]; self.backend=self.manifest["backends"][0]
        self.document=synthetic_document(self.profile,self.backend)

    def project(self, document=None):
        value=self.document if document is None else document
        return contracts.project(value,contracts.digest(value),self.profile,self.backend,self.manifest)

    def compare(self, changed):
        return contracts.compare(self.project(),self.project(changed),self.profile,self.backend,self.manifest)

    def accounts(self, document): return document["paths"]["/api/v1/accounts"]["get"]
    def response(self, document): return self.accounts(document)["responses"]["200"]["content"]["application/json"]["schema"]
    def item(self, document): return self.response(document)["items"]
    def parameter(self, document, **schema):
        row={"name":"page","in":"query","required":False,"schema":{"type":"integer",**schema}}
        self.accounts(document).setdefault("parameters",[]).append(row)
        return row

    def test_all_three_backends_have_no_structural_change_for_complete_identical_fixtures(self):
        config,manifest=contracts.profiles()
        for profile,backend in zip(config["backends"],manifest["backends"]):
            doc=synthetic_document(profile,backend)
            value=contracts.project(doc,contracts.digest(doc),profile,backend,manifest)
            result=contracts.compare(value,value,profile,backend,manifest)
            self.assertEqual(result["status"],"no_structural_change",(backend["id"],result))
            self.assertEqual(result["compatibility"],"untested")
            self.assertTrue(result["requires_live_tests"])
            self.assertEqual(result["candidate_provenance"],"local_unverified")

    def test_committed_baselines_are_bound_but_incomplete_for_each_backend(self):
        config,manifest=contracts.profiles()
        for profile,backend in zip(config["backends"],manifest["backends"]):
            value=metadata.load_json(contracts.BASELINES/(backend["id"]+".json"))
            contracts.validate_snapshot(value,profile,backend,manifest)
            self.assertEqual(value["input_digest"],profile["source_digest"])
            self.assertEqual(contracts.compare(value,value,profile,backend,manifest)["status"],"review_required")
        ma=metadata.load_json(contracts.BASELINES/'mail-archiver.json')
        self.assertIn('recursive_reference',next(r for r in ma['operations'] if r['id']=='folders')['unknown'])
        self.assertIn('preferred_media_missing',next(r for r in ma['operations'] if r['id']=='attachment')['unknown'])
        self.assertNotIn('consumer_field_undocumented',next(r for r in ma['operations'] if r['id']=='stats')['unknown'])
        oa=metadata.load_json(contracts.BASELINES/'open-archiver.json')
        self.assertTrue(all('consumer_field_undocumented' in next(r for r in oa['operations'] if r['id']==op)['unknown'] for op in ('accounts','search','message')))

    def test_missing_schema_and_missing_operation_never_pass(self):
        missing=contracts.project(None,None,self.profile,self.backend,self.manifest)
        self.assertEqual(contracts.compare(missing,missing,self.profile,self.backend,self.manifest)['status'],'review_required')
        changed=copy.deepcopy(self.document); del changed['paths']['/api/v1/accounts']['get']
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_method_change_is_an_operation_removal(self):
        changed=copy.deepcopy(self.document)
        changed['paths']['/api/v1/accounts']['post']=changed['paths']['/api/v1/accounts'].pop('get')
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_new_optional_query_is_additive_new_required_query_is_breaking(self):
        changed=copy.deepcopy(self.document); row=self.parameter(changed)
        self.assertEqual(self.compare(changed)['status'],'additive')
        row['required']=True
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_request_enum_restriction_and_type_narrowing_are_breaking(self):
        self.parameter(self.document,type='number')
        changed=copy.deepcopy(self.document)
        row=self.accounts(changed)['parameters'][-1]
        row['schema']['type']='integer'
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')
        row['schema']['enum']=[1,2]
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_request_widening_is_additive_response_widening_is_breaking(self):
        self.parameter(self.document)
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['parameters'][-1]['schema']['type']='number'
        self.assertEqual(self.compare(changed)['status'],'additive')
        changed=copy.deepcopy(self.document)
        self.item(changed)['properties']['id']['type']=['string','null']
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_response_field_removal_and_required_guarantee_loss_are_breaking(self):
        self.item(self.document)['required']=['id']
        changed=copy.deepcopy(self.document); self.item(changed)['required']=[]
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')
        changed=copy.deepcopy(self.document)
        self.item(changed)['required']=[]; del self.item(changed)['properties']['id']
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_response_new_field_requires_privacy_review(self):
        changed=copy.deepcopy(self.document)
        self.item(changed)['properties']['extra']={'type':'string'}
        self.assertEqual(self.compare(changed)['status'],'review_required')

    def test_response_enum_expansion_is_breaking_and_restriction_is_additive(self):
        self.item(self.document)['properties']['id']['enum']=['one','two']
        changed=copy.deepcopy(self.document)
        self.item(changed)['properties']['id']['enum'].append('three')
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')
        self.item(changed)['properties']['id']['enum']=['one']
        self.assertEqual(self.compare(changed)['status'],'additive')

    def test_request_bounds_tightening_and_response_bounds_widening_are_breaking(self):
        self.parameter(self.document,maximum=10)
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['parameters'][-1]['schema']['maximum']=5
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')
        self.item(self.document)['properties']['id']['maxLength']=10
        changed=copy.deepcopy(self.document); self.item(changed)['properties']['id']['maxLength']=20
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_added_request_bounds_and_removed_response_bounds_are_breaking(self):
        self.parameter(self.document)
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['parameters'][-1]['schema']['minimum']=1
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')
        self.item(self.document)['properties']['id']['minLength']=1
        changed=copy.deepcopy(self.document)
        del self.item(changed)['properties']['id']['minLength']
        self.assertEqual(self.compare(changed)['status'],'potential_breaking')

    def test_malformed_auth_and_contradictory_or_negative_bounds_refuse(self):
        changed=copy.deepcopy(self.document)
        changed['components']['securitySchemes']['Reader']['scheme']=None
        with self.assertRaises(ValueError): self.project(changed)
        for constraints in ({'minLength':-1},{'minLength':8,'maxLength':3},{'multipleOf':0}):
            changed=copy.deepcopy(self.document)
            self.item(changed)['properties']['id'].update(constraints)
            with self.assertRaises(ValueError):self.project(changed)

    def test_units_formats_defaults_serialization_and_documentation_changes_need_review(self):
        self.parameter(self.document,format='int32',default=1)
        for kind in ('format','default','serialization','documentation'):
            changed=copy.deepcopy(self.document)
            parameter=self.accounts(changed)['parameters'][-1]
            if kind=='serialization': parameter['explode']=False
            elif kind=='documentation': self.accounts(changed)['description']='Changed synthetic semantics'
            else: parameter['schema'][kind]='int64' if kind=='format' else 2
            self.assertEqual(self.compare(changed)['status'],'review_required',kind)

    def test_auth_removal_replacement_scope_or_alternative_change_is_breaking(self):
        for kind in ('none','scheme','scope','anonymous'):
            changed=copy.deepcopy(self.document)
            if kind=='none': changed['security']=[]
            elif kind=='scheme': changed['components']['securitySchemes']['Reader']['scheme']='basic'
            elif kind=='scope': changed['security']=[{'Reader':['admin']}]
            else: changed['security'].append({})
            self.assertEqual(self.compare(changed)['status'],'potential_breaking',kind)

    def test_local_refs_resolve_but_cycles_are_visible_incomplete_coverage(self):
        schema=self.response(self.document)
        self.document['components']['schemas']={'AccountList':copy.deepcopy(schema)}
        self.accounts(self.document)['responses']['200']['content']['application/json']['schema']={'$ref':'#/components/schemas/AccountList'}
        value=self.project(); self.assertEqual(value['operations'][0]['unknown'],[])
        self.document['components']['schemas']['AccountList']={'$ref':'#/components/schemas/AccountList'}
        value=self.project(); self.assertIn('recursive_reference',value['operations'][0]['unknown'])

    def test_bichon_required_search_body_change_and_open_archiver_key_change_are_detected(self):
        config,manifest=contracts.profiles()
        for index in (1,2):
            profile,backend=config['backends'][index],manifest['backends'][index]
            document=synthetic_document(profile,backend)
            baseline=contracts.project(document,contracts.digest(document),profile,backend,manifest)
            changed=copy.deepcopy(document)
            if index==1:changed['components']['securitySchemes']['Reader']['name']='Other-Header'
            else:
                body=changed['paths']['/api/v1/search-messages']['post']['requestBody']['content']['application/json']['schema']
                body['properties']['mandatory']={'type':'string'};body['required'].append('mandatory')
            candidate=contracts.project(changed,contracts.digest(changed),profile,backend,manifest)
            self.assertEqual(contracts.compare(baseline,candidate,profile,backend,manifest)['status'],'potential_breaking')

    def test_inherited_parameters_and_escaped_internal_reference_names_are_supported(self):
        self.parameter(self.document)
        changed=copy.deepcopy(self.document)
        changed['paths']['/api/v1/accounts']['parameters']=self.accounts(changed).pop('parameters')
        self.assertEqual(self.compare(changed)['status'],'no_structural_change')
        schema=copy.deepcopy(self.response(self.document))
        self.document['components']['schemas']={'Account/List':schema}
        self.accounts(self.document)['responses']['200']['content']['application/json']['schema']={'$ref':'#/components/schemas/Account~1List'}
        self.assertEqual(self.project()['operations'][0]['unknown'],[])
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['responses']['200']['content']['application/json']['schema']['description']='Changed documented meaning'
        self.assertEqual(self.compare(changed)['status'],'review_required')

    def test_external_files_urls_remote_examples_and_missing_internal_refs_never_fetch(self):
        for reference in ('https://example.invalid/schema','file:///synthetic/private','../schema.json','#/components/schemas/missing','#/components/schemas/bad~2token'):
            changed=copy.deepcopy(self.document)
            self.accounts(changed)['responses']['200']['content']['application/json']['schema']={'$ref':reference}
            with patch('socket.socket',side_effect=AssertionError('Network used')), self.assertRaises(ValueError): self.project(changed)
        changed=copy.deepcopy(self.document)
        changed['components']['schemas']={'Unused':{'$ref':'https://example.invalid/unselected'}}
        with self.assertRaises(ValueError): self.project(changed)

    def test_unsupported_compositions_unknown_constraints_and_empty_objects_do_not_pass(self):
        for schema in ({'oneOf':[{'type':'string'},{'type':'integer'}]}, {'type':'object'}, {'type':'array'}, {'type':'string','unevaluatedProperties':False}, {}):
            changed=copy.deepcopy(self.document)
            self.accounts(changed)['responses']['200']['content']['application/json']['schema']=schema
            value=self.project(changed)
            self.assertNotEqual(contracts.compare(value,value,self.profile,self.backend,self.manifest)['status'],'no_structural_change')

    def test_path_placeholder_renames_and_reviewed_proxy_prefix_mapping(self):
        changed=copy.deepcopy(self.document)
        old='/api/v1/accounts/{account_id}/folders'; new='/api/v1/accounts/{renamed}/folders'
        item=changed['paths'].pop(old); item['get']['parameters'][0]['name']='renamed'; changed['paths'][new]=item
        self.assertEqual(self.compare(changed)['status'],'no_structural_change')
        config,manifest=contracts.profiles(); profile=config['backends'][1]; backend=manifest['backends'][1]
        document=synthetic_document(profile,backend)
        self.assertIn('/v1/ingestion-sources',document['paths'])
        result=contracts.project(document,contracts.digest(document),profile,backend,manifest)
        self.assertTrue(all(row['facts'] for row in result['operations']))

    def test_upstream_examples_prose_enum_defaults_and_patterns_do_not_leak_values(self):
        changed=copy.deepcopy(self.document)
        schema=self.item(changed)['properties']['id']
        secret='synthetic-sensitive-value'
        schema.update(description=secret,example=secret,enum=[secret],default=secret,pattern=secret)
        snapshot=self.project(changed)
        self.assertNotIn(secret,json.dumps(snapshot))
        self.assertNotIn(secret,json.dumps(self.compare(changed)))

    def test_unused_admin_paths_and_examples_do_not_churn_selected_contract(self):
        changed=copy.deepcopy(self.document)
        changed['paths']['/admin/delete']={'post':{'description':'Unrelated'}}
        self.item(changed)['properties']['id']['example']='Different synthetic example'
        self.assertEqual(self.compare(changed)['status'],'no_structural_change')

    def test_non_success_envelopes_and_success_media_changes_are_visible(self):
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['responses']['401']={'content':{'application/json':{'schema':{'type':'string'}}}}
        self.assertEqual(self.compare(changed)['status'],'review_required')
        changed=copy.deepcopy(self.document)
        self.accounts(changed)['responses']['200']['content']={}
        self.assertNotEqual(self.compare(changed)['status'],'no_structural_change')

    def test_duplicate_parameter_and_ambiguous_routes_fail_closed(self):
        changed=copy.deepcopy(self.document); row=self.parameter(changed)
        self.accounts(changed)['parameters'].append(copy.deepcopy(row))
        with self.assertRaises(ValueError): self.project(changed)
        changed=copy.deepcopy(self.document)
        changed['paths']['/api/v1/accounts/{other}/folders']=copy.deepcopy(changed['paths']['/api/v1/accounts/{account_id}/folders'])
        with self.assertRaises(ValueError): self.project(changed)

    def test_tampered_baseline_identity_hash_fields_or_raw_values_are_refused(self):
        value=self.project()
        for key,changed in (('backend_id','bichon'),('inventory_digest','sha256:'+'b'*64),('profile_digest','sha256:'+'b'*64),('projection_digest','sha256:'+'b'*64),('provenance','reviewed_source'),('extra','synthetic')):
            with self.subTest(key=key),self.assertRaises(ValueError): contracts.validate_snapshot({**value,key:changed},self.profile,self.backend,self.manifest)
        bad=copy.deepcopy(value); bad['operations'][0]['facts']['raw']='synthetic-sensitive-value'
        bad['projection_digest']=contracts.digest(bad['operations'])
        with self.assertRaises(ValueError): contracts.validate_snapshot(bad,self.profile,self.backend,self.manifest)

    def test_capacity_refuses_expansion_and_findings_without_truncation(self):
        changed=copy.deepcopy(self.document)
        with patch.object(contracts,'MAX_FACTS',2),self.assertRaisesRegex(contracts.ContractError,'contract_capacity'):self.project(changed)
        self.item(changed)['properties']['id']['type']=['string','null']
        with patch.object(contracts,'MAX_FINDINGS',0),self.assertRaisesRegex(contracts.ContractError,'contract_capacity'):self.compare(changed)

    def test_cli_baselines_report_all_three_as_review_required(self):
        out=io.StringIO()
        with contextlib.redirect_stdout(out): self.assertEqual(contracts.main(['baselines']),1)
        value=json.loads(out.getvalue())
        self.assertEqual([r['backend_id'] for r in value['backends']],list(metadata.BACKENDS))
        self.assertTrue(all(r['status']=='review_required' and r['compatibility']=='untested' for r in value['backends']))

    def test_cli_extract_compare_and_fixed_errors_are_offline_and_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'schema.json'; path.write_text(json.dumps(self.document))
            for mode in ('extract','compare'):
                args=[mode,'--backend','mail-archiver','--input',str(path)]
                if mode=='compare':args+=['--baseline',str(path)]
                out=io.StringIO()
                with patch('socket.socket',side_effect=AssertionError('Network used')),contextlib.redirect_stdout(out):
                    self.assertEqual(contracts.main(args),0)
                value=json.loads(out.getvalue())
                if mode=='compare':self.assertEqual(value['status'],'no_structural_change')
                self.assertTrue(path.exists())
            for raw in ('{"openapi":"3.1.0","openapi":"synthetic-sensitive"}', 'openapi: synthetic-sensitive',json.dumps({'openapi':'2.0','sensitive':'synthetic-sensitive'}),json.dumps({'openapi':'3.1.0','paths':{},'components':[]})):
                path.write_text(raw); err=io.StringIO()
                with contextlib.redirect_stderr(err):self.assertEqual(contracts.main(['extract','--backend','mail-archiver','--input',str(path)]),2)
                self.assertNotIn('synthetic-sensitive',err.getvalue())
            path.write_bytes(b' '*(metadata.MAX_BYTES+1))
            with contextlib.redirect_stderr(io.StringIO()):self.assertEqual(contracts.main(['extract','--backend','mail-archiver','--input',str(path)]),2)


if __name__=='__main__':unittest.main()
