"""Bounded public discovery state, isolated from application source and secrets."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import zlib

from . import discover, validate as metadata

REPOSITORY = "Kuncarlos91/MailBurrow"
REPOSITORY_ID = 1451770492
OWNER_ID = 42720570
BRANCH = "compatibility-state"
STATE_PATH = "backend-discovery-state.json"
MAX_STATE_BYTES = 512 * 1024
MAX_TRANSFER = 96 * 1024
MAX_PROPOSAL_AGE_SECONDS = 15 * 60
PREFIX = "/repos/" + REPOSITORY


class StateError(ValueError):
    """Fixed diagnostics only; never include response bodies or proposal data."""
    def __init__(self, code):
        metadata.require(code in {"state_conflict", "state_invalid", "state_read_only", "state_capacity", "state_proposal_invalid", "state_proposal_expired", "state_public_repository_required", "state_source_changed", "state_authentication_failed", "state_update_rejected"}, "Unknown state error")
        self.code = code
        super().__init__(code)


def require(condition, code="state_invalid"):
    if not condition:
        raise StateError(code)


def sha(value):
    require(isinstance(value, str) and re.fullmatch(discover.SHA_PATTERN, value) is not None)
    return value


def blob_sha(raw):
    # Git object identifier, not a security primitive or secret fingerprint.
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw, usedforsecurity=False).hexdigest()


def state_bytes(value, manifest):
    discover.validate_state(value, manifest)
    raw = discover.encoded(value)
    require(len(raw) <= MAX_STATE_BYTES, "state_capacity")
    return raw


class StateClient(discover.GitHubSource):
    branch = BRANCH
    state_path = STATE_PATH
    commit_message = "Update public backend discovery state"

    def __init__(self, token=None, *, writer=False):
        metadata.require(type(writer) is bool, "Invalid state writer role")
        super().__init__(token)
        self.writer = writer

    def call(self, method, suffix="", payload=None):
        read = method == "GET" and (suffix == "" or suffix in {"/git/ref/heads/main", "/git/ref/heads/" + self.branch} or re.fullmatch(r"/git/(?:commits|trees|blobs)/[0-9a-f]{40}", suffix))
        write = (method == "POST" and suffix in {"/git/blobs", "/git/trees", "/git/commits", "/git/refs"}) or (method == "PATCH" and suffix == "/git/refs/heads/" + self.branch)
        require(bool(read or write))
        if write:
            require(self.writer, "state_read_only")
            require(isinstance(payload, dict))
            if suffix == "/git/refs":
                require(set(payload) == {"ref", "sha"} and payload["ref"] == "refs/heads/" + self.branch)
                sha(payload["sha"])
            elif method == "PATCH":
                require(set(payload) == {"sha", "force"} and payload["force"] is False)
                sha(payload["sha"])
            elif suffix == "/git/trees":
                require(set(payload) == {"tree"} and isinstance(payload["tree"], list) and len(payload["tree"]) == 1)
                entry = payload["tree"][0]
                require(isinstance(entry, dict) and set(entry) == {"path", "mode", "type", "sha"} and entry["path"] == self.state_path and entry["mode"] == "100644" and entry["type"] == "blob")
                sha(entry["sha"])
            elif suffix == "/git/commits":
                require(set(payload) == {"message", "tree", "parents"} and payload["message"] == self.commit_message and isinstance(payload["parents"], list) and len(payload["parents"]) <= 1)
                sha(payload["tree"])
                for parent in payload["parents"]:
                    sha(parent)
            else:
                require(set(payload) == {"content", "encoding"} and payload["encoding"] == "base64")
        else:
            require(payload is None)
        try:
            return self._request(method, PREFIX + suffix, payload)
        except discover.DiscoveryError as error:
            if error.code == "authentication_failed" and error.http_status in {401, 403}:
                raise StateError("state_authentication_failed") from None
            raise


class StateStore:
    branch = BRANCH
    state_path = STATE_PATH
    commit_message = "Update public backend discovery state"

    def __init__(self, client, manifest):
        metadata.validate_manifest(manifest)
        require(all(getattr(client, key, getattr(self, key)) == getattr(self, key) for key in ("branch", "state_path", "commit_message")))
        self.client, self.manifest = client, manifest

    def initial(self):
        return discover.initial_state(self.manifest)

    def state_bytes(self, value):
        return state_bytes(value, self.manifest)

    def verify_repository(self):
        value = self.client.call("GET")
        require(isinstance(value, dict) and type(value.get("id")) is int and value["id"] == REPOSITORY_ID and value.get("full_name") == REPOSITORY and value.get("private") is False and isinstance(value.get("owner"), dict) and type(value["owner"].get("id")) is int and value["owner"]["id"] == OWNER_ID, "state_public_repository_required")

    def head(self, branch=None):
        branch = self.branch if branch is None else branch
        require(branch in {self.branch, "main"})
        try:
            value = self.client.call("GET", "/git/ref/heads/" + branch)
        except discover.DiscoveryError as error:
            if error.http_status == 404 and branch == self.branch:
                return None
            raise
        require(isinstance(value, dict) and value.get("ref") == "refs/heads/" + branch and isinstance(value.get("object"), dict) and value["object"].get("type") == "commit")
        return sha(value["object"].get("sha"))

    def read(self):
        self.verify_repository()
        head = self.head()
        if head is None:
            return {"head": None, "state": self.initial()}
        commit = self.client.call("GET", "/git/commits/" + head)
        require(isinstance(commit, dict) and commit.get("sha") == head and isinstance(commit.get("tree"), dict))
        tree_sha = sha(commit["tree"].get("sha"))
        tree = self.client.call("GET", "/git/trees/" + tree_sha)
        require(isinstance(tree, dict) and tree.get("sha") == tree_sha and tree.get("truncated") is False and isinstance(tree.get("tree"), list) and len(tree["tree"]) == 1)
        entry = tree["tree"][0]
        require(isinstance(entry, dict) and entry.get("path") == self.state_path and entry.get("mode") == "100644" and entry.get("type") == "blob")
        identity = sha(entry.get("sha"))
        blob = self.client.call("GET", "/git/blobs/" + identity)
        require(isinstance(blob, dict) and blob.get("sha") == identity and blob.get("encoding") == "base64" and type(blob.get("size")) is int and 0 <= blob["size"] <= MAX_STATE_BYTES and isinstance(blob.get("content"), str))
        require(len(blob["content"]) <= 2 * MAX_STATE_BYTES, "state_capacity")
        try:
            raw = base64.b64decode(blob["content"].replace("\n", "").replace("\r", ""), validate=True)
        except (ValueError, binascii.Error):
            raise StateError("state_invalid") from None
        require(len(raw) == blob["size"] and blob_sha(raw) == identity)
        state = metadata.decode_json(raw)
        self.state_bytes(state)
        return {"head": head, "state": state}

    def publish(self, proposal, environment, now):
        require(self.client.writer, "state_read_only")
        validate_proposal(proposal, self.manifest, environment, now)
        require(self.head("main") == proposal["source_sha"], "state_source_changed")
        before = self.read()
        require(before["head"] == proposal["expected_head"] and discover.digest(before["state"]) == proposal["expected_state_digest"], "state_conflict")
        validate_transition(before["state"], proposal["next_state"], self.manifest, proposal["backends"], proposal["created_at"])
        return self._commit(before, proposal["next_state"], proposal["source_sha"])

    def _commit(self, before, next_state, source_sha):
        """Shared data-only CAS after the caller validates its specific transition."""
        require(self.client.writer, "state_read_only")
        require(self.head("main") == sha(source_sha), "state_source_changed")
        current = self.read()
        require(current["head"] == before["head"] and discover.digest(current["state"]) == discover.digest(before["state"]), "state_conflict")
        raw = self.state_bytes(next_state)
        try:
            identity = blob_sha(raw)
            blob = self.client.call("POST", "/git/blobs", {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")})
            require(isinstance(blob, dict) and blob.get("sha") == identity)
            tree = self.client.call("POST", "/git/trees", {"tree": [{"path": self.state_path, "mode": "100644", "type": "blob", "sha": identity}]})
            tree_sha = sha(tree.get("sha") if isinstance(tree, dict) else None)
            commit = self.client.call("POST", "/git/commits", {"message": self.commit_message, "tree": tree_sha, "parents": [before["head"]] if before["head"] else []})
            commit_sha = sha(commit.get("sha") if isinstance(commit, dict) else None)
            require(self.head("main") == source_sha, "state_source_changed")
            require(self.head() == before["head"], "state_conflict")
            if before["head"] is None:
                self.client.call("POST", "/git/refs", {"ref": "refs/heads/" + self.branch, "sha": commit_sha})
            else:
                self.client.call("PATCH", "/git/refs/heads/" + self.branch, {"sha": commit_sha, "force": False})
            require(self.head() == commit_sha, "state_conflict")
            return commit_sha
        except discover.DiscoveryError as error:
            if error.http_status in {409, 422}:
                try:
                    changed = self.head() != before["head"]
                except (discover.DiscoveryError, StateError):
                    changed = False
                raise StateError("state_conflict" if changed else "state_update_rejected") from None
            raise


def make_proposal(snapshot, next_state, manifest, environment, backends, created_at):
    value = {"schema_version": 1, "repository": REPOSITORY, "source_sha": environment["GITHUB_SHA"], "run_id": environment["GITHUB_RUN_ID"], "run_attempt": "1", "backends": sorted(backends), "created_at": created_at, "expected_head": snapshot["head"], "expected_state_digest": discover.digest(snapshot["state"]), "manifest_digest": discover.digest(manifest), "next_state": next_state}
    validate_proposal(value, manifest, environment, created_at)
    validate_transition(snapshot["state"], next_state, manifest, backends, created_at)
    return value


def validate_proposal(value, manifest, environment, now):
    fields = {"schema_version", "repository", "source_sha", "run_id", "run_attempt", "backends", "created_at", "expected_head", "expected_state_digest", "manifest_digest", "next_state"}
    require(isinstance(value, dict) and set(value) == fields, "state_proposal_invalid")
    require(type(value["schema_version"]) is int and value["schema_version"] == 1 and value["repository"] == REPOSITORY, "state_proposal_invalid")
    sha(value["source_sha"])
    require(value["source_sha"] == environment["GITHUB_SHA"] and value["run_id"] == environment["GITHUB_RUN_ID"] and value["run_attempt"] == environment["GITHUB_RUN_ATTEMPT"] == "1", "state_proposal_invalid")
    require(isinstance(value["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", value["run_id"]), "state_proposal_invalid")
    require(isinstance(value["backends"], list) and bool(value["backends"]) and all(isinstance(item, str) and item in metadata.BACKENDS for item in value["backends"]) and value["backends"] == sorted(set(value["backends"])), "state_proposal_invalid")
    if value["expected_head"] is not None:
        sha(value["expected_head"])
    require(isinstance(value["expected_state_digest"], str) and re.fullmatch(discover.DIGEST_PATTERN, value["expected_state_digest"]), "state_proposal_invalid")
    require(value["manifest_digest"] == discover.digest(manifest), "state_proposal_invalid")
    age = (discover._timestamp_value(now) - discover._timestamp_value(value["created_at"])).total_seconds()
    require(0 <= age <= MAX_PROPOSAL_AGE_SECONDS, "state_proposal_expired")
    state_bytes(value["next_state"], manifest)


def validate_transition(before, after, manifest, selected, created_at):
    discover.validate_state(before, manifest)
    discover.validate_state(after, manifest)
    require(after["generation"] == before["generation"] + 1 and after["inventory_digest"] == discover.digest(manifest), "state_proposal_invalid")
    old = {source["backend_id"]: source for source in before["sources"]}
    deadline = discover._timestamp_value(created_at)
    for source in after["sources"]:
        previous = old[source["backend_id"]]
        if source["backend_id"] not in selected:
            require(source == previous, "state_proposal_invalid")
        elif source["last_error"] is not None:
            require(source["last_error"]["at"] == created_at and source["candidates"] == previous["candidates"] and source["last_success"] == previous["last_success"], "state_proposal_invalid")
        else:
            require(source["last_success"] == {"at": created_at, "origin": "github"}, "state_proposal_invalid")
        for poll in (source["last_success"], source["last_error"]):
            if poll:
                require(discover._timestamp_value(poll["at"]) <= deadline, "state_proposal_invalid")
        require(source["last_success"] is None or source["last_success"]["origin"] == "github", "state_proposal_invalid")
        candidates = {candidate["release_id"]: candidate for candidate in source["candidates"]}
        old_ids = {candidate["release_id"] for candidate in previous["candidates"]}
        for candidate in source["candidates"]:
            require(discover._timestamp_value(candidate["last_seen"]) <= deadline, "state_proposal_invalid")
            require(all(item["origin"] == "github" for item in candidate["observations"]), "state_proposal_invalid")
            if candidate["release_id"] not in old_ids:
                require(candidate["first_seen"] == candidate["last_seen"] == created_at and candidate["reporting"] == {"issue_number": None, "reported_fingerprint": None}, "state_proposal_invalid")
        for candidate in previous["candidates"]:
            current = candidates.get(candidate["release_id"])
            require(current is not None and current["first_seen"] == candidate["first_seen"] and current["reporting"] == candidate["reporting"] and current["observations"][:len(candidate["observations"])] == candidate["observations"] and current["last_seen"] >= candidate["last_seen"], "state_proposal_invalid")


def encode_proposal(value):
    payload = base64.b64encode(zlib.compress(discover.encoded(value), level=9)).decode("ascii")
    require(len(payload) <= MAX_TRANSFER, "state_capacity")
    return payload


def decode_proposal(payload):
    require(isinstance(payload, str) and 0 < len(payload) <= MAX_TRANSFER, "state_proposal_invalid")
    try:
        compressed = base64.b64decode(payload, validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(compressed, metadata.MAX_BYTES + 1)
        require(len(raw) <= metadata.MAX_BYTES and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail, "state_proposal_invalid")
        return metadata.decode_json(raw)
    except (ValueError, binascii.Error, zlib.error):
        raise StateError("state_proposal_invalid") from None
