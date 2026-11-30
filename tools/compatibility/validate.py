"""Validate local compatibility metadata without network access or dependencies.

The structural validator implements only the vocabulary used by the two bundled
JSON Schemas. Unsupported keywords and non-local references are rejected. The
semantic checks below are also required; a JSON Schema pass alone is insufficient
to establish a compatible result. Nothing here executes server or adapter code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 1024 * 1024
BACKENDS = {
    "mail-archiver": ("s1t5/mail-archiver", "open-source", "Authorization", "Bearer", "account_reader"),
    "open-archiver": ("LogicLabs-OU/OpenArchiver", "open-source", "X-API-KEY", "api_key", "source_reader"),
    "bichon": ("rustmailer/bichon", "community", "Authorization", "Bearer", "member_account_viewer"),
}
COMMON_CHECKS = {"authentication", "account_isolation", "paging", "transport_limits", "cancellation"}
KEYWORDS = {"$schema", "title", "$defs", "$ref", "oneOf", "type", "const", "enum", "properties", "required", "additionalProperties", "items", "minItems", "maxItems", "uniqueItems", "minLength", "maxLength", "pattern", "minimum", "maximum"}


class ValidationError(ValueError):
    """A fixed diagnostic that never includes values from the input document."""


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "Duplicate JSON member")
        value[key] = item
    return value


def _reject_number(_value):
    raise ValidationError("Non-finite JSON number")


def _bounded(value, depth=0, budget=None):
    if budget is None:
        budget = [20000]
    budget[0] -= 1
    require(depth <= 40 and budget[0] >= 0, "JSON complexity limit exceeded")
    if isinstance(value, dict):
        for item in value.values():
            _bounded(item, depth + 1, budget)
    elif isinstance(value, list):
        for item in value:
            _bounded(item, depth + 1, budget)
    elif isinstance(value, float):
        require(math.isfinite(value), "Non-finite JSON number")


def load_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    return decode_json(raw)


def decode_json(raw):
    """Decode the same bounded JSON format from a local file or HTTP body."""
    require(len(raw) <= MAX_BYTES, "JSON byte limit exceeded")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_number)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValidationError("Invalid JSON document") from None
    _bounded(value)
    return value


def _equal(left, right):
    return type(left) is type(right) and left == right


def _validate(value, schema, root, location="document"):
    require(not (set(schema) - KEYWORDS), "Unsupported schema keyword")
    if "$ref" in schema:
        reference = schema["$ref"]
        require(reference.startswith("#/$defs/") and reference.count("/") == 2, "Non-local schema reference")
        name = reference.rsplit("/", 1)[1]
        require(name in root.get("$defs", {}), "Unknown schema reference")
        _validate(value, root["$defs"][name], root, location)
        return
    if "oneOf" in schema:
        matches = 0
        for option in schema["oneOf"]:
            try:
                _validate(value, option, root, location)
                matches += 1
            except ValidationError:
                pass
        require(matches == 1, location + ": invalid alternative")
    if "const" in schema:
        require(_equal(value, schema["const"]), location + ": incorrect constant")
    if "enum" in schema:
        require(any(_equal(value, item) for item in schema["enum"]), location + ": unknown enum value")
    kind = schema.get("type")
    expected = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}
    if kind:
        require(kind in expected, "Unsupported schema type")
        require(type(value) is expected[kind], location + ": incorrect type")
    if kind == "object":
        properties = schema["properties"]
        require(schema["additionalProperties"] is False, "Open object schema is forbidden")
        require(not (set(value) - set(properties)), location + ": unexpected member")
        require(set(schema["required"]) <= set(value), location + ": missing member")
        for key, child in properties.items():
            if key in value:
                _validate(value[key], child, root, location + "." + key)
    elif kind == "array":
        require(schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 128), location + ": invalid item count")
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True) for item in value]
            require(len(encoded) == len(set(encoded)), location + ": duplicate item")
        for index, item in enumerate(value):
            _validate(item, schema["items"], root, location + f"[{index}]")
    elif kind == "string":
        require(schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", MAX_BYTES), location + ": invalid text length")
        if "pattern" in schema:
            require(re.fullmatch(schema["pattern"], value, flags=re.ASCII) is not None, location + ": invalid text format")
    elif kind == "integer":
        require(schema.get("minimum", 0) <= value <= schema.get("maximum", MAX_BYTES), location + ": number outside range")


def _structure(value, schema_name):
    _bounded(value)
    schema = load_json(ROOT / "config" / schema_name)
    _validate(value, schema, schema)


def inventory_digest(manifest):
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def validate_manifest(manifest):
    _structure(manifest, "backend-compatibility.schema.json")
    ids = [item["id"] for item in manifest["backends"]]
    require(len(ids) == len(set(ids)) and set(ids) == set(BACKENDS), "Inventory must contain each known backend once")
    for backend in manifest["backends"]:
        repository, edition, header, scheme, scope = BACKENDS[backend["id"]]
        require((backend["repository"], backend["edition"]) == (repository, edition), "Backend repository/edition mismatch")
        contract = backend["contract"]
        require((contract["credential_header"], contract["credential_scheme"], contract["reader_scope"]) == (header, scheme, scope), "Backend credential contract mismatch")
        require(edition not in backend["unverified_editions"], "Reviewed edition cannot also be unverified")
        require(set(backend["unverified_editions"]) == ({"pro", "enterprise"} if backend["id"] == "bichon" else set()), "Unverified edition inventory mismatch")
        operations = contract["operations"]
        names = [item["id"] for item in operations]
        require(len(names) == len(set(names)), "Duplicate operation identifier")
        require(set(contract["required_checks"]) == set(names) | COMMON_CHECKS, "Required check inventory mismatch")
        for operation in operations:
            if operation["method"] == "POST":
                require(backend["id"] == "bichon" and operation["path"] == "/api/v1/search-messages", "Only Bichon read-only search may POST")
        identities = backend["execution"]["identities"]
        require(identities["adapter_commit"] == backend["release_evidence"]["adapter_commit"], "Release adapter revision mismatch")


def _ready(identities):
    return all(value["state"] == "recorded" for value in identities.values() if isinstance(value, dict))


def _execution(execution, required):
    checks = execution["checks"]
    ids = [check["id"] for check in checks]
    require(len(ids) == len(set(ids)), "Duplicate result check identifier")
    require(set(ids) <= required, "Unknown result check identifier")
    require(all(check["required"] for check in checks), "Required checks cannot be relabelled optional")
    expected = {name: sum(check["outcome"] == outcome for check in checks) for name, outcome in (("passed", "pass"), ("failed", "fail"), ("skipped", "skip"))}
    require(execution["counts"] == expected, "Check counts do not match coverage")
    state = execution["state"]
    if state == "not_run":
        require(not checks, "Unexecuted phase cannot contain check results")
    elif state == "passed":
        require(_ready(execution["identities"]), "Passing phase requires immutable evidence")
        require(set(ids) == required and expected["failed"] == expected["skipped"] == 0, "Passing phase requires every required check")
    elif state == "failed":
        require(expected["failed"] > 0, "Failed phase needs a failed check")


def validate_result(result, manifest):
    validate_manifest(manifest)
    _structure(result, "backend-compatibility-result.schema.json")
    require(result["inventory_digest"] == inventory_digest(manifest), "Result inventory digest mismatch")
    backend = next(item for item in manifest["backends"] if item["id"] == result["backend_id"])
    require(result["edition"] == backend["edition"], "Result edition is not inventoried")
    require(result["platform"] == backend["execution"]["platform"], "Result execution platform mismatch")
    baseline, candidate = result["baseline"], result["candidate"]
    require(baseline["version"] == backend["reviewed_version"], "Result baseline version mismatch")
    required = set(backend["contract"]["required_checks"])
    for execution in (baseline, candidate):
        _execution(execution, required)
        if result["adapter_track"] == "released":
            for field in ("app_commit", "adapter_commit"):
                require(execution["identities"][field] == backend["execution"]["identities"][field], "Released adapter identity mismatch")
    for field in ("app_commit", "adapter_commit", "fixture_commit", "recipe_commit", "contract_digest"):
        require(baseline["identities"][field] == candidate["identities"][field], "Baseline/candidate test inputs differ")
    if any(execution["state"] != "not_run" for execution in (baseline, candidate)):
        require(result["run_url"] is not None, "Executed evidence requires a workflow run reference")
    status, reason = result["status"], result["reason"]
    if status == "host_compatible":
        require(reason == "all_required_checks_passed" and baseline["state"] == candidate["state"] == "passed", "Compatibility requires complete baseline and candidate passes")
    elif status == "action_needed":
        if reason == "candidate_regression":
            require(baseline["state"] == "passed" and candidate["state"] == "failed" and _ready(candidate["identities"]), "Regression requires a passing baseline and identified failing candidate")
        else:
            require(reason == "security_review_required", "Action-needed reason mismatch")
    elif status == "infrastructure_failed":
        require(reason == "infrastructure_error" and (baseline["state"] in {"failed", "infrastructure_failed"} or candidate["state"] == "infrastructure_failed"), "Infrastructure failure requires supporting phase state")
    elif status == "queued":
        require(reason == "awaiting_execution" and baseline["state"] == candidate["state"] == "not_run", "Queued result cannot claim execution")
    else:
        require(reason == "evidence_missing", "Untested reason mismatch")
    if status == "host_compatible" or reason == "candidate_regression":
        catalog = backend["execution"]
        require(_ready(catalog["identities"]) and catalog["runtime_dependencies"]["state"] == "recorded", "Executable baseline recipe is not inventoried")
        for field in ("server_commit", "image_digest", "fixture_commit", "recipe_commit", "contract_digest"):
            require(baseline["identities"][field] == catalog["identities"][field], "Baseline evidence differs from inventory")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("manifest", "result"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--manifest", type=Path, default=ROOT / "config/backend-compatibility.json")
    args = parser.parse_args(argv)
    try:
        data = load_json(args.path)
        if args.kind == "manifest":
            validate_manifest(data)
        else:
            validate_result(data, load_json(args.manifest))
    except (ValidationError, OSError):
        # Do not echo filenames, untrusted keys, server messages or JSON values.
        print("Compatibility metadata rejected; check the documented schema and evidence rules.", file=sys.stderr)
        return 1
    print("Compatibility metadata valid; no server check or support promotion performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
