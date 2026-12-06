"""Bounded evidence for reviewed Bichon runtime schemas; never compatibility."""
from pathlib import Path

from . import contracts, validate as metadata

ENDPOINT = '/api-docs/spec.json'


class CaptureError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def reviewed():
    config, manifest = contracts.profiles()
    profile, backend = config['backends'][2], manifest['backends'][2]
    contracts.validate_generated_sources(profile)
    snapshots = {}
    for source in profile['generated_sources']['inputs']:
        snapshot = metadata.load_json(contracts.BASELINES / source['snapshot'])
        contracts.validate_snapshot(snapshot, profile, backend, manifest)
        contracts.require(snapshot['input_digest'] == source['source_digest'] and snapshot['provenance'] == 'reviewed_source')
        snapshots[source['image']] = (source, snapshot)
    return profile, backend, manifest, snapshots


def record(snapshot, profile, backend, manifest):
    assessment = contracts.compare(snapshot, snapshot, profile, backend, manifest)
    source = next(row for row in profile['generated_sources']['inputs'] if row['source_digest'] == snapshot['input_digest'])
    return {'schema_version': 1, 'input_digest': snapshot['input_digest'],
            'source_bytes': source['source_bytes'],
            'projection_digest': snapshot['projection_digest'], 'operation_count': len(snapshot['operations']),
            'provenance': snapshot['provenance'], 'coverage_status': assessment['status'],
            'counts': assessment['counts'], 'compatibility': 'untested'}


def expected(image):
    profile, backend, manifest, snapshots = reviewed()
    contracts.require(image in snapshots)
    return record(snapshots[image][1], profile, backend, manifest)


def verify(raw, image):
    profile, backend, manifest, snapshots = reviewed()
    contracts.require(image in snapshots)
    source, expected_snapshot = snapshots[image]
    if not isinstance(raw, bytes) or len(raw) > metadata.MAX_BYTES:
        raise CaptureError('contract_response_limit')
    try:
        snapshot = contracts.project(metadata.decode_json(raw), contracts.byte_digest(raw), profile, backend, manifest)
    except (ValueError, TypeError, KeyError, RecursionError):
        raise CaptureError('contract_input_refused') from None
    if snapshot['input_digest'] != source['source_digest'] or len(raw) != source['source_bytes']:
        raise CaptureError('contract_source_drift')
    if contracts.digest(snapshot) != contracts.digest(expected_snapshot):
        raise CaptureError('contract_projection_drift')
    return record(snapshot, profile, backend, manifest)


def comparison(image):
    profile, backend, manifest, snapshots = reviewed()
    contracts.require(image in snapshots)
    baseline_image = profile['generated_sources']['inputs'][0]['image']
    return contracts.compare(snapshots[baseline_image][1], snapshots[image][1], profile, backend, manifest)


def inputs():
    profile, _, manifest, snapshots = reviewed()
    return contracts.digest({'profile': profile, 'inventory': contracts.digest(manifest),
                             'snapshots': {image: snapshot for image, (_, snapshot) in snapshots.items()},
                             'code': {name: contracts.byte_digest(path.read_bytes()) for name, path in
                                      {'capture': Path(__file__), 'projector': Path(contracts.__file__),
                                       'validator': Path(metadata.__file__)}.items()}})
