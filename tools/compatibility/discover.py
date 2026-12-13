"""Read release metadata and prepare local compatibility issue proposals.

Default execution is a dry run. The only remote operation is an explicitly
selected GET against allowlisted public GitHub repositories. No issue, workflow,
server, image, support matrix or release is changed by this tool.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from . import validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import validate as metadata

MAX_PAGES = 20
MAX_CANDIDATES = 500
MAX_OBSERVATIONS = 16
MAX_REQUESTS = 200
ERRORS = ("rate_limited", "authentication_failed", "source_unavailable", "upstream_unavailable", "malformed_response", "pagination_incomplete", "state_capacity", "request_budget_exhausted")
SHA_PATTERN = r"[0-9a-f]{40}"
DIGEST_PATTERN = r"sha256:[0-9a-f]{64}"
TAG_PATTERN = r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,79}"
TIME_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"


class DiscoveryError(ValueError):
    def __init__(self, code, http_status=None):
        metadata.require(code in ERRORS, "Unknown discovery error code")
        self.code = code
        self.http_status = http_status
        super().__init__(code)


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _text(pattern, maximum=160):
    return {"type": "string", "minLength": 1, "maxLength": maximum, "pattern": "^" + pattern + "$"}


def _array(item, maximum, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def _nullable(schema):
    return {"oneOf": [{"type": "null"}, schema]}


def _pin(pattern, reasons):
    return {"oneOf": [_object({"state": {"const": "recorded"}, "value": _text(pattern)}), _object({"state": {"const": "unresolved"}, "reason": {"enum": reasons}})]}


_digest = _text(DIGEST_PATTERN)
_origin = {"enum": ["fixture", "github"]}
_timestamp = _text(TIME_PATTERN)
_positive = {"type": "integer", "minimum": 1, "maximum": 2**53 - 1}
_observation = _object({
    "fingerprint": _digest, "metadata_digest": _digest, "inventory_digest": _digest,
    "tag": _nullable(_text(TAG_PATTERN, 80)), "prerelease": {"type": "boolean"},
    "source_commit": _pin(SHA_PATTERN, ["tag_unresolved", "unsafe_tag"]), "image_digest": _pin(DIGEST_PATTERN, ["image_unresolved"]), "origin": _origin,
})
_candidate = _object({
    "release_id": _positive, "issue_key": _text(r"[a-z-]+:[a-z-]+:[1-9][0-9]*"),
    "current_fingerprint": _digest,
    "first_seen": _timestamp, "last_seen": _timestamp,
    "observations": _array(_observation, MAX_OBSERVATIONS, 1),
    "reporting": _object({"issue_number": _nullable(_positive), "reported_fingerprint": _nullable(_digest)}),
})
STATE_SCHEMA = _object({
    "schema_version": {"const": 1}, "inventory_digest": _digest,
    "generation": {"type": "integer", "minimum": 0, "maximum": 2**53 - 1},
    "sources": _array(_object({
        "backend_id": {"enum": list(metadata.BACKENDS)},
        "last_success": _nullable(_object({"at": _timestamp, "origin": _origin})),
        "last_error": _nullable(_object({"at": _timestamp, "code": {"enum": list(ERRORS)}})),
        "candidates": _array(_candidate, MAX_CANDIDATES),
    }), 3, 3),
})


def digest(value):
    return metadata.inventory_digest(value)


def _timestamp_value(value):
    metadata.require(isinstance(value, str) and re.fullmatch(TIME_PATTERN, value), "Invalid poll timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise metadata.ValidationError("Invalid poll timestamp") from None


def initial_state(manifest):
    metadata.validate_manifest(manifest)
    return {"schema_version": 1, "inventory_digest": digest(manifest), "generation": 0,
            "sources": [{"backend_id": backend["id"], "last_success": None, "last_error": None, "candidates": []} for backend in manifest["backends"]]}


def issue_key(backend, release_id):
    return f"{backend['id']}:{backend['edition']}:{release_id}"


def observation_fingerprint(backend, release_id, observation):
    content = {key: value for key, value in observation.items() if key != "fingerprint"}
    return digest({"backend": backend["id"], "edition": backend["edition"], "release_id": release_id, "observation": content})


def validate_state(state, manifest):
    metadata.validate_manifest(manifest)
    metadata._bounded(state)
    metadata._validate(state, STATE_SCHEMA, STATE_SCHEMA)
    by_id = {backend["id"]: backend for backend in manifest["backends"]}
    ids = [source["backend_id"] for source in state["sources"]]
    metadata.require(len(set(ids)) == 3, "Discovery state must contain each backend once")
    for source in state["sources"]:
        for poll in (source["last_success"], source["last_error"]):
            if poll:
                _timestamp_value(poll["at"])
        release_ids = set()
        backend = by_id[source["backend_id"]]
        for candidate in source["candidates"]:
            metadata.require(candidate["release_id"] not in release_ids, "Duplicate discovery candidate")
            release_ids.add(candidate["release_id"])
            metadata.require(candidate["issue_key"] == issue_key(backend, candidate["release_id"]), "Candidate issue identity mismatch")
            metadata.require(_timestamp_value(candidate["first_seen"]) <= _timestamp_value(candidate["last_seen"]), "Candidate clock moved backwards")
            fingerprints = set()
            for observation in candidate["observations"]:
                fingerprint = observation["fingerprint"]
                metadata.require(fingerprint not in fingerprints and fingerprint == observation_fingerprint(backend, candidate["release_id"], observation), "Invalid or duplicate discovery observation")
                fingerprints.add(fingerprint)
            reported = candidate["reporting"]["reported_fingerprint"]
            metadata.require(candidate["current_fingerprint"] in fingerprints, "Current observation is absent")
            metadata.require(reported is None or reported in fingerprints, "Reported observation is absent")
            metadata.require(candidate["reporting"]["issue_number"] is not None or reported is None, "Uncreated issue cannot be reported")


def _fields(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise DiscoveryError("malformed_response")


class FixtureSource:
    origin = "fixture"

    def __init__(self, document):
        _fields(document, ("schema_version", "sources"))
        if type(document["schema_version"]) is not int or document["schema_version"] != 1 or not isinstance(document["sources"], list):
            raise DiscoveryError("malformed_response")
        self.sources = {}
        for source in document["sources"]:
            _fields(source, ("backend_id", "pages", "identities"))
            backend_id = source["backend_id"]
            if not isinstance(backend_id, str) or backend_id not in metadata.BACKENDS or backend_id in self.sources or not isinstance(source["pages"], list) or not isinstance(source["identities"], dict):
                raise DiscoveryError("malformed_response")
            self.sources[backend_id] = source

    def page(self, backend, number):
        source = self.sources.get(backend["id"])
        if source is None or number > len(source["pages"]):
            raise DiscoveryError("pagination_incomplete")
        return source["pages"][number - 1]

    def identity(self, backend, release_id, tag):
        value = self.sources[backend["id"]]["identities"].get(str(release_id))
        if value is None:
            return unresolved("tag_unresolved"), unresolved("image_unresolved")
        _fields(value, ("source_commit", "image_digest"))
        pins = []
        for name, pattern, reason in (("source_commit", SHA_PATTERN, "tag_unresolved"), ("image_digest", DIGEST_PATTERN, "image_unresolved")):
            item = value[name]
            if item is not None and (not isinstance(item, str) or re.fullmatch(pattern, item) is None):
                raise DiscoveryError("malformed_response")
            pins.append({"state": "recorded", "value": item} if item else unresolved(reason))
        return tuple(pins)


def unresolved(reason):
    return {"state": "unresolved", "reason": reason}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubSource:
    origin = "github"

    def __init__(self, token=None):
        # Hosted GITHUB_TOKEN values are not limited to [A-Za-z0-9_]; accept any
        # visible ASCII so the header cannot carry whitespace, CR/LF or non-ASCII.
        if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token)):
            raise DiscoveryError("authentication_failed")
        self.token = token
        self.opener = build_opener(_NoRedirect())
        self.requests = 0
        self.deadline = time.monotonic() + 180
        self.last_link = None

    def _get(self, backend, suffix):
        # Neither release text nor URLs supplied by an API response choose a host.
        if backend["id"] not in metadata.BACKENDS or backend["repository"] != metadata.BACKENDS[backend["id"]][0]:
            raise DiscoveryError("source_unavailable")
        return self._request("GET", "/repos/" + backend["repository"] + suffix)

    def _request(self, method, path, payload=None):
        """Shared bounded transport; callers enforce their own closed route policy."""
        self.last_link = None
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        if data is not None and len(data) > metadata.MAX_BYTES:
            raise DiscoveryError("malformed_response")
        for attempt in range(2):
            if self.requests >= MAX_REQUESTS or time.monotonic() >= self.deadline:
                raise DiscoveryError("request_budget_exhausted")
            self.requests += 1
            request = Request("https://api.github.com" + path, data=data, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "MailBurrow-compatibility-discovery"}, method=method)
            if data is not None:
                request.add_header("Content-Type", "application/json")
            if self.token:
                request.add_header("Authorization", "Bearer " + self.token)
            try:
                with self.opener.open(request, timeout=15) as response:
                    chunks, total = [], 0
                    while True:
                        if time.monotonic() >= self.deadline:
                            raise DiscoveryError("request_budget_exhausted")
                        chunk = response.read1(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > metadata.MAX_BYTES:
                            raise DiscoveryError("malformed_response")
                        chunks.append(chunk)
                    value = metadata.decode_json(b"".join(chunks))
                    if getattr(self, "capture_links", False):
                        headers = response.headers
                        links = headers.get_all("Link", []) if hasattr(headers, "get_all") else [headers.get("Link", "")]
                        if len(links) > 16 or not all(isinstance(link, str) for link in links):
                            raise DiscoveryError("malformed_response")
                        link = ",".join(links)
                        if len(link) > 8192:
                            raise DiscoveryError("malformed_response")
                        self.last_link = link
                    return value
            except HTTPError as error:
                # Retry only a short provider-requested delay, then defer visibly.
                delay = error.headers.get("Retry-After", "")
                limited = error.code == 429 or (error.code == 403 and (delay or error.headers.get("X-RateLimit-Remaining") == "0"))
                error.close()
                if method == "GET" and limited and attempt == 0 and delay in {"0", "1", "2"} and time.monotonic() + int(delay) < self.deadline:
                    time.sleep(int(delay))
                    continue
                if limited:
                    raise DiscoveryError("rate_limited", error.code) from None
                code = "authentication_failed" if error.code in {401, 403} else "source_unavailable" if error.code == 404 else "upstream_unavailable"
                raise DiscoveryError(code, error.code) from None
            except (URLError, OSError, HTTPException):
                raise DiscoveryError("upstream_unavailable") from None
            except metadata.ValidationError:
                raise DiscoveryError("malformed_response") from None

    def page(self, backend, number):
        releases = self._get(backend, f"/releases?per_page=100&page={number}")
        if not isinstance(releases, list) or len(releases) > 100:
            raise DiscoveryError("malformed_response")
        return {"releases": releases, "has_next": len(releases) == 100}

    def identity(self, backend, release_id, tag):
        if not isinstance(tag, str) or re.fullmatch(TAG_PATTERN, tag) is None:
            return unresolved("unsafe_tag"), unresolved("image_unresolved")
        try:
            response = self._get(backend, "/git/ref/tags/" + quote(tag, safe=""))
            if not isinstance(response, dict) or response.get("ref") != "refs/tags/" + tag:
                raise DiscoveryError("malformed_response")
            seen = set()
            for _ in range(5):
                target = response.get("object")
                if not isinstance(target, dict):
                    raise DiscoveryError("malformed_response")
                sha, kind = target.get("sha"), target.get("type")
                if not isinstance(sha, str) or re.fullmatch(SHA_PATTERN, sha) is None:
                    raise DiscoveryError("malformed_response")
                if kind == "commit":
                    return {"state": "recorded", "value": sha}, unresolved("image_unresolved")
                if kind != "tag" or sha in seen:
                    raise DiscoveryError("malformed_response")
                seen.add(sha)
                response = self._get(backend, "/git/tags/" + sha)
                if not isinstance(response, dict) or response.get("sha") != sha:
                    raise DiscoveryError("malformed_response")
            raise DiscoveryError("malformed_response")
        except DiscoveryError as error:
            if error.code == "source_unavailable":
                return unresolved("tag_unresolved"), unresolved("image_unresolved")
            raise


def _release(value):
    if not isinstance(value, dict):
        raise DiscoveryError("malformed_response")
    if type(value.get("id")) is not int or not 1 <= value["id"] <= 2**53 - 1 or type(value.get("draft")) is not bool or type(value.get("prerelease")) is not bool:
        raise DiscoveryError("malformed_response")
    if value["draft"]:
        return None
    fields = ("id", "tag_name", "draft", "prerelease", "name", "body", "target_commitish", "published_at", "updated_at", "assets")
    if not set(fields) <= set(value):
        raise DiscoveryError("malformed_response")
    for field in ("tag_name", "target_commitish", "name", "body"):
        item = value[field]
        if (item is None and field in {"name", "body"}) or (isinstance(item, str) and len(item) <= 512 * 1024):
            continue
        raise DiscoveryError("malformed_response")
    for field in ("published_at", "updated_at"):
        try:
            _timestamp_value(value[field])
        except metadata.ValidationError:
            raise DiscoveryError("malformed_response") from None
    if not isinstance(value["assets"], list) or len(value["assets"]) > 100:
        raise DiscoveryError("malformed_response")
    assets = []
    asset_ids = set()
    for asset in value["assets"]:
        if not isinstance(asset, dict) or type(asset.get("id")) is not int or not 1 <= asset["id"] <= 2**53 - 1 or asset["id"] in asset_ids:
            raise DiscoveryError("malformed_response")
        if not isinstance(asset.get("name"), str) or len(asset["name"]) > 1024 or type(asset.get("size")) is not int or not 0 <= asset["size"] <= 2**53 - 1:
            raise DiscoveryError("malformed_response")
        asset_digest = asset.get("digest")
        if asset_digest is not None and (not isinstance(asset_digest, str) or len(asset_digest) > 128):
            raise DiscoveryError("malformed_response")
        asset_ids.add(asset["id"])
        assets.append({"id": asset["id"], "name": asset["name"], "size": asset["size"], "digest": asset_digest})
    # Ignore download counters, response URLs and uploader metadata. They must
    # neither choose an execution endpoint nor generate noisy candidate updates.
    result = {field: value[field] for field in fields if field != "assets"}
    result["assets"] = sorted(assets, key=lambda asset: asset["id"])
    return result


def _scan(source, backend, inventory_hash, include_prereleases):
    observations, seen = [], {}
    for number in range(1, MAX_PAGES + 1):
        page = source.page(backend, number)
        _fields(page, ("releases", "has_next"))
        if type(page["has_next"]) is not bool or not isinstance(page["releases"], list) or len(page["releases"]) > 100:
            raise DiscoveryError("malformed_response")
        new_ids = 0
        for raw in page["releases"]:
            release = _release(raw)
            if release is None or (release["prerelease"] and not include_prereleases):
                continue
            release_id, metadata_hash = release["id"], digest(release)
            if release_id in seen:
                if seen[release_id] != metadata_hash:
                    raise DiscoveryError("pagination_incomplete")
                continue
            seen[release_id] = metadata_hash
            new_ids += 1
            raw_tag = release["tag_name"]
            tag = raw_tag if re.fullmatch(TAG_PATTERN, raw_tag) else None
            commit, image = source.identity(backend, release_id, tag) if tag else (unresolved("unsafe_tag"), unresolved("image_unresolved"))
            observation = {"metadata_digest": metadata_hash, "inventory_digest": inventory_hash, "tag": tag, "prerelease": release["prerelease"], "source_commit": commit, "image_digest": image, "origin": source.origin}
            observation["fingerprint"] = observation_fingerprint(backend, release_id, observation)
            observations.append((release_id, observation))
        # Also allow full pages of intentionally excluded prereleases/drafts.
        if not page["has_next"]:
            return observations
        if not page["releases"] or (not new_ids and any(_release(raw) is not None and not raw["prerelease"] for raw in page["releases"])):
            raise DiscoveryError("pagination_incomplete")
    raise DiscoveryError("pagination_incomplete")


def poll(manifest, state, source, now, backend_ids=None, include_prereleases=False):
    validate_state(state, manifest)
    _timestamp_value(now)
    selected = set(backend_ids or metadata.BACKENDS)
    metadata.require(selected <= set(metadata.BACKENDS), "Unknown discovery source")
    next_state = copy.deepcopy(state)
    next_state["generation"] += 1
    next_state["inventory_digest"] = digest(manifest)
    by_id = {backend["id"]: backend for backend in manifest["backends"]}
    for original in next_state["sources"]:
        if original["backend_id"] not in selected:
            continue
        for previous in (original["last_success"], original["last_error"]):
            metadata.require(previous is None or _timestamp_value(previous["at"]) <= _timestamp_value(now), "Poll clock moved backwards")
        backend = by_id[original["backend_id"]]
        working = copy.deepcopy(original)
        try:
            observed = _scan(source, backend, digest(manifest), include_prereleases)
            candidates = {candidate["release_id"]: candidate for candidate in working["candidates"]}
            for release_id, observation in observed:
                candidate = candidates.get(release_id)
                if candidate is None:
                    if len(candidates) >= MAX_CANDIDATES:
                        raise DiscoveryError("state_capacity")
                    candidate = {"release_id": release_id, "issue_key": issue_key(backend, release_id), "current_fingerprint": observation["fingerprint"], "first_seen": now, "last_seen": now, "observations": [], "reporting": {"issue_number": None, "reported_fingerprint": None}}
                    candidates[release_id] = candidate
                candidate["last_seen"] = now
                candidate["current_fingerprint"] = observation["fingerprint"]
                if observation["fingerprint"] not in {item["fingerprint"] for item in candidate["observations"]}:
                    if len(candidate["observations"]) >= MAX_OBSERVATIONS:
                        raise DiscoveryError("state_capacity")
                    candidate["observations"].append(observation)
            working["candidates"] = sorted(candidates.values(), key=lambda item: item["release_id"])
            working["last_success"] = {"at": now, "origin": source.origin}
            working["last_error"] = None
            original.update(working)
        except DiscoveryError as error:
            original["last_error"] = {"at": now, "code": error.code}
    validate_state(next_state, manifest)
    return next_state


# Fixed review set. Never infer a baseline from age, generation or the latest poll.
BASELINE_DIGEST = "sha256:bd41be31a20f10beadab3183a5ee1aedf7949a5389eb89b73b8eaaea7bcb12cc"


def reviewed_baseline():
    value = metadata.load_json(metadata.ROOT / "config/backend-discovery-baseline.json")
    metadata.require(digest(value) == BASELINE_DIGEST, "Discovery baseline differs from reviewed observations")
    return value


def report_status(candidate, baseline):
    """Classify a validated candidate without changing its delivery binding."""
    binding = candidate["reporting"]
    current = candidate["current_fingerprint"]
    if binding["reported_fingerprint"] == current:
        return "reported"
    # Distinct observations are retained even after a tag reverts. Never hide
    # such a transition or interfere with recovery of an existing issue.
    if (binding["issue_number"] is None
            and candidate["first_seen"] == baseline["first_seen"]
            and len(candidate["observations"]) == 1
            and candidate["observations"][0]["origin"] == "github"
            and baseline["observations"].get(candidate["issue_key"]) == current):
        return "historical"
    return "pending"


def proposals(state, manifest):
    validate_state(state, manifest)
    baseline = reviewed_baseline()
    by_id = {backend["id"]: backend for backend in manifest["backends"]}
    result = []
    for source in state["sources"]:
        backend = by_id[source["backend_id"]]
        for candidate in source["candidates"]:
            current = next(item for item in candidate["observations"] if item["fingerprint"] == candidate["current_fingerprint"])
            reporting = candidate["reporting"]
            if report_status(candidate, baseline) != "pending":
                continue
            result.append({"issue_key": candidate["issue_key"], "issue_number": reporting["issue_number"], "action": "create" if reporting["issue_number"] is None else "update", "title": f"Compatibility candidate: {backend['id']} {backend['edition']} release {candidate['release_id']}", "fingerprint": current["fingerprint"], "status": "untested", "origin": current["origin"]})
    return result


def encoded(value):
    raw = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
    metadata.require(len(raw) <= metadata.MAX_BYTES, "Discovery output byte limit exceeded")
    return raw


def _replace(path, raw):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".compatibility-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_state(path, expected_digest, state):
    """Cooperative writer lock plus compare-before-replace; never merge stale work."""
    path = Path(path)
    metadata.require(not path.is_symlink(), "State symlink is forbidden")
    raw = encoded(state)
    lock = path.with_name(path.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise metadata.ValidationError("Discovery state is locked") from None
    try:
        os.close(descriptor)
        metadata.require(digest(metadata.load_json(path)) == expected_digest, "Discovery state changed concurrently")
        _replace(path, raw)
    finally:
        lock.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--snapshot", type=Path, help="Injected release pages for an offline dry run")
    mode.add_argument("--github", action="store_true", help="Read allowlisted public GitHub release metadata")
    parser.add_argument("--manifest", type=Path, default=metadata.ROOT / "config/backend-compatibility.json")
    parser.add_argument("--state", type=Path, default=metadata.ROOT / "config/backend-discovery-state.json")
    parser.add_argument("--backend", action="append", choices=list(metadata.BACKENDS))
    parser.add_argument("--include-prereleases", action="store_true")
    parser.add_argument("--write-state", action="store_true", help="Persist local state only; never write to GitHub")
    parser.add_argument("--report", type=Path, help="Write bounded issue proposals to a local JSON file")
    args = parser.parse_args(argv)
    try:
        inputs = [args.state, args.manifest] + ([args.snapshot] if args.snapshot else [])
        metadata.require(args.report is None or args.report.resolve() not in {path.resolve() for path in inputs}, "Report must not replace an input document")
        manifest, state = metadata.load_json(args.manifest), metadata.load_json(args.state)
        source = FixtureSource(metadata.load_json(args.snapshot)) if args.snapshot else GitHubSource(os.environ.get("GITHUB_TOKEN"))
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        next_state = poll(manifest, state, source, now, args.backend, args.include_prereleases)
        report = {"schema_version": 1, "mode": "dry_run", "proposals": proposals(next_state, manifest), "sources": [{"backend_id": source["backend_id"], "last_success": source["last_success"], "last_error": source["last_error"], "candidate_count": len(source["candidates"])} for source in next_state["sources"]]}
        # Encode/validate outputs before either explicit local write.
        encoded(next_state)
        report_bytes = encoded(report)
        if args.write_state:
            write_state(args.state, digest(state), next_state)
        if args.report:
            _replace(args.report, report_bytes)
        selected = set(args.backend or metadata.BACKENDS)
        failed = sum(source["last_error"] is not None for source in next_state["sources"] if source["backend_id"] in selected)
        errors = [{"backend_id": source["backend_id"], "code": source["last_error"]["code"]} for source in next_state["sources"] if source["backend_id"] in selected and source["last_error"]]
        print(json.dumps({"mode": "dry_run", "sources_checked": len(selected), "sources_failed": failed, "errors": errors, "candidate_count": sum(len(source["candidates"]) for source in next_state["sources"]), "pending_proposals": len(report["proposals"]), "state_written": args.write_state}, sort_keys=True))
        return 1 if failed else 0
    except (DiscoveryError, metadata.ValidationError, OSError):
        print("Release discovery rejected; no remote changes were made.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
