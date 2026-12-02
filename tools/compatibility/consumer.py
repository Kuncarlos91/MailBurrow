"""Pinned typed client expectations and fictional sample checks, entirely offline."""
from __future__ import annotations

import argparse
from datetime import date
import json
import math
from pathlib import Path
import re
import sys

if __package__:
    from . import contracts, validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import contracts, validate as metadata

CONFIG = metadata.ROOT / "config/backend-consumer-contracts.json"
FIXTURES = metadata.ROOT / "test/fixtures/compatibility/consumer-samples.json"
ADAPTERS = {"lib/archive_api.dart", "lib/archive_models.dart", "lib/open_archiver_api.dart", "lib/open_archiver_detail.dart", "lib/bichon_api.dart", "lib/search_filters.dart"}
MAX_BYTES = 1024 * 1024
MAX_DEPTH = 96
MAX_NODES = 20000
MAX_FINDINGS = 256
MAX_INT = 9223372036854775807
MIN_INT = -9223372036854775808
FORMATS = {"ma_id", "opaque_id", "positive_id", "content_hash", "storage_path", "oa_timestamp", "milliseconds", "date_label"}
ISSUES = {"missing_field", "unexpected_field", "type_mismatch", "out_of_range", "format_mismatch", "constant_mismatch", "not_ready", "context_mismatch", "unsafe_policy", "folder_limit", "duplicate_folder", "transfer_length"}


def require(condition):
    if not condition: raise ValueError("Consumer contract input refused")


def bounded(value, depth=0, budget=None):
    if budget is None: budget = [MAX_NODES]
    budget[0] -= 1
    require(depth <= MAX_DEPTH and budget[0] >= 0)
    if isinstance(value, dict):
        require(all(isinstance(key, str) for key in value))
        for child in value.values(): bounded(child, depth + 1, budget)
    elif isinstance(value, list):
        for child in value: bounded(child, depth + 1, budget)
    elif type(value) is float: require(math.isfinite(value))
    else: require(value is None or type(value) in {str, int, bool})


def load_json(path):
    with Path(path).open("rb") as stream: raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=metadata._unique_object, parse_constant=metadata._reject_number)
    bounded(value)
    return value


def resolve(node, definitions):
    seen = set()
    while "ref" in node:
        name = node["ref"]
        require(name in definitions and name not in seen)
        seen.add(name)
        target = definitions[name]
        node = {**target, **({"nullable": True} if node.get("nullable") else {})}
    return node


def validate_schema(node, definitions, depth=0):
    require(depth <= 24 and isinstance(node, dict))
    if "ref" in node:
        require(set(node) <= {"ref", "nullable"} and isinstance(node["ref"], str) and node["ref"] in definitions)
        require(type(node.get("nullable", False)) is bool)
        resolve(node, definitions)  # Alias-only cycles are invalid; value recursion is bounded separately.
        return
    if "any_of" in node:
        require(set(node) <= {"any_of", "nullable"} and isinstance(node["any_of"], list) and 1 <= len(node["any_of"]) <= 4)
        require(type(node.get("nullable", False)) is bool)
        for child in node["any_of"]: validate_schema(child, definitions, depth + 1)
        return
    kind = node.get("type")
    require(isinstance(kind, str) and kind in {"object", "array", "string", "integer", "number", "boolean", "null", "any"})
    allowed = {"type", "nullable", "const", "enum", "format"}
    if kind == "object": allowed |= {"fields", "required", "extra"}
    elif kind == "array": allowed |= {"items", "min_items", "max_items"}
    elif kind == "string": allowed |= {"min_length", "max_length"}
    elif kind in {"integer", "number"}: allowed |= {"minimum", "maximum"}
    require(set(node) <= allowed and type(node.get("nullable", False)) is bool)
    if "format" in node: require(isinstance(node["format"], str) and node["format"] in FORMATS)
    if "enum" in node: require(isinstance(node["enum"], list) and 1 <= len(node["enum"]) <= 32)
    for low, high in (("minimum", "maximum"), ("min_length", "max_length"), ("min_items", "max_items")):
        for key in (low, high):
            if key in node:
                require(type(node[key]) in ({int, float} if key in {"minimum", "maximum"} else {int}))
                if key not in {"minimum", "maximum"}: require(node[key] >= 0)
        if low in node and high in node: require(node[low] <= node[high])
    if kind == "object":
        fields, required = node.get("fields"), node.get("required")
        require(isinstance(fields, dict) and len(fields) <= 64 and isinstance(required, list) and all(isinstance(name, str) and name in fields for name in required) and len(set(required)) == len(required) and node.get("extra") in {"ignore", "refuse"})
        for name, child in fields.items():
            contracts.identifier(name); validate_schema(child, definitions, depth + 1)
    elif kind == "array":
        require("items" in node)
        validate_schema(node["items"], definitions, depth + 1)


def load_contracts():
    value = load_json(CONFIG)
    require(isinstance(value, dict) and set(value) == {"schema_version", "kind", "adapter_commit", "adapter_digest_mode", "inventory_digest", "adapter_sources", "backends"} and type(value["schema_version"]) is int and value["schema_version"] == 1 and value["kind"] == "typed_consumer_expectations" and value["adapter_digest_mode"] == "lf_normalized")
    require(isinstance(value["adapter_commit"], str) and re.fullmatch(r"[0-9a-f]{40}", value["adapter_commit"]))
    profiles, manifest = contracts.profiles()
    require(value["inventory_digest"] == contracts.digest(manifest))
    require(isinstance(value["adapter_sources"], list) and len(value["adapter_sources"]) == len(ADAPTERS) and {r["path"] for r in value["adapter_sources"]} == ADAPTERS)
    for source in value["adapter_sources"]:
        require(set(source) == {"path", "digest"})
        path = metadata.ROOT / source["path"]
        require(not path.is_symlink() and path.resolve().is_relative_to(metadata.ROOT.resolve()))
        with path.open("rb") as stream: raw = stream.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES and contracts.byte_digest(raw.replace(b"\r\n", b"\n")) == source["digest"])
    require(isinstance(value["backends"], list) and [r["backend_id"] for r in value["backends"]] == list(metadata.BACKENDS))
    for backend, inventory, profile in zip(value["backends"], manifest["backends"], profiles["backends"]):
        require(set(backend) == {"backend_id", "edition", "upstream_commit", "upstream_sources", "definitions", "operations", "contract_digest"} and backend["edition"] == inventory["edition"] and backend["upstream_commit"] == profile["source_commit"])
        require(isinstance(backend["upstream_sources"], list) and 1 <= len(backend["upstream_sources"]) <= 24)
        paths = set()
        for source in backend["upstream_sources"]:
            require(set(source) == {"path", "blob", "digest"} and isinstance(source["path"], str) and re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", source["path"]) and ".." not in source["path"] and source["path"] not in paths)
            paths.add(source["path"])
            require(isinstance(source["blob"], str) and re.fullmatch(r"[0-9a-f]{40}", source["blob"]) and isinstance(source["digest"], str) and re.fullmatch(r"sha256:[0-9a-f]{64}", source["digest"]))
        definitions = backend["definitions"]
        require(isinstance(definitions, dict) and 1 <= len(definitions) <= 64)
        for name, node in definitions.items(): contracts.identifier(name); validate_schema(node, definitions)
        require(isinstance(backend["operations"], list) and [r["id"] for r in backend["operations"]] == [r["id"] for r in inventory["contract"]["operations"]])
        for operation, original in zip(backend["operations"], inventory["contract"]["operations"]):
            require(set(operation) == {"id", "method", "path", "request", "response", "response_kind"} and all(operation[key] == original[key] for key in ("id", "method", "path")))
            require(operation["response_kind"] == ("synthetic_transfer_metadata" if operation["id"] == "attachment" else "json"))
            validate_schema(operation["request"], definitions); validate_schema(operation["response"], definitions)
        require(backend["contract_digest"] == contracts.digest({k: v for k, v in backend.items() if k != "contract_digest"}))
    return value, manifest


class Mismatch(ValueError):
    def __init__(self, code, location):
        require(code in ISSUES)
        self.code, self.location_digest = code, contracts.digest(location)
        super().__init__(code)


def fail(code, location): raise Mismatch(code, location)


def format_ok(kind, value):
    if kind in {"oa_timestamp", "milliseconds"}:
        if type(value) is not int: return False
        millis = value * 1000 if kind == "oa_timestamp" and -100000000000 <= value <= 100000000000 else value
        return -8640000000000000 <= millis <= 8640000000000000
    if not isinstance(value, str): return False
    if kind == "ma_id": return re.fullmatch(r"0|[1-9][0-9]*", value) is not None
    if kind == "positive_id": return re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None and int(value) <= 9223372036854775807
    if kind == "opaque_id": return re.fullmatch(r"[A-Za-z0-9-]{1,64}", value) is not None
    if kind == "content_hash": return re.fullmatch(r"[A-Za-z0-9]{1,128}", value) is not None
    if kind == "date_label":
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None: return False
        try: date.fromisoformat(value); return True
        except ValueError: return False
    return bool(value) and all(ord(char) >= 0x20 and ord(char) != 0x7f for char in value)


def match(value, node, definitions, location=(), depth=0, budget=None):
    if budget is None: budget = [MAX_NODES]
    budget[0] -= 1
    require(depth <= MAX_DEPTH and budget[0] >= 0)
    node = resolve(node, definitions)
    if value is None and node.get("nullable"): return
    if "any_of" in node:
        for alternative in node["any_of"]:
            try: match(value, alternative, definitions, location, depth, budget); return
            except Mismatch: pass
        fail("type_mismatch", location)
    kind = node["type"]
    checks = {"object": type(value) is dict, "array": type(value) is list, "string": type(value) is str, "integer": type(value) is int, "number": type(value) in {int, float}, "boolean": type(value) is bool, "null": value is None, "any": True}
    if not checks[kind]: fail("type_mismatch", location)
    if "const" in node and not metadata._equal(value, node["const"]): fail("constant_mismatch", location)
    if "enum" in node and not any(metadata._equal(value, candidate) for candidate in node["enum"]): fail("constant_mismatch", location)
    if kind == "object":
        for field in node["required"]:
            if field not in value: fail("missing_field", (*location, field))
        if node["extra"] == "refuse" and set(value) - set(node["fields"]): fail("unexpected_field", location)
        for name, child in node["fields"].items():
            if name in value: match(value[name], child, definitions, (*location, name), depth + 1, budget)
    elif kind == "array":
        if not node.get("min_items", 0) <= len(value) <= node.get("max_items", MAX_NODES): fail("out_of_range", location)
        for index, item in enumerate(value): match(item, node["items"], definitions, (*location, index), depth + 1, budget)
    elif kind == "string":
        length = len(value.encode("utf-16-le", errors="surrogatepass")) // 2
        if not node.get("min_length", 0) <= length <= node.get("max_length", MAX_BYTES): fail("out_of_range", location)
    elif kind in {"integer", "number"}:
        if type(value) is float and not math.isfinite(value): fail("out_of_range", location)
        if kind == "integer" and not MIN_INT <= value <= MAX_INT: fail("out_of_range", location)
        if ("minimum" in node and value < node["minimum"]) or ("maximum" in node and value > node["maximum"]): fail("out_of_range", location)
    if "format" in node and not format_ok(node["format"], value): fail("format_mismatch", location)


def check_sample(backend, operation_id, request, response):
    bounded(request); bounded(response)
    require(isinstance(operation_id, str) and any(row["id"] == operation_id for row in backend["operations"]))
    operation = next(row for row in backend["operations"] if row["id"] == operation_id)
    try:
        match(request, operation["request"], backend["definitions"], ("request",))
        identity, op = backend["backend_id"], operation["id"]
        if identity == "open-archiver" and op == "message" and request["context"]["preserve_original_file"] is not False: fail("unsafe_policy", ("request", "context"))
        if identity == "open-archiver" and op == "attachment" and request["query"]["path"] != request["context"]["storage_path"]: fail("context_mismatch", ("request", "query"))
        if identity == "bichon" and op == "attachment" and request["query"]["content_hash"] != request["context"]["content_hash"]: fail("context_mismatch", ("request", "query"))
        if identity == "bichon" and op == "folders" and isinstance(response, dict) and response.get("status") in ("fetching", "error"): fail("not_ready", ("response", "status"))
        match(response, operation["response"], backend["definitions"], ("response",))
        if op == "attachment":
            expected = request["context"]["expected_bytes"] if identity != "mail-archiver" else None
            if expected is not None and (response["received_bytes"] != expected or (response["content_length"] >= 0 and response["content_length"] != expected)): fail("transfer_length", ("response",))
        if identity == "mail-archiver" and op == "folders":
            pending, seen, count = [(node, 0) for node in response], set(), 0
            while pending:
                node, level = pending.pop(); count += 1
                if count > 2000 or level > 32: fail("folder_limit", ("response",))
                if node["fullPath"] in seen: fail("duplicate_folder", ("response",))
                seen.add(node["fullPath"])
                pending.extend((child, level + 1) for child in node.get("children") or [])
        if identity == "open-archiver" and op == "message":
            if response.get("ingestionSourceId") is not None and response["ingestionSourceId"] != request["context"]["source_id"]: fail("context_mismatch", ("response", "ingestionSourceId"))
        if identity == "bichon":
            if op == "folders":
                if response["status"] != "ready": fail("not_ready", ("response", "status"))
                seen = set()
                for mailbox in response["mailboxes"]:
                    if mailbox["account_id"] != int(request["path"]["account_id"]): fail("context_mismatch", ("response", "mailboxes"))
                    if mailbox["name"] in seen: fail("duplicate_folder", ("response", "mailboxes"))
                    seen.add(mailbox["name"])
                    delimiter = mailbox.get("delimiter") or ""
                    if delimiter and len(mailbox["name"].split(delimiter)) - 1 > 32: fail("folder_limit", ("response", "mailboxes"))
            if op in {"browse", "search", "message"}:
                for row in response["items"] if op in {"browse", "search"} else [response]:
                    account = request["body"]["filter"]["account_ids"][0] if op in {"browse", "search"} else int(request["path"]["account_id"])
                    if row["account_id"] != account: fail("context_mismatch", ("response", "account_id"))
                    if op == "message" and row["id"] != request["path"]["message_id"]: fail("context_mismatch", ("response", "id"))
                    if op in {"browse", "search"}:
                        count = row.get("regular_attachment_count")
                        if count is None: count = row.get("attachment_count")
                        if type(count) is not int or not 0 <= count <= MAX_INT: fail("type_mismatch", ("response", "attachment_count"))
                        mailboxes = request["body"]["filter"].get("mailbox_ids")
                        if mailboxes and (type(row.get("mailbox_id")) is not int or row["mailbox_id"] != mailboxes[0]): fail("context_mismatch", ("response", "mailbox_id"))
            if op == "message_content":
                for attachment in response.get("attachments") or []:
                    if attachment["inline"]: continue
                    # The adapter skips inline records before consulting their other fields.
                    match(attachment, backend["definitions"]["regular_attachment"], backend["definitions"], ("response", "attachments"))
        return {"outcome": "accept", "issue": None}
    except Mismatch as error:
        return {"outcome": "refuse", "issue": {"code": error.code, "location_digest": error.location_digest}}


def fixture_report(value, config, selected):
    require(isinstance(selected, list) and selected and len(set(selected)) == len(selected) and set(selected) <= set(metadata.BACKENDS))
    require(isinstance(value, dict) and set(value) == {"schema_version", "scope", "backends"} and type(value["schema_version"]) is int and value["schema_version"] == 1 and value["scope"] == "fictional_consumer_samples")
    require(isinstance(value["backends"], list) and [r["backend_id"] for r in value["backends"]] == list(metadata.BACKENDS))
    reports = []
    for batch, backend in zip(value["backends"], config["backends"]):
        require(set(batch) == {"backend_id", "cases"} and isinstance(batch["cases"], list) and len(batch["cases"]) <= 128)
        if backend["backend_id"] not in selected: continue
        seen, coverage, mismatches = set(), {row["id"]: set() for row in backend["operations"]}, []
        for case in batch["cases"]:
            require(isinstance(case, dict) and set(case) == {"id", "operation_id", "request", "response", "expected"})
            contracts.identifier(case["id"]); require(case["id"] not in seen and case["operation_id"] in coverage and case["expected"] in {"accept", "refuse"})
            seen.add(case["id"])
            result = check_sample(backend, case["operation_id"], case["request"], case["response"])
            coverage[case["operation_id"]].add(case["expected"])
            if result["outcome"] != case["expected"]:
                mismatches.append({"case_digest": contracts.digest(case["id"]), "operation_id": case["operation_id"], **result})
        require(all(outcomes == {"accept", "refuse"} for outcomes in coverage.values()))
        reports.append({"backend_id": backend["backend_id"], "contract_digest": backend["contract_digest"], "operations": list(coverage), "cases": len(batch["cases"]), "status": "fixture_checks_passed" if not mismatches else "fixture_mismatch", "mismatches": mismatches})
    return {"schema_version": 1, "scope": "typed_consumer_fixtures_only", "compatibility": "untested", "requires_live_tests": True, "selected_backends": selected, "backends": reports}


def audit(config, manifest, selected):
    require(isinstance(selected, list) and selected and len(set(selected)) == len(selected) and set(selected) <= set(metadata.BACKENDS))
    profiles, _ = contracts.profiles()
    findings = []
    def add(backend, operation, code, pointer):
        require(len(findings) < MAX_FINDINGS)
        findings.append({"backend_id": backend, "operation_id": operation, "code": code, "location_digest": contracts.digest(pointer)})
    def walk(node, definitions, pointer, facts, backend, operation, seen=()):
        if "ref" in node:
            name = node["ref"]
            if name in seen: add(backend, operation, "recursive_consumer_guard", pointer); return
            seen = (*seen, name)
        node = resolve(node, definitions)
        if "any_of" in node:
            types = {resolve(child, definitions)["type"] for child in node["any_of"]}
        else: types = {node["type"]}
        if "any" in types: return
        if node.get("nullable"): types.add("null")
        actual = facts.get(pointer + "/type")
        if actual is None: add(backend, operation, "field_undocumented", pointer); return
        if set(actual) - types: add(backend, operation, "declared_type_exceeds_consumer", pointer)
        if node.get("type") == "object":
            for name, child in node["fields"].items():
                child_pointer = pointer + "/p:" + name
                if name in node["required"] and facts.get(child_pointer + "/required") is not True: add(backend, operation, "required_presence_unproven", child_pointer)
                walk(child, definitions, child_pointer, facts, backend, operation, seen)
        elif node.get("type") == "array": walk(node["items"], definitions, pointer + "/items", facts, backend, operation, seen)
    for backend, original, profile in zip(config["backends"], manifest["backends"], profiles["backends"]):
        if backend["backend_id"] not in selected: continue
        snapshot = metadata.load_json(contracts.BASELINES / (backend["backend_id"] + ".json"))
        contracts.validate_snapshot(snapshot, profile, original, manifest)
        for operation, projection in zip(backend["operations"], snapshot["operations"]):
            if not projection["facts"]: add(backend["backend_id"], operation["id"], "schema_unavailable", operation["id"]); continue
            if operation["response_kind"] == "synthetic_transfer_metadata": add(backend["backend_id"], operation["id"], "binary_transport_unexecuted", operation["id"]); continue
            walk(operation["response"], backend["definitions"], "response/200/body", projection["facts"], backend["backend_id"], operation["id"])
    return {"schema_version": 1, "scope": "consumer_expectations_against_documentation_only", "status": "review_required", "compatibility": "untested", "source_evidence": "reviewed_source_only", "requires_live_tests": True, "selected_backends": selected, "findings": findings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["fixtures", "audit"])
    parser.add_argument("--backend", choices=["all", *metadata.BACKENDS], default="all")
    parser.add_argument("--input", type=Path)
    args = parser.parse_args(argv)
    try:
        config, manifest = load_contracts()
        selected = list(metadata.BACKENDS) if args.backend == "all" else [args.backend]
        if args.mode == "fixtures":
            result = fixture_report(load_json(args.input or FIXTURES), config, selected)
            status = any(row["status"] != "fixture_checks_passed" for row in result["backends"])
        else:
            require(args.input is None)
            result, status = audit(config, manifest, selected), True
        output = json.dumps(result, sort_keys=True, ensure_ascii=True)
        require(len(output.encode("utf-8")) <= 96 * 1024)
        print(output)
        return 1 if status else 0
    except (ValueError, TypeError, OSError, KeyError, StopIteration, RecursionError):
        print("Consumer contract input refused; no network access, server execution or remote writes occurred.", file=sys.stderr)
        return 2


if __name__ == "__main__": raise SystemExit(main())
