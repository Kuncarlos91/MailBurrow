"""Bounded append-preserving public advisory history on one fixed data branch."""
from __future__ import annotations

import copy
import re

from . import advisories, discover, state as durable, validate as metadata

BRANCH = "compatibility-advisories"
STATE_PATH = "backend-advisory-state.json"
MESSAGE = "Update public backend advisory state"
MAX_TRACKED = 200
MAX_OBSERVATIONS = 16
MAX_PRESENCE = 16

_object, _text, _array, _nullable = discover._object, discover._text, discover._array, discover._nullable
_time = _text(discover.TIME_PATTERN)
_digest = _text(discover.DIGEST_PATTERN)
_origin = {"enum": ["github", "fixture"]}
_metadata = _object({"ghsa_id": _text(advisories.GHSA), "cve_id": _nullable(_text(r"CVE-[0-9]{4}-[0-9]{4,19}")), "severity": {"enum": sorted(advisories.SEVERITIES)}, "published_at": _time, "updated_at": _time, "withdrawn_at": _nullable(_time), "withdrawn": {"type": "boolean"}, "affected_count": {"type": "integer", "minimum": 0, "maximum": 64}, "metadata_complete": {"type": "boolean"}, "metadata_digest": _digest, "assessment": {"const": "review_required"}})
_observation = _object({"fingerprint": _digest, "at": _time, "origin": _origin, "inventory_digest": _digest, "metadata": _metadata})
_entry = _object({"ghsa_id": _text(advisories.GHSA), "first_seen": _time, "last_seen": _time, "current_fingerprint": _digest, "observations": _array(_observation, MAX_OBSERVATIONS, 1), "presence": _array(_object({"at": _time, "listed": {"type": "boolean"}}), MAX_PRESENCE, 1)})
_error_codes = sorted(set(discover.ERRORS) | advisories.ERRORS)
_source = _object({"backend_id": {"enum": list(metadata.BACKENDS)}, "last_success": _nullable(_object({"at": _time, "origin": _origin})), "last_error": _nullable(_object({"at": _time, "code": {"enum": _error_codes}})), "advisories": _array(_entry, MAX_TRACKED)})
SCHEMA = _object({"schema_version": {"const": 1}, "inventory_digest": _digest, "generation": {"type": "integer", "minimum": 0, "maximum": 2**53-1}, "sources": _array(_source, 3, 3)})
_poll = _object({"backend_id": {"enum": list(metadata.BACKENDS)}, "origin": _origin, "poll_complete": {"type": "boolean"}, "error_code": _nullable({"enum": _error_codes}), "advisories": _array(_metadata, advisories.MAX_ADVISORIES)})


def initial(manifest):
    metadata.validate_manifest(manifest)
    return {"schema_version": 1, "inventory_digest": discover.digest(manifest), "generation": 0, "sources": [{"backend_id": row["id"], "last_success": None, "last_error": None, "advisories": []} for row in manifest["backends"]]}


def normalized(value, now):
    metadata._validate(value, _metadata, _metadata)
    durable.require(value["withdrawn"] == (value["withdrawn_at"] is not None))
    durable.require(not value["metadata_complete"] or (value["affected_count"] > 0 and value["severity"] != "unknown"))
    for key in ("published_at", "updated_at", "withdrawn_at"):
        if value[key] is not None:
            durable.require(discover._timestamp_value(value[key]) <= discover._timestamp_value(now))


def fingerprint(backend, identifier, observation):
    return discover.digest({"backend": backend, "ghsa_id": identifier, **{key: observation[key] for key in ("origin", "inventory_digest", "metadata")}})


def validate(value, manifest):
    metadata.validate_manifest(manifest)
    metadata._bounded(value)
    metadata._validate(value, SCHEMA, SCHEMA)
    durable.require({row["backend_id"] for row in value["sources"]} == set(metadata.BACKENDS))
    for source in value["sources"]:
        for poll in (source["last_success"], source["last_error"]):
            if poll: discover._timestamp_value(poll["at"])
        if source["last_error"] and source["last_success"]:
            durable.require(source["last_error"]["at"] >= source["last_success"]["at"])
        identifiers = set()
        for row in source["advisories"]:
            durable.require(row["ghsa_id"] not in identifiers and source["last_success"] is not None)
            identifiers.add(row["ghsa_id"])
            durable.require(discover._timestamp_value(row["first_seen"]) <= discover._timestamp_value(row["last_seen"]) <= discover._timestamp_value(source["last_success"]["at"]))
            durable.require(row["presence"][0] == {"at": row["first_seen"], "listed": True})
            previous = None
            for presence in row["presence"]:
                durable.require(discover._timestamp_value(row["first_seen"]) <= discover._timestamp_value(presence["at"]) <= discover._timestamp_value(source["last_success"]["at"]))
                if previous:
                    durable.require(presence["at"] >= previous["at"] and presence["listed"] != previous["listed"])
                previous = presence
            durable.require(not previous["listed"] or row["last_seen"] == source["last_success"]["at"])
            durable.require(previous["listed"] or previous["at"] >= row["last_seen"])
            seen = set()
            for observation in row["observations"]:
                normalized(observation["metadata"], observation["at"])
                durable.require(row["first_seen"] <= observation["at"] <= row["last_seen"] and observation["metadata"]["ghsa_id"] == row["ghsa_id"])
                identity = observation["fingerprint"]
                durable.require(identity not in seen and identity == fingerprint(source["backend_id"], row["ghsa_id"], observation))
                seen.add(identity)
            durable.require(row["current_fingerprint"] in seen)


def encoded(value, manifest):
    validate(value, manifest)
    raw = discover.encoded(value)
    durable.require(len(raw) <= durable.MAX_STATE_BYTES, "state_capacity")
    return raw


def validate_polls(polls, selected, now):
    metadata._bounded(polls)
    metadata._validate(polls, _array(_poll, 3, 1), _array(_poll, 3, 1))
    durable.require(isinstance(selected, list) and bool(selected) and all(isinstance(item, str) and item in metadata.BACKENDS for item in selected) and len(set(selected)) == len(selected))
    durable.require(len(polls) == len(selected) and {row["backend_id"] for row in polls} == set(selected))
    for poll in polls:
        durable.require(poll["poll_complete"] == (poll["error_code"] is None))
        durable.require(poll["poll_complete"] or not poll["advisories"])
        seen = set()
        for value in poll["advisories"]:
            normalized(value, now)
            durable.require(value["ghsa_id"] not in seen)
            seen.add(value["ghsa_id"])


def advance(before, polls, manifest, selected, now):
    validate(before, manifest)
    discover._timestamp_value(now)
    validate_polls(polls, selected, now)
    after = copy.deepcopy(before)
    after["generation"] += 1
    after["inventory_digest"] = discover.digest(manifest)
    for poll in polls:
        source = next(row for row in after["sources"] if row["backend_id"] == poll["backend_id"])
        for clock in (source["last_success"], source["last_error"]):
            durable.require(clock is None or clock["at"] <= now)
        if not poll["poll_complete"]:
            source["last_error"] = {"at": now, "code": poll["error_code"]}
            continue
        entries = {row["ghsa_id"]: row for row in source["advisories"]}
        present = {row["ghsa_id"] for row in poll["advisories"]}
        for identifier, row in entries.items():
            if identifier not in present and row["presence"][-1]["listed"]:
                durable.require(len(row["presence"]) < MAX_PRESENCE, "state_capacity")
                row["presence"].append({"at": now, "listed": False})
        for value in poll["advisories"]:
            identifier = value["ghsa_id"]
            if identifier not in entries:
                durable.require(len(entries) < MAX_TRACKED, "state_capacity")
                entries[identifier] = {"ghsa_id": identifier, "first_seen": now, "last_seen": now, "current_fingerprint": None, "observations": [], "presence": [{"at": now, "listed": True}]}
            row = entries[identifier]
            if not row["presence"][-1]["listed"]:
                durable.require(len(row["presence"]) < MAX_PRESENCE, "state_capacity")
                row["presence"].append({"at": now, "listed": True})
            observation = {"at": now, "origin": poll["origin"], "inventory_digest": discover.digest(manifest), "metadata": copy.deepcopy(value)}
            identity = fingerprint(poll["backend_id"], identifier, observation)
            observation["fingerprint"] = identity
            if identity not in {item["fingerprint"] for item in row["observations"]}:
                durable.require(len(row["observations"]) < MAX_OBSERVATIONS, "state_capacity")
                row["observations"].append(observation)
            row["current_fingerprint"], row["last_seen"] = identity, now
        source["advisories"] = sorted(entries.values(), key=lambda row: row["ghsa_id"])
        source["last_success"], source["last_error"] = {"at": now, "origin": poll["origin"]}, None
    encoded(after, manifest)
    return after


def compare(before, after, selected):
    result = []
    for source in after["sources"]:
        if source["backend_id"] not in selected: continue
        old_source = next(row for row in before["sources"] if row["backend_id"] == source["backend_id"])
        old = {row["ghsa_id"]: row for row in old_source["advisories"]}
        counts = {key: 0 for key in ("new", "changed", "withdrawn", "reappeared", "no_longer_listed")}
        for row in source["advisories"]:
            previous = old.get(row["ghsa_id"])
            if previous is None: counts["new"] += 1
            else:
                changed = row["current_fingerprint"] != previous["current_fingerprint"]
                counts["changed"] += changed
                metadata_now = next(item["metadata"] for item in row["observations"] if item["fingerprint"] == row["current_fingerprint"])
                metadata_before = next(item["metadata"] for item in previous["observations"] if item["fingerprint"] == previous["current_fingerprint"])
                counts["withdrawn"] += changed and metadata_now["withdrawn"] and not metadata_before["withdrawn"]
                counts["reappeared"] += row["presence"][-1]["listed"] and not previous["presence"][-1]["listed"]
                counts["no_longer_listed"] += not row["presence"][-1]["listed"] and previous["presence"][-1]["listed"]
        result.append({"backend_id": source["backend_id"], **counts, "retained_review_required": len(source["advisories"])})
    return result


def signals(value, selected):
    return [{"backend_id": row["backend_id"], "success_origin": row["last_success"]["origin"] if row["last_success"] else None, "error_code": row["last_error"]["code"] if row["last_error"] else None,
        "advisories": [{"ghsa_id": entry["ghsa_id"], "fingerprint": entry["current_fingerprint"], "listed": entry["presence"][-1]["listed"]} for entry in row["advisories"]]} for row in value["sources"] if row["backend_id"] in selected]


class AdvisoryStateClient(durable.StateClient):
    branch, state_path, commit_message = BRANCH, STATE_PATH, MESSAGE


class AdvisoryStore(durable.StateStore):
    branch, state_path, commit_message = BRANCH, STATE_PATH, MESSAGE

    def initial(self): return initial(self.manifest)
    def state_bytes(self, value): return encoded(value, self.manifest)

    def publish(self, proposal, environment, now):
        durable.require(self.client.writer, "state_read_only")
        validate_proposal(proposal, self.manifest, environment, now)
        before = self.read()
        durable.require(before["head"] == proposal["expected_head"] and discover.digest(before["state"]) == proposal["expected_state_digest"], "state_conflict")
        after = advance(before["state"], proposal["polls"], self.manifest, proposal["backends"], proposal["created_at"])
        for source in after["sources"]:
            durable.require(source["last_success"] is None or source["last_success"]["origin"] == "github", "state_proposal_invalid")
            durable.require(all(item["origin"] == "github" for row in source["advisories"] for item in row["observations"]), "state_proposal_invalid")
        return self._commit(before, after, proposal["source_sha"])


def make_proposal(snapshot, polls, manifest, environment, selected, now):
    value = {"schema_version": 1, "kind": "public_advisory_history", "repository": durable.REPOSITORY, "source_sha": environment["GITHUB_SHA"], "run_id": environment["GITHUB_RUN_ID"], "run_attempt": "1", "created_at": now, "manifest_digest": discover.digest(manifest), "expected_head": snapshot["head"], "expected_state_digest": discover.digest(snapshot["state"]), "backends": sorted(selected), "polls": polls}
    validate_proposal(value, manifest, environment, now)
    advance(snapshot["state"], polls, manifest, selected, now)
    return value


def validate_proposal(value, manifest, environment, now):
    fields = {"schema_version", "kind", "repository", "source_sha", "run_id", "run_attempt", "created_at", "manifest_digest", "expected_head", "expected_state_digest", "backends", "polls"}
    durable.require(isinstance(value, dict) and set(value) == fields and type(value["schema_version"]) is int and value["schema_version"] == 1 and value["kind"] == "public_advisory_history" and value["repository"] == durable.REPOSITORY, "state_proposal_invalid")
    durable.sha(value["source_sha"])
    if value["expected_head"] is not None: durable.sha(value["expected_head"])
    durable.require(value["source_sha"] == environment["GITHUB_SHA"] and value["run_id"] == environment["GITHUB_RUN_ID"] and value["run_attempt"] == environment["GITHUB_RUN_ATTEMPT"] == "1", "state_proposal_invalid")
    durable.require(isinstance(value["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", value["run_id"]), "state_proposal_invalid")
    durable.require(isinstance(value["expected_state_digest"], str) and re.fullmatch(discover.DIGEST_PATTERN, value["expected_state_digest"]) and value["manifest_digest"] == discover.digest(manifest), "state_proposal_invalid")
    age = (discover._timestamp_value(now) - discover._timestamp_value(value["created_at"])).total_seconds()
    durable.require(0 <= age <= durable.MAX_PROPOSAL_AGE_SECONDS, "state_proposal_expired")
    validate_polls(value["polls"], value["backends"], value["created_at"])
    durable.require(value["backends"] == sorted(value["backends"]) and all(row["origin"] == "github" for row in value["polls"]), "state_proposal_invalid")
