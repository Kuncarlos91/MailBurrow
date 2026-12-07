"""Bounded sampled-result reports and review proposals; no publication or support writes."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import sys
if not __package__: sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compatibility import contracts as c, validate as m

NAMES={'mail-archiver':'Mail-Archiver','open-archiver':'Open Archiver','bichon':'Bichon'}
GAPS=['complete_contracts','native_transport','released_adapter_device','existing_data_upgrade','genuine_expiry','support_review']


def expected(backend,mode):
    m.require(isinstance(backend,str) and backend in NAMES,'Unknown sampled backend')
    # Lazy imports permit workflow helpers to use this renderer after validation.
    from compatibility import bichon_workflow,mail_archiver_workflow,open_archiver_workflow
    host={'bichon':bichon_workflow,'mail-archiver':mail_archiver_workflow,'open-archiver':open_archiver_workflow}[backend]
    m.require(isinstance(mode,str) and mode in host.MODES,'Unknown sampled mode')
    settings=host.recipe.config() if backend=='bichon' else host.recipe.preflight.config()
    return host.expected_result(settings,mode)


def build_report(backend,mode,source_sha,receipt=None):
    m.require(isinstance(source_sha,str) and re.fullmatch('[0-9a-f]{40}',source_sha) is not None,'Invalid report source')
    known=expected(backend,mode)
    if receipt is not None:
        m._bounded(receipt)
        m.require(c.digest(receipt)==c.digest(known),'Sampled receipt mismatch')
    matched=receipt is not None
    status='sampled_checks_passed' if matched else 'evidence_incomplete'
    versions=[known['version'],known['candidate_version'] or known['version']] if backend!='bichon' else [known['version'],mode if mode!='baseline-control' else known['version']]
    phases=[]
    for (name,phase),version in zip(known['phases'].items(),versions):
        phases.append({'phase':name,'version':version,'live_groups':len(phase['checks']) if matched else 0,
                       'fault_cases':len(phase['fault_checks']) if matched else 0,
                       'authorization_probes':len(phase.get('authorization_checks',[])) if matched else 0})
    review=known.get('structural_review',known.get('contract_comparison'))
    key=c.digest({'backend':backend,'mode':mode,'platform':'linux/amd64','adapter_track':'development'})
    inputs=known.get('inputs_digest',known.get('inputs'))
    fingerprint=c.digest({'key':key,'status':status,'inputs':inputs,'structural_review':review,'phases':phases,'gaps':GAPS})
    return {'schema_version':1,'kind':'sampled_recipe_report','backend_id':backend,'mode':mode,'source_sha':source_sha,
            'status':status,'provenance':'receipt_validation_only','receipt_matched':matched,
            'adapter_track':'development','platform':'linux/amd64','compatibility':'untested',
            'phases':phases,'structural_review':review['status'] if review else 'not_assessed',
            'issue_proposal':{'key':key,'fingerprint':fingerprint,'action':'create_or_update','published':False},
            'matrix_proposal':{'status':'review_required' if matched else 'evidence_incomplete','support_change':False,'published':False,'remaining_gates':list(GAPS)}}


def markdown(report):
    # Rebuild from only closed selectors; arbitrary preformatted report data is refused.
    known=expected(report['backend_id'],report['mode'])
    rebuilt=build_report(report['backend_id'],report['mode'],report['source_sha'],known if report['receipt_matched'] is True else None)
    m.require(c.digest(report)==c.digest(rebuilt),'Sampled report mismatch')
    name=NAMES[report['backend_id']]
    text=f"## {name} sampled adapter report\n\nSource: `{report['source_sha']}`. Mode: `{report['mode']}`.\n\n"
    text+=f"Result: **{report['status']}**. Compatibility: **untested**. Structural review: **{report['structural_review']}**.\n\n"
    text+='| Phase | Version | Live groups | Injected faults | Authorization probes |\n| --- | --- | ---: | ---: | ---: |\n'
    for phase in report['phases']:
        text+=f"| {phase['phase']} | {phase['version']} | {phase['live_groups']} | {phase['fault_cases']} | {phase['authorization_probes']} |\n"
    text+='\nCounts describe validated sampled receipts only. Missing or failed execution receives no passing coverage credit.\n\n'
    text+=f"Issue proposal key: `{report['issue_proposal']['key']}`.\n\nEvidence fingerprint: `{report['issue_proposal']['fingerprint']}`.\n\n"
    text+=f"Matrix proposal: **{report['matrix_proposal']['status']}**; support changes: **none**. Nothing published.\n\n"
    text+='Complete contracts, native transport, released-adapter/device, existing-data upgrades, genuine expiry and explicit support review remain separate. Receipt validation alone is not independent run provenance.\n'
    m.require(len(text.encode())<=4096,'Sampled summary capacity')
    return text


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend',choices=list(NAMES),required=True);parser.add_argument('--mode',required=True)
    parser.add_argument('--source-sha',required=True);parser.add_argument('--input',type=Path)
    parser.add_argument('--markdown',action='store_true');args=parser.parse_args(argv)
    try:
        receipt=m.load_json(args.input) if args.input else None
        report=build_report(args.backend,args.mode,args.source_sha,receipt)
        print(markdown(report) if args.markdown else json.dumps(report,sort_keys=True));return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError):
        print('Sampled result report refused; diagnostic values withheld.',file=sys.stderr);return 2
if __name__=='__main__':raise SystemExit(main())
