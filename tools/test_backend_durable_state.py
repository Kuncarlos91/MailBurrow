"""Fictional Git API/state transitions; these tests perform no remote writes."""
import base64
import copy
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import zlib

from compatibility import discover, state, validate as metadata, workflow

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-01T01:00:00Z"
LATER = "2026-12-01T01:01:00Z"
ENV = {**workflow.CONTEXT, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "123"}


class FakeGit:
    """A tiny non-network model with a server-side non-fast-forward check."""
    writer = True

    def __init__(self):
        self.main, self.head = "a" * 40, None
        self.repo = {"id": state.REPOSITORY_ID, "full_name": state.REPOSITORY, "private": False, "owner": {"id": state.OWNER_ID}}
        self.calls, self.blobs, self.trees, self.commits = [], {}, {}, {}
        self.before_ref_write = None

    def identity(self, value):
        # Fictional object IDs for trees/commits; production uses GitHub's IDs.
        return discover.digest(value).split(":")[1][:40]

    def call(self, method, suffix="", payload=None):
        self.calls.append((method, suffix, copy.deepcopy(payload)))
        if method == "GET":
            if not suffix:
                return copy.deepcopy(self.repo)
            if suffix.startswith("/git/ref/heads/"):
                branch = suffix.rsplit("/", 1)[1]
                head = self.main if branch == "main" else self.head
                if head is None:
                    raise discover.DiscoveryError("source_unavailable", 404)
                return {"ref": "refs/heads/" + branch, "object": {"type": "commit", "sha": head}}
            identity = suffix.rsplit("/", 1)[1]
            collection = self.commits if "/commits/" in suffix else self.trees if "/trees/" in suffix else self.blobs
            return copy.deepcopy(collection[identity])
        if suffix == "/git/blobs":
            raw = base64.b64decode(payload["content"], validate=True)
            identity = state.blob_sha(raw)
            self.blobs[identity] = {"sha": identity, "encoding": "base64", "size": len(raw), "content": base64.b64encode(raw).decode()}
            return {"sha": identity}
        if suffix == "/git/trees":
            identity = self.identity(payload)
            self.trees[identity] = {"sha": identity, "truncated": False, "tree": copy.deepcopy(payload["tree"])}
            return {"sha": identity}
        if suffix == "/git/commits":
            identity = self.identity(payload)
            self.commits[identity] = {"sha": identity, "tree": {"sha": payload["tree"]}, "parents": payload["parents"]}
            return {"sha": identity}
        if self.before_ref_write:
            self.before_ref_write(self)
        identity = payload["sha"]
        if method == "POST":
            if self.head is not None:
                raise discover.DiscoveryError("upstream_unavailable", 422)
        else:
            if payload["force"] is not False or self.commits[identity]["parents"] != [self.head]:
                raise discover.DiscoveryError("upstream_unavailable", 422)
        self.head = identity
        return {"object": {"sha": identity}}


class DurableStateTests(unittest.TestCase):
    def setUp(self):
        self.manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
        self.fixture = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")
        self.git = FakeGit()
        self.store = state.StateStore(self.git, self.manifest)

    def proposal(self, snapshot=None, backends=None, now=NOW, environment=None, source=None):
        snapshot = snapshot or {"head": None, "state": discover.initial_state(self.manifest)}
        if source is None:
            source = discover.FixtureSource(self.fixture)
            source.origin = "github"  # Simulated live origin solely for gate tests.
        selected = backends or list(metadata.BACKENDS)
        after = discover.poll(self.manifest, snapshot["state"], source, now, selected)
        return state.make_proposal(snapshot, after, self.manifest, environment or ENV, selected, now)

    def publish_first(self):
        proposal = self.proposal()
        self.store.publish(proposal, ENV, NOW)
        return proposal

    def test_missing_branch_starts_with_all_three_empty_sources_without_writes(self):
        snapshot = self.store.read()
        self.assertIsNone(snapshot["head"])
        self.assertEqual(snapshot["state"], discover.initial_state(self.manifest))
        self.assertTrue(all(method == "GET" for method, _, _ in self.git.calls))

    def test_all_three_sources_survive_publication_and_repeated_polls_without_duplicates(self):
        self.publish_first()
        snapshot = self.store.read()
        self.assertEqual([len(source["candidates"]) for source in snapshot["state"]["sources"]], [2, 2, 2])
        old_head = snapshot["head"]
        next_environment = {**ENV, "GITHUB_RUN_ID": "124"}
        self.store.publish(self.proposal(snapshot, now=LATER, environment=next_environment), next_environment, LATER)
        current = self.store.read()
        self.assertEqual(current["state"]["generation"], 2)
        self.assertEqual(self.git.commits[current["head"]]["parents"], [old_head])
        self.assertTrue(all(len(candidate["observations"]) == 1 for source in current["state"]["sources"] for candidate in source["candidates"]))

    def test_state_branch_has_only_the_fixed_non_executable_data_file(self):
        self.publish_first()
        commit = self.git.commits[self.git.head]
        self.assertEqual(commit["parents"], [])
        tree = self.git.trees[commit["tree"]["sha"]]["tree"]
        self.assertEqual([(entry["path"], entry["mode"], entry["type"]) for entry in tree], [(state.STATE_PATH, "100644", "blob")])
        self.assertTrue(all("main" not in suffix for method, suffix, _ in self.git.calls if method != "GET"))

    def test_nonpublic_or_wrong_repository_is_rejected_before_reading_state(self):
        for field, value in (("private", True), ("id", 1), ("full_name", "example/synthetic")):
            git = FakeGit()
            git.repo[field] = value
            with self.assertRaisesRegex(state.StateError, "^state_public_repository_required$"):
                state.StateStore(git, self.manifest).read()
            self.assertEqual(len(git.calls), 1)

    def test_unexpected_tree_paths_modes_and_truncation_are_rejected(self):
        self.publish_first()
        tree_sha = self.git.commits[self.git.head]["tree"]["sha"]
        original = copy.deepcopy(self.git.trees[tree_sha])
        for change in ("path", "mode", "extra", "truncated"):
            tree = copy.deepcopy(original)
            if change == "path":
                tree["tree"][0]["path"] = ".github/workflows/synthetic.yml"
            elif change == "mode":
                tree["tree"][0]["mode"] = "120000"
            elif change == "extra":
                tree["tree"].append(copy.deepcopy(tree["tree"][0]))
            else:
                tree["truncated"] = True
            self.git.trees[tree_sha] = tree
            with self.assertRaises(state.StateError):
                self.store.read()

    def test_blob_size_identity_and_encoding_must_match(self):
        self.publish_first()
        identity = next(iter(self.git.blobs))
        original = copy.deepcopy(self.git.blobs[identity])
        for key, value in (("size", state.MAX_STATE_BYTES + 1), ("content", "invalid%%%"), ("content", base64.b64encode(b"{}").decode()), ("encoding", "utf-8")):
            self.git.blobs[identity] = {**original, key: value}
            with self.assertRaises(state.StateError):
                self.store.read()

    def test_stale_proposal_never_overwrites_an_existing_update(self):
        proposal = self.proposal()
        self.publish_first()
        head = self.git.head
        writes_before = len([call for call in self.git.calls if call[0] != "GET"])
        with self.assertRaisesRegex(state.StateError, "^state_conflict$"):
            self.store.publish(proposal, ENV, NOW)
        self.assertEqual(self.git.head, head)
        self.assertEqual(len([call for call in self.git.calls if call[0] != "GET"]), writes_before)

    def test_server_side_non_fast_forward_check_closes_race_after_final_read(self):
        self.publish_first()
        snapshot = self.store.read()
        proposal = self.proposal(snapshot, now=LATER)
        self.git.before_ref_write = lambda git: setattr(git, "head", "d" * 40)
        with self.assertRaisesRegex(state.StateError, "^state_conflict$"):
            self.store.publish(proposal, ENV, LATER)
        self.assertEqual(self.git.head, "d" * 40)
        patches = [payload for method, _, payload in self.git.calls if method == "PATCH"]
        self.assertTrue(all(payload["force"] is False for payload in patches))

    def test_branch_creation_race_is_not_retried_or_forced(self):
        self.git.before_ref_write = lambda git: setattr(git, "head", "d" * 40)
        with self.assertRaisesRegex(state.StateError, "^state_conflict$"):
            self.store.publish(self.proposal(), ENV, NOW)
        self.assertEqual(len([call for call in self.git.calls if call[1] == "/git/refs"]), 1)

    def test_unchanged_ref_rejection_is_not_falsely_labelled_a_concurrent_update(self):
        def reject(_git):
            raise discover.DiscoveryError("upstream_unavailable", 422)
        self.git.before_ref_write = reject
        with self.assertRaisesRegex(state.StateError, "^state_update_rejected$"):
            self.store.publish(self.proposal(), ENV, NOW)
        self.assertIsNone(self.git.head)

    def test_stale_source_and_wrong_expected_state_stop_before_mutation(self):
        for change in ("main", "digest"):
            git = FakeGit()
            proposal = self.proposal()
            if change == "main":
                git.main = "b" * 40
            else:
                proposal["expected_state_digest"] = "sha256:" + "b" * 64
            with self.assertRaises(state.StateError):
                state.StateStore(git, self.manifest).publish(proposal, ENV, NOW)
            self.assertFalse(any(method != "GET" for method, _, _ in git.calls))

    def test_same_run_source_inventory_and_selection_are_required(self):
        for field, value in (("repository", "example/synthetic"), ("run_id", "999"), ("source_sha", "b" * 40), ("run_attempt", "2"), ("manifest_digest", "sha256:" + "b" * 64), ("backends", []), ("backends", ["all"])):
            proposal = self.proposal()
            proposal[field] = value
            with self.assertRaises(state.StateError):
                state.validate_proposal(proposal, self.manifest, ENV, NOW)

    def test_expired_future_unknown_and_oversized_proposals_are_rejected(self):
        proposal = self.proposal()
        for now in ("2026-12-01T01:15:01Z", "2026-12-01T00:59:59Z"):
            with self.assertRaisesRegex(state.StateError, "^state_proposal_expired$"):
                state.validate_proposal(proposal, self.manifest, ENV, now)
        proposal["synthetic_secret"] = "do not render"
        with self.assertRaises(state.StateError):
            state.validate_proposal(proposal, self.manifest, ENV, NOW)
        with patch.object(state, "MAX_STATE_BYTES", 1), self.assertRaises(state.StateError):
            state.state_bytes(self.proposal()["next_state"], self.manifest)

    def test_bounded_transfer_refuses_zip_bombs_trailing_content_and_bad_base64(self):
        proposal = self.proposal()
        self.assertEqual(state.decode_proposal(state.encode_proposal(proposal)), proposal)
        bomb = base64.b64encode(zlib.compress(b"x" * (metadata.MAX_BYTES + 1))).decode()
        trailing = base64.b64encode(zlib.compress(b"{}") + b"junk").decode()
        for payload in ("", "%%%", "a" * (state.MAX_TRANSFER + 1), bomb, trailing):
            with self.assertRaises(state.StateError):
                state.decode_proposal(payload)

    def test_fixture_data_cannot_be_committed_as_live_state(self):
        with self.assertRaises(state.StateError):
            self.proposal(source=discover.FixtureSource(self.fixture))

    def test_unselected_sources_prior_observations_and_pending_reports_are_preserved(self):
        self.publish_first()
        snapshot = self.store.read()
        proposal = self.proposal(snapshot, ["bichon"], LATER)
        for change in ("unselected", "delete", "history", "ack"):
            after = copy.deepcopy(proposal["next_state"])
            if change == "unselected":
                after["sources"][0]["last_success"]["at"] = LATER
            elif change == "delete":
                after["sources"][2]["candidates"].pop()
            elif change == "history":
                after["sources"][2]["candidates"][0]["first_seen"] = LATER
            else:
                candidate = after["sources"][2]["candidates"][0]
                candidate["reporting"] = {"issue_number": 1, "reported_fingerprint": candidate["current_fingerprint"]}
            with self.assertRaises(state.StateError):
                state.validate_transition(snapshot["state"], after, self.manifest, ["bichon"], LATER)

    def test_source_failures_are_saved_without_erasing_prior_queues_or_heartbeats(self):
        self.publish_first()
        snapshot = self.store.read()
        source = discover.FixtureSource({"schema_version": 1, "sources": []})
        source.origin = "github"
        self.store.publish(self.proposal(snapshot, now=LATER, source=source), ENV, LATER)
        current = self.store.read()["state"]
        for old, new in zip(snapshot["state"]["sources"], current["sources"]):
            self.assertEqual(new["candidates"], old["candidates"])
            self.assertEqual(new["last_success"], old["last_success"])
            self.assertEqual(new["last_error"]["code"], "pagination_incomplete")


class StateRouteTests(unittest.TestCase):
    def test_reader_cannot_mutate_and_writer_cannot_target_main_or_other_files(self):
        reader = state.StateClient("synthetic")
        writer = state.StateClient("synthetic", writer=True)
        for client in (reader, writer):
            client._request = Mock()
        with self.assertRaisesRegex(state.StateError, "^state_read_only$"):
            reader.call("POST", "/git/blobs", {})
        for method, path, payload in (("PATCH", "/git/refs/heads/main", {"sha": "a" * 40, "force": False}), ("POST", "/git/refs", {"ref": "refs/heads/main", "sha": "a" * 40}), ("POST", "/git/trees", {"tree": [{"path": "app.dart", "mode": "100644", "type": "blob", "sha": "a" * 40}]}), ("PATCH", "/git/refs/heads/" + state.BRANCH, {"sha": "a" * 40, "force": True})):
            with self.assertRaises(state.StateError):
                writer.call(method, path, payload)
        reader._request.assert_not_called()
        writer._request.assert_not_called()

    def test_writer_does_not_retry_rate_limited_mutations(self):
        client = state.StateClient("synthetic", writer=True)
        client.opener = Mock()
        client.opener.open.side_effect = HTTPError("https://api.github.com/synthetic", 429, "sensitive", {"Retry-After": "0"}, io.BytesIO(b"sensitive"))
        with self.assertRaises(discover.DiscoveryError):
            client.call("POST", "/git/blobs", {"encoding": "base64", "content": "e30="})
        self.assertEqual(client.opener.open.call_count, 1)


class DurableWorkflowTests(unittest.TestCase):
    def test_all_three_is_default_and_only_opted_in_writer_has_contents_write(self):
        policy = workflow.expected_workflow()
        inputs = policy["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["backend"]["default"], "all")
        self.assertFalse(inputs["persist_state"]["default"])
        self.assertEqual(policy["jobs"]["discovery"]["permissions"], {"contents": "read"})
        writer = policy["jobs"]["persist"]
        self.assertEqual(writer["permissions"], {"contents": "write"})
        self.assertIn("inputs.persist_state == true", writer["if"])
        self.assertIn(workflow.GUARD, writer["if"])
        self.assertEqual(writer["needs"], "discovery")
        self.assertEqual(writer["runs-on"], "ubuntu-24.04")
        self.assertEqual(writer["timeout-minutes"], 2)

    def test_persistence_flag_is_strict_and_defaults_to_off_for_legacy_events(self):
        for value, expected in ((True, True), (False, False), ("true", True), ("false", False)):
            self.assertEqual(workflow.persistence_requested({"inputs": {"persist_state": value}}), expected)
        self.assertFalse(workflow.persistence_requested({"inputs": {}}))
        for value in ("yes", 1, None):
            with self.assertRaises(metadata.ValidationError):
                workflow.persistence_requested({"inputs": {"persist_state": value}})

    def test_all_source_read_outputs_transfer_then_only_explicit_writer_persists(self):
        fixture = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")
        source = discover.FixtureSource(fixture)
        source.origin = "github"
        git = FakeGit()
        event = {"repository": {"id": state.REPOSITORY_ID, "full_name": state.REPOSITORY, "private": False, "owner": {"id": state.OWNER_ID}}, "sender": {"id": state.OWNER_ID}, "inputs": {"backend": "all", "persist_state": "true"}}
        with tempfile.TemporaryDirectory() as directory:
            event_path, output, summary = [Path(directory) / name for name in ("event.json", "output.txt", "summary.md")]
            event_path.write_text(json.dumps(event))
            env = {**ENV, "GITHUB_EVENT_PATH": str(event_path), "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_TOKEN": "synthetic-sensitive-token"}
            with patch.object(workflow.durable, "StateClient", return_value=git), patch.object(discover, "GitHubSource", return_value=source), patch.object(workflow.subprocess, "run", return_value=SimpleNamespace(stdout="a" * 40)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(workflow.run(env), 0)
                self.assertTrue(all(method == "GET" for method, _, _ in git.calls))
                payload = output.read_text().strip().split("=", 1)[1]
                self.assertNotIn("synthetic-sensitive-token", payload + summary.read_text())
                env["STATE_PROPOSAL"] = payload
                self.assertEqual(workflow.publish(env), 0)
            self.assertIsNotNone(git.head)
            manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
            saved = state.StateStore(git, manifest).read()["state"]
            self.assertEqual([len(item["candidates"]) for item in saved["sources"]], [2, 2, 2])

    def test_writer_requires_explicit_choice_and_matching_backend_selection(self):
        event = {"repository": {"id": state.REPOSITORY_ID, "full_name": state.REPOSITORY, "private": False, "owner": {"id": state.OWNER_ID}}, "sender": {"id": state.OWNER_ID}, "inputs": {"backend": "all"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event.json"
            path.write_text(json.dumps(event))
            env = {**ENV, "GITHUB_EVENT_PATH": str(path)}
            with patch.object(workflow.subprocess, "run", return_value=SimpleNamespace(stdout="a" * 40)), patch.object(workflow.durable, "StateClient") as client, self.assertRaises(metadata.ValidationError):
                workflow.publish(env)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
