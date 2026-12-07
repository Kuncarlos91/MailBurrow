"""Offline pinned Open Archiver 0.7.0 structural review; never a live result."""
import argparse
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import contracts as c

EXPECTED = {'schema_version': 1, 'backend_id': 'open-archiver', 'version': '0.7.0', 'release_id': 467937238, 'source_commit': '545813b558d03690ee242e72cf594fe63b723c56', 'source_path': 'docs/api/openapi.json', 'source_digest': 'sha256:62c86d233c641f335eca02e7a9bfc5a3fa1e3af4242a4754a929caad71c101e2', 'source_bytes': 143754, 'projection_digest': 'sha256:641eead3a9fa1ef1178122306e5757bcf68bd008a7f4231408d1ffbc6f0131d8', 'snapshot_digest': 'sha256:c600cef604e19c907ea8fdbb0965ae66b90317c1fb8c60713a97a4e8cf4c5fa1'}
CONFIG = c.metadata.ROOT / 'config/open-archiver-contract-candidate.json'
SNAPSHOT = c.BASELINES / 'open-archiver-0.7.0.json'


def review(raw_path=None):
    identity = c.metadata.load_json(CONFIG)
    c.require(c.digest(identity) == c.digest(EXPECTED), 'candidate_identity_refused')
    profiles, manifest = c.profiles()
    profile, backend = profiles['backends'][1], manifest['backends'][1]
    c.require(profile['source_commit'] == '1903f17ef46296d41265ea4769086e32b13d9af9', 'baseline_source_drift')
    with SNAPSHOT.open('rb') as stream: raw = stream.read(c.MAX_SNAPSHOT + 1)
    c.require(len(raw) <= c.MAX_SNAPSHOT, 'candidate_snapshot_capacity')
    c.require(c.byte_digest(raw) == identity['snapshot_digest'], 'candidate_snapshot_drift')
    candidate = c.metadata.decode_json(raw)
    c.validate_snapshot(candidate, profile, backend, manifest)
    c.require(candidate['input_digest'] == identity['source_digest'] and candidate['projection_digest'] == identity['projection_digest'], 'candidate_projection_drift')
    if raw_path is not None:
        with Path(raw_path).open('rb') as stream: source = stream.read(c.metadata.MAX_BYTES + 1)
        c.require(len(source) == identity['source_bytes'] and c.byte_digest(source) == identity['source_digest'], 'candidate_source_drift')
        rebuilt = c.project(c.metadata.decode_json(source), c.byte_digest(source), profile, backend, manifest)
        c.require(c.digest(rebuilt) == c.digest(candidate), 'candidate_projection_drift')
    baseline = c.metadata.load_json(c.BASELINES / 'open-archiver.json')
    c.require(baseline['input_digest'] == profile['source_digest'], 'baseline_source_drift')
    comparison = c.compare(baseline, candidate, profile, backend, manifest)
    return {'schema_version': 1, 'scope': 'pinned_published_schema_structure_only', 'candidate': identity,
            'raw_source_rechecked': raw_path is not None, 'comparison': comparison,
            'compatibility': 'untested', 'candidate_version_tested': False, 'requires_live_tests': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='Optional local exact published OpenAPI JSON; no URL or fetching.')
    args = parser.parse_args(argv)
    try:
        result = review(args.input)
        print(json.dumps(result, sort_keys=True))
        return 1 if result['comparison']['status'] in {'review_required', 'potential_breaking'} else 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print('Open Archiver contract review refused; diagnostic values withheld.', file=sys.stderr)
        return 2


if __name__ == '__main__': raise SystemExit(main())
