"""Offline, bounded OpenAPI structural signals; never a compatibility verdict."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

if __package__:
    from . import validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import validate as metadata

PROFILE_PATH = metadata.ROOT / "config/backend-contract-profiles.json"
BASELINES = metadata.ROOT / "config/backend-contracts"
MAX_FACTS = 4000
MAX_FINDINGS = 128
MAX_SNAPSHOT = 512 * 1024
NAME = r"[A-Za-z0-9_.-]{1,80}"
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
REF = r"#/components/(?:schemas|parameters|requestBodies|responses|securitySchemes|headers)/[^\s#]{1,240}"
UNKNOWN = {"schema_unavailable", "operation_undocumented", "missing_schema", "recursive_reference", "unsupported_schema_keyword", "missing_type", "unbounded_object", "missing_array_items", "success_response_missing", "preferred_media_missing", "unsupported_media_type", "parameter_undocumented", "unsupported_parameter", "unsupported_security", "app_auth_undocumented", "consumer_field_undocumented"}
ANNOTATIONS = {"title", "description", "deprecated", "readOnly", "writeOnly", "default"}
CONSTRAINTS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "minItems", "maxItems", "multipleOf", "uniqueItems"}
SCHEMA_KEYS = {"$ref", "type", "nullable", "properties", "required", "items", "additionalProperties", "enum", "format", "pattern", "example", "examples", *ANNOTATIONS, *CONSTRAINTS}


class ContractError(ValueError):
    def __init__(self, code="contract_invalid"):
        metadata.require(code in {"contract_invalid", "contract_reference_refused", "contract_capacity", "contract_baseline_invalid"}, "Unknown contract error")
        self.code = code
        super().__init__(code)


def require(condition, code="contract_invalid"):
    if not condition: raise ContractError(code)


def digest(value): return metadata.inventory_digest(value)
def byte_digest(raw): return "sha256:" + hashlib.sha256(raw).hexdigest()
def identifier(value):
    require(isinstance(value, str) and re.fullmatch(NAME, value))
    return value


def route(value):
    require(isinstance(value, str) and len(value) <= 240 and re.fullmatch(r"/[A-Za-z0-9_/{\}.-]+", value))
    names = re.findall(r"\{(" + NAME + r")\}", value)
    require(len(set(names)) == len(names))
    normalized = re.sub(r"\{" + NAME + r"\}", "{}", value)
    require("{" not in normalized.replace("{}", "") and "}" not in normalized.replace("{}", ""))
    return normalized, names


def profiles():
    value = metadata.load_json(PROFILE_PATH)
    require(set(value) == {"schema_version", "backends"} and type(value["schema_version"]) is int and value["schema_version"] == 1)
    require(isinstance(value["backends"], list) and [r["backend_id"] for r in value["backends"]] == list(metadata.BACKENDS))
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    metadata.validate_manifest(manifest)
    for profile, backend in zip(value["backends"], manifest["backends"]):
        require(set(profile) - {"generated_sources"} == {"backend_id", "version", "source_commit", "source_path", "source_digest", "schema_prefix", "response_fields", "source_reference"})
        require(profile["backend_id"] == backend["id"] and profile["version"] == backend["reviewed_version"])
        require(re.fullmatch(r"[0-9a-f]{40}", profile["source_commit"]) is not None)
        path = profile["source_path"]
        require(isinstance(path, str) and re.fullmatch(r"[A-Za-z0-9_./\[\]+-]{1,200}", path) and ".." not in path)
        require(profile["source_reference"] == f"https://github.com/{backend['repository']}/blob/{profile['source_commit']}/{path}")
        require(profile["source_digest"] is None or re.fullmatch(r"sha256:[0-9a-f]{64}", profile["source_digest"]))
        require(profile["schema_prefix"] in {"", "/api"})
        require(set(profile["response_fields"]) == {r["id"] for r in backend["contract"]["operations"]})
        for fields in profile["response_fields"].values():
            require(isinstance(fields, list) and len(fields) <= 20 and len(set(fields)) == len(fields))
            for field in fields:
                require(isinstance(field, str) and len(field) <= 200)
                require(re.fullmatch(r"(?:\[\]\.)?" + NAME + r"(?:\[\])?(?:\." + NAME + r"(?:\[\])?)*", field))
        if "generated_sources" in profile:
            validate_generated_sources(profile)
    return value, manifest


def validate_generated_sources(profile):
    """Reviewed captures only; this metadata never authorizes fetching an endpoint."""
    value = profile["generated_sources"]
    require(profile["backend_id"] == "bichon" and isinstance(value, dict))
    require(set(value) == {"endpoint", "platform", "edition", "inputs"})
    require(value["endpoint"] == "/api-docs/spec.json" and value["platform"] == "linux/amd64" and value["edition"] == "community")
    rows = value["inputs"]
    versions = ("2.4.2", "2.4.6", "2.4.8", "2.4.9", "2.5.0")
    require(isinstance(rows, list) and len(rows) == len(versions))
    recipe = metadata.load_json(metadata.ROOT / "config/bichon-disposable-recipe.json")
    require(set(recipe["candidates"]) == set(versions[1:]))
    for version, row in zip(versions, rows):
        identity = recipe if version == versions[0] else recipe["candidates"][version]
        snapshot = "bichon.json" if version == versions[0] else f"bichon-{version}.json"
        require(isinstance(row, dict) and row.get("version") == version)
        require(set(row) == {"version", "source_commit", "image", "source_digest", "source_bytes", "snapshot", "projection_digest"})
        require(all(row[key] == identity[key] for key in ("version", "source_commit", "image")))
        require(row["snapshot"] == snapshot and type(row["source_bytes"]) is int and 0 < row["source_bytes"] <= metadata.MAX_BYTES)
        require(all(isinstance(row[key], str) and re.fullmatch(r"sha256:[0-9a-f]{64}", row[key]) for key in ("source_digest", "projection_digest")))
    for key in ("source_digest", "image", "source_commit"):
        require(len({row[key] for row in rows}) == len(rows))
    require(all(rows[0][key] == profile[key] for key in ("version", "source_commit", "source_digest")))


def reviewed_digest(raw_digest, profile):
    return raw_digest == profile["source_digest"] or any(raw_digest == row["source_digest"] for row in profile.get("generated_sources", {}).get("inputs", []))


def media_type(value):
    """Bounded MIME syntax, without interpreting arbitrary quoted parameters."""
    token = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
    require(isinstance(value, str) and len(value) <= 256)
    parts = value.split(";")
    require(re.fullmatch(token + "/" + token, parts[0].strip(" \t")) is not None)
    base, parameters = parts[0].strip(" \t").lower(), {}
    for part in parts[1:]:
        match = re.fullmatch(r"[ \t]*(" + token + r")[ \t]*=[ \t]*(?:\"(" + token + r")\"|(" + token + r"))[ \t]*", part)
        require(match is not None)
        name, quoted, plain = match.groups()
        name = name.lower()
        require(name not in parameters)
        parameters[name] = (quoted or plain).lower()
    return base, parameters


def safe_references(value):
    """Inspect refs without following any URL/file or executing a schema regex."""
    if isinstance(value, dict):
        if "$ref" in value:
            require(isinstance(value["$ref"], str) and re.fullmatch(REF, value["$ref"]), "contract_reference_refused")
        for child in value.values(): safe_references(child)
    elif isinstance(value, list):
        for child in value: safe_references(child)


class Projector:
    def __init__(self, document):
        self.document, self.facts, self.unknown, self.budget = document, {}, set(), 12000

    def put(self, pointer, value):
        require(len(self.facts) < MAX_FACTS and len(pointer) <= 2048, "contract_capacity")
        self.facts[pointer] = value

    def dereference(self, value, stack=()):
        require(isinstance(value, dict))
        while "$ref" in value:
            reference = value["$ref"]
            require(re.fullmatch(REF, reference), "contract_reference_refused")
            if reference in stack:
                self.unknown.add("recursive_reference")
                return None, stack
            require(len(stack) < 24, "contract_capacity")
            if set(value) - {"$ref", "description", "summary"}:
                self.unknown.add("unsupported_schema_keyword")
                return None, stack
            stack = (*stack, reference)
            target = self.document
            for token in reference[2:].split("/"):
                require(re.search(r"~(?![01])", token) is None, "contract_reference_refused")
                token = token.replace("~1", "/").replace("~0", "~")
                require(isinstance(target, dict) and token in target, "contract_reference_refused")
                target = target[token]
            require(isinstance(target, dict), "contract_reference_refused")
            value = target
        return value, stack

    def schema(self, value, pointer, stack=(), depth=0):
        self.budget -= 1
        require(self.budget >= 0 and depth <= 24, "contract_capacity")
        if not isinstance(value, dict) or not value:
            self.unknown.add("missing_schema"); return
        if "$ref" in value and set(value) - {"$ref"}:
            self.put(pointer + "/reference_annotations", digest({key: child for key, child in value.items() if key != "$ref"}))
        resolved, stack = self.dereference(value, stack)
        if resolved is None:
            self.put(pointer + "/unexpanded", digest(value)); return
        value = resolved
        unknown = set(value) - SCHEMA_KEYS
        if unknown:
            self.unknown.add("unsupported_schema_keyword")
            self.put(pointer + "/unsupported", digest({key: value[key] for key in unknown}))
        types = value.get("type", [])
        types = [types] if isinstance(types, str) else types
        require(isinstance(types, list) and all(isinstance(t, str) and t in TYPES for t in types) and len(types) == len(set(types)))
        require(type(value.get("nullable", False)) is bool)
        if value.get("nullable") and "null" not in types: types = [*types, "null"]
        if not types: self.unknown.add("missing_type")
        self.put(pointer + "/type", sorted(types))
        for key in CONSTRAINTS:
            if key in value:
                expected = type(value[key]) is bool if key == "uniqueItems" else type(value[key]) in {int, float}
                if not expected: self.unknown.add("unsupported_schema_keyword")
                self.put(pointer + "/" + key, value[key] if expected else digest(value[key]))
        for low, high in (("minimum", "maximum"), ("minLength", "maxLength"), ("minItems", "maxItems")):
            if low in value and high in value and type(value[low]) in {int, float} and type(value[high]) in {int, float}:
                require(value[low] <= value[high])
        for key in ("minLength", "maxLength", "minItems", "maxItems"):
            if key in value: require(type(value[key]) is int and value[key] >= 0)
        if "multipleOf" in value: require(type(value["multipleOf"]) in {int, float} and value["multipleOf"] > 0)
        for key in ("format", "pattern", *ANNOTATIONS):
            if key in value: self.put(pointer + "/" + key, digest(value[key]))
        if "enum" in value:
            require(isinstance(value["enum"], list) and 0 < len(value["enum"]) <= 128)
            self.put(pointer + "/enum", sorted({digest(item) for item in value["enum"]}))
        properties = value.get("properties", {})
        required = value.get("required", [])
        require(isinstance(properties, dict) and len(properties) <= 128 and isinstance(required, list) and len(required) == len(set(required)) and all(isinstance(name, str) and name in properties for name in required))
        if "object" in types and not properties: self.unknown.add("unbounded_object")
        for name in sorted(properties):
            identifier(name)
            child = pointer + "/p:" + name
            self.put(child + "/exists", True)
            self.put(child + "/required", name in required)
            self.schema(properties[name], child, stack, depth + 1)
        if "array" in types or "items" in value:
            if "items" not in value: self.unknown.add("missing_array_items")
            else: self.schema(value["items"], pointer + "/items", stack, depth + 1)
        if "additionalProperties" in value:
            additional = value["additionalProperties"]
            require(type(additional) is bool or isinstance(additional, dict))
            self.put(pointer + "/additional", additional if type(additional) is bool else "schema")
            if isinstance(additional, dict): self.schema(additional, pointer + "/additionalSchema", stack, depth + 1)

    def auth(self, operation, contract):
        requirements = operation.get("security", self.document.get("security"))
        schemes = self.document.get("components", {}).get("securitySchemes", {})
        require(isinstance(schemes, dict))
        available, normalized = False, []
        if requirements is None:
            self.unknown.add("app_auth_undocumented"); requirements = []
        require(isinstance(requirements, list) and len(requirements) <= 16)
        for alternative in requirements:
            require(isinstance(alternative, dict) and len(alternative) <= 8)
            parts = []
            for name, scopes in sorted(alternative.items()):
                require(name in schemes and isinstance(scopes, list) and all(isinstance(s, str) for s in scopes))
                scheme, _ = self.dereference(schemes[name])
                require(isinstance(scheme, dict))
                require(all(isinstance(scheme[key], str) for key in ("type", "scheme", "in", "name") if key in scheme))
                structural = {key: scheme[key] for key in ("type", "scheme", "in", "name", "flows", "openIdConnectUrl") if key in scheme}
                parts.append(digest({"scheme": structural, "scopes": sorted(set(scopes))}))
                bearer = scheme.get("type") == "http" and scheme.get("scheme", "").lower() == "bearer" and contract["credential_scheme"] == "Bearer"
                api_key = scheme.get("type") == "apiKey" and scheme.get("in") == "header" and scheme.get("name", "").lower() == contract["credential_header"].lower()
                available |= len(alternative) == 1 and not scopes and (bearer or api_key)
                if scheme.get("type") not in {"http", "apiKey"}: self.unknown.add("unsupported_security")
            normalized.append(sorted(parts))
        self.put("auth/alternatives", sorted(normalized))
        self.put("auth/app_available", available)
        if not available: self.unknown.add("app_auth_undocumented")

    def operation(self, item, operation, names, contract, fields, binary):
        self.auth(operation, contract)
        if "description" in operation or "summary" in operation:
            self.put("operation/documentation", digest({key: operation[key] for key in ("description", "summary") if key in operation}))
        parameters = {}
        for group in (item.get("parameters", []), operation.get("parameters", [])):
            require(isinstance(group, list) and len(group) <= 128)
            seen = set()
            for raw in group:
                parameter, _ = self.dereference(raw)
                require(isinstance(parameter, dict) and parameter.get("in") in {"path", "query", "header", "cookie"})
                name, place = identifier(parameter.get("name")), parameter["in"]
                require((place, name) not in seen)
                seen.add((place, name)); parameters[(place, name)] = parameter
        for name in names:
            if ("path", name) not in parameters: self.unknown.add("parameter_undocumented")
        for (place, name), parameter in sorted(parameters.items()):
            if place == "path":
                require(name in names)
                name = str(names.index(name))
            pointer = "request/" + place + "/" + name
            required = parameter.get("required", False)
            require(type(required) is bool and (place != "path" or required))
            self.put(pointer + "/exists", True); self.put(pointer + "/required", required)
            self.put(pointer + "/serialization", digest({key: parameter.get(key) for key in ("style", "explode", "allowReserved", "allowEmptyValue")}))
            if "content" in parameter: self.unknown.add("unsupported_parameter")
            self.schema(parameter.get("schema"), pointer)
            if "description" in parameter: self.put(pointer + "/description", digest(parameter["description"]))
        body = operation.get("requestBody")
        self.put("request/body/exists", body is not None)
        if body is not None:
            body, _ = self.dereference(body)
            require(isinstance(body, dict) and type(body.get("required", False)) is bool)
            self.put("request/body/required", body.get("required", False))
            self.content(body.get("content", {}), "request/body", "application/json")
        responses = operation.get("responses", {})
        require(isinstance(responses, dict) and len(responses) <= 32 and all(re.fullmatch(r"[1-5][0-9]{2}|[1-5]XX|default", str(code)) for code in responses))
        self.put("response/status_codes", sorted(responses))
        if "200" not in responses: self.unknown.add("success_response_missing")
        for code, raw in sorted(responses.items()):
            response, _ = self.dereference(raw)
            require(isinstance(response, dict))
            pointer = "response/" + code
            if "headers" in response: self.put(pointer + "/headers", digest(response["headers"]))
            if code == "200":
                self.content(response.get("content", {}), pointer, "application/octet-stream" if binary else "application/json")
            elif "content" in response:
                self.content(response["content"], pointer, "application/json", fallback="text/plain")
        for field in fields:
            pointer = "response/200/body"
            for component in field.split("."):
                if component == "[]": pointer += "/items"; continue
                is_array = component.endswith("[]")
                pointer += "/p:" + component.removesuffix("[]")
                if pointer + "/exists" not in self.facts: self.unknown.add("consumer_field_undocumented")
                if is_array: pointer += "/items"
        return {"facts": dict(sorted(self.facts.items())), "unknown": sorted(self.unknown)}

    def content(self, content, pointer, preferred, fallback=None):
        require(isinstance(content, dict) and len(content) <= 16)
        self.put(pointer + "/media_types", sorted(digest(name) for name in content))
        variants = {}
        for name, value in content.items():
            base, parameters = media_type(name)
            # Never choose between competing exact/parameterized or case variants.
            require(base not in variants and isinstance(value, dict))
            variants[base] = parameters, value
        if preferred not in variants and fallback in variants: preferred = fallback
        if preferred not in variants:
            self.unknown.add("preferred_media_missing"); return
        parameters, value = variants[preferred]
        if parameters and not (preferred == "application/json" and parameters == {"charset": "utf-8"}):
            self.unknown.update({"preferred_media_missing", "unsupported_media_type"}); return
        self.schema(value.get("schema"), pointer + "/body")


def project(document, raw_digest, profile, backend, manifest):
    if document is not None:
        metadata._bounded(document)
        require(isinstance(document, dict) and isinstance(document.get("openapi"), str) and re.fullmatch(r"3\.(?:0|1)\.[0-9]+", document["openapi"]))
        require(isinstance(document.get("components", {}), dict))
        safe_references(document)
        require(isinstance(document.get("paths"), dict) and len(document["paths"]) <= 512)
    paths = {}
    for path, item in (document or {}).get("paths", {}).items():
        normalized, names = route(profile["schema_prefix"] + path)
        require(normalized not in paths and isinstance(item, dict))
        paths[normalized] = (item, names)
    operations = []
    for operation in backend["contract"]["operations"]:
        normalized, _ = route(operation["path"])
        item, names = paths.get(normalized, ({}, []))
        method = operation["method"].lower()
        if document is None or method not in item:
            data = {"facts": {}, "unknown": ["schema_unavailable" if document is None else "operation_undocumented"]}
        else:
            require(isinstance(item[method], dict))
            data = Projector(document).operation(item, item[method], names, backend["contract"], profile["response_fields"][operation["id"]], operation["id"] == "attachment")
        operations.append({"id": operation["id"], **data})
    result = {"schema_version": 1, "kind": "openapi_structural_projection", "backend_id": backend["id"], "inventory_digest": digest(manifest), "profile_digest": digest(profile), "input_digest": raw_digest, "provenance": "unavailable" if document is None else "reviewed_source" if reviewed_digest(raw_digest, profile) else "local_unverified", "operations": operations}
    result["projection_digest"] = digest(operations)
    validate_snapshot(result, profile, backend, manifest)
    return result


def validate_snapshot(value, profile, backend, manifest):
    metadata._bounded(value)
    require(isinstance(value, dict) and set(value) == {"schema_version", "kind", "backend_id", "inventory_digest", "profile_digest", "input_digest", "provenance", "operations", "projection_digest"}, "contract_baseline_invalid")
    require(type(value["schema_version"]) is int and value["schema_version"] == 1 and value["kind"] == "openapi_structural_projection" and value["backend_id"] == backend["id"], "contract_baseline_invalid")
    require(value["inventory_digest"] == digest(manifest) and value["profile_digest"] == digest(profile), "contract_baseline_invalid")
    require(value["input_digest"] is None or (isinstance(value["input_digest"], str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value["input_digest"])), "contract_baseline_invalid")
    expected = "unavailable" if value["input_digest"] is None else "reviewed_source" if reviewed_digest(value["input_digest"], profile) else "local_unverified"
    require(value["provenance"] == expected and isinstance(value["operations"], list) and [r["id"] for r in value["operations"]] == [r["id"] for r in backend["contract"]["operations"]], "contract_baseline_invalid")
    for row in value["operations"]:
        require(set(row) == {"id", "facts", "unknown"} and isinstance(row["facts"], dict) and len(row["facts"]) <= MAX_FACTS and isinstance(row["unknown"], list) and all(isinstance(r, str) and r in UNKNOWN for r in row["unknown"]) and row["unknown"] == sorted(set(row["unknown"])), "contract_baseline_invalid")
        require(bool(row["facts"]) or bool(row["unknown"]), "contract_baseline_invalid")
        for pointer, fact in row["facts"].items():
            require(isinstance(pointer, str) and len(pointer) <= 2048 and re.fullmatch(r"[A-Za-z0-9_.:/-]+", pointer), "contract_baseline_invalid")
            def safe(item):
                if isinstance(item, list): return len(item) <= 128 and all(safe(child) for child in item)
                return type(item) in {bool, int, float} or (isinstance(item, str) and (item in TYPES | {"schema"} or re.fullmatch(r"sha256:[0-9a-f]{64}|[1-5][0-9]{2}|[1-5]XX|default", item)))
            require(safe(fact), "contract_baseline_invalid")
    require(value["projection_digest"] == digest(value["operations"]) and len(json.dumps(value).encode()) <= MAX_SNAPSHOT, "contract_baseline_invalid")
    for source in profile.get("generated_sources", {}).get("inputs", []):
        if source["source_digest"] == value["input_digest"]:
            require(source["projection_digest"] == value["projection_digest"], "contract_baseline_invalid")


def change_kind(pointer, before, after):
    request = pointer.startswith("request/")
    key = pointer.rsplit("/", 1)[-1]
    if pointer.startswith("auth/"): return "potential_breaking"
    if key in ANNOTATIONS | {"pattern", "format", "serialization", "documentation", "reference_annotations", "unsupported", "unexpanded", "headers"}: return "review_required"
    if pointer.endswith("/required") and type(before) is bool and type(after) is bool:
        return "potential_breaking" if (after if request else before) else "additive"
    if pointer.endswith("/type") and isinstance(before, list) and isinstance(after, list):
        def accepted(items): return set(items) | ({"integer"} if "number" in items else set())
        old, new = accepted(before), accepted(after)
        return "additive" if (old <= new if request else new <= old) else "potential_breaking"
    if pointer.endswith("/enum"):
        if before is None: return "potential_breaking" if request else "additive"
        if after is None: return "additive" if request else "potential_breaking"
        return "additive" if (set(before) <= set(after) if request else set(after) <= set(before)) else "potential_breaking"
    if key in {"minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems"}:
        if before is None: return "potential_breaking" if request else "additive"
        if after is None: return "additive" if request else "potential_breaking"
        if type(before) in {int, float} and type(after) in {int, float}:
            tighter = after > before if key.startswith("min") else after < before
            return "potential_breaking" if (tighter if request else not tighter) else "additive"
    if after is None: return "potential_breaking"
    if before is None and request: return "potential_breaking" if pointer.endswith("/required") and after is True else "additive"
    return "review_required"


def compare(before, after, profile, backend, manifest):
    validate_snapshot(before, profile, backend, manifest); validate_snapshot(after, profile, backend, manifest)
    findings = []
    def add(operation, kind, code, pointer):
        require(len(findings) < MAX_FINDINGS, "contract_capacity")
        findings.append({"operation_id": operation, "kind": kind, "code": code, "location_digest": digest(pointer)})
    for old, new in zip(before["operations"], after["operations"]):
        operation = old["id"]
        for code in sorted(set(old["unknown"]) | set(new["unknown"])): add(operation, "review_required", code, code)
        if old["facts"] and not new["facts"]:
            add(operation, "potential_breaking", "operation_removed", operation); continue
        if not old["facts"] and new["facts"]:
            add(operation, "review_required", "coverage_added", operation); continue
        for pointer in sorted(set(old["facts"]) | set(new["facts"])):
            a, b = old["facts"].get(pointer), new["facts"].get(pointer)
            if a != b:
                kind = change_kind(pointer, a, b)
                parts = pointer.split("/")
                if len(parts) >= 4 and parts[0] == "request" and parts[1] in {"query", "header", "cookie"}:
                    entry = "/".join(parts[:3])
                    if entry + "/exists" not in old["facts"] and new["facts"].get(entry + "/required") is False:
                        kind = "additive"
                add(operation, kind, "structural_change", pointer)
    kinds = {row["kind"] for row in findings}
    status = next((kind for kind in ("potential_breaking", "review_required", "additive") if kind in kinds), "no_structural_change")
    return {"schema_version": 1, "scope": "selected_documented_openapi_structure_only", "backend_id": backend["id"], "status": status, "compatibility": "untested", "requires_live_tests": True, "baseline_provenance": before["provenance"], "candidate_provenance": after["provenance"], "baseline_projection_digest": before["projection_digest"], "candidate_projection_digest": after["projection_digest"], "counts": {kind: sum(r["kind"] == kind for r in findings) for kind in ("potential_breaking", "review_required", "additive")}, "findings": findings}


def extract(path, profile, backend, manifest):
    with Path(path).open("rb") as stream:
        raw = stream.read(metadata.MAX_BYTES + 1)
    require(len(raw) <= metadata.MAX_BYTES, "contract_capacity")
    for source in profile.get("generated_sources", {}).get("inputs", []):
        if byte_digest(raw) == source["source_digest"]: require(len(raw) == source["source_bytes"])
    return project(metadata.decode_json(raw), byte_digest(raw), profile, backend, manifest)


def reviewed_pair(profile, backend, manifest, candidate="2.4.6"):
    require("generated_sources" in profile)
    validate_generated_sources(profile)
    sources = profile["generated_sources"]["inputs"]
    selected = [row for row in sources[1:] if row["version"] == candidate]
    require(len(selected) == 1)
    sources = [sources[0], selected[0]]
    snapshots = []
    for source in sources:
        snapshot = metadata.load_json(BASELINES / source["snapshot"])
        validate_snapshot(snapshot, profile, backend, manifest)
        require(snapshot["input_digest"] == source["source_digest"] and snapshot["provenance"] == "reviewed_source", "contract_baseline_invalid")
        snapshots.append(snapshot)
    return {"scope": "reviewed_generated_openapi_structure_only", "backend_id": backend["id"], "sources": {**profile["generated_sources"], "inputs": sources}, "comparison": compare(*snapshots, profile, backend, manifest)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["extract", "compare", "baselines", "reviewed-pair"])
    parser.add_argument("--backend", choices=list(metadata.BACKENDS))
    parser.add_argument("--candidate", help="Reviewed Bichon version for reviewed-pair only")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--baseline", type=Path, help="Optional local raw OpenAPI baseline, otherwise the reviewed bundled projection")
    args = parser.parse_args(argv)
    try:
        config, manifest = profiles()
        require(args.candidate is None or args.mode == "reviewed-pair")
        if args.mode == "baselines":
            require(args.input is None and args.baseline is None)
            results = []
            for profile, backend in zip(config["backends"], manifest["backends"]):
                if args.backend and backend["id"] != args.backend: continue
                value = metadata.load_json(BASELINES / (backend["id"] + ".json"))
                validate_snapshot(value, profile, backend, manifest)
                require(value["input_digest"] == profile["source_digest"], "contract_baseline_invalid")
                results.append(compare(value, value, profile, backend, manifest))
            result = {"scope": "reviewed_schema_metadata_only", "backends": results}
            status = any(r["status"] in {"potential_breaking", "review_required"} for r in results)
        elif args.mode == "reviewed-pair":
            require(args.backend is not None and args.input is None and args.baseline is None)
            profile = next(r for r in config["backends"] if r["backend_id"] == args.backend)
            backend = next(r for r in manifest["backends"] if r["id"] == args.backend)
            result = reviewed_pair(profile, backend, manifest, args.candidate if args.candidate is not None else "2.4.6")
            status = result["comparison"]["status"] in {"potential_breaking", "review_required"}
        else:
            require(args.backend is not None and args.input is not None and (args.mode == "compare" or args.baseline is None))
            profile = next(r for r in config["backends"] if r["backend_id"] == args.backend)
            backend = next(r for r in manifest["backends"] if r["id"] == args.backend)
            candidate = extract(args.input, profile, backend, manifest)
            if args.mode == "extract": result, status = candidate, False
            else:
                before = extract(args.baseline, profile, backend, manifest) if args.baseline else metadata.load_json(BASELINES / (backend["id"] + ".json"))
                result = compare(before, candidate, profile, backend, manifest)
                status = result["status"] in {"potential_breaking", "review_required"}
        output = json.dumps(result, sort_keys=True, ensure_ascii=True)
        require(len(output.encode()) <= MAX_SNAPSHOT, "contract_capacity")
        print(output)
        return 1 if status else 0
    except (ValueError, TypeError, OSError, KeyError, StopIteration, RecursionError):
        print("Contract input refused; no network access, execution or remote writes were performed.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
