"""Synthetic discovery, API failure and cooperative state-writer regressions."""
import contextlib
import copy
from email.message import Message
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from compatibility import discover
from compatibility import validate as metadata

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-11-30T15:00:00Z"
LATER = "2026-11-30T16:00:00Z"


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
        self.state = metadata.load_json(ROOT / "config/backend-discovery-state.json")
        self.snapshot = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")

    def poll(self, state=None, snapshot=None, now=NOW, **kwargs):
        return discover.poll(self.manifest, state or self.state, discover.FixtureSource(snapshot or self.snapshot), now, **kwargs)

    def candidate(self, state, source=0, candidate=0):
        return state["sources"][source]["candidates"][candidate]

    def test_seed_is_empty_valid_state(self):
        discover.validate_state(self.state, self.manifest)
        self.assertEqual(self.state, discover.initial_state(self.manifest))

    def test_pagination_finds_every_stable_release_not_only_latest(self):
        state = self.poll()
        self.assertEqual([len(item["candidates"]) for item in state["sources"]], [2, 2, 2])
        self.assertEqual([item["release_id"] for item in state["sources"][0]["candidates"]], [100, 102])
        self.assertEqual(len(discover.proposals(state, self.manifest)), 6)
        self.assertTrue(all(item["last_success"] == {"at": NOW, "origin": "fixture"} for item in state["sources"]))

    def test_prereleases_are_opt_in_drafts_never_queued(self):
        state = self.poll(include_prereleases=True)
        self.assertEqual([len(item["candidates"]) for item in state["sources"]], [3, 3, 3])
        self.assertNotIn(103, [item["release_id"] for item in state["sources"][0]["candidates"]])

    def test_no_lexical_version_filter_discards_an_older_or_newer_candidate(self):
        self.snapshot["sources"][0]["pages"][0]["releases"][0]["tag_name"] = "v2.10.0"
        self.snapshot["sources"][0]["pages"][1]["releases"][0]["tag_name"] = "v2.9.0"
        self.assertEqual(len(self.poll()["sources"][0]["candidates"]), 2)

    def test_retry_and_restart_preserve_candidates_without_duplicate_observations(self):
        first = self.poll()
        restarted = metadata.decode_json(discover.encoded(first))
        second = self.poll(restarted, now=LATER)
        self.assertEqual([candidate["observations"] for source in first["sources"] for candidate in source["candidates"]], [candidate["observations"] for source in second["sources"] for candidate in source["candidates"]])
        self.assertEqual(discover.proposals(first, self.manifest), discover.proposals(second, self.manifest))
        self.assertEqual(self.candidate(second)["last_seen"], LATER)

    def test_moved_tag_and_reversion_preserve_distinct_evidence_and_issue_identity(self):
        first = self.poll()
        original = copy.deepcopy(self.candidate(first)["observations"][0])
        self.snapshot["sources"][0]["identities"]["100"]["source_commit"] = "d" * 40
        moved = self.poll(first, now=LATER)
        candidate = self.candidate(moved)
        self.assertEqual(candidate["issue_key"], self.candidate(first)["issue_key"])
        self.assertEqual(len(candidate["observations"]), 2)
        self.assertEqual(candidate["observations"][0], original)
        self.snapshot["sources"][0]["identities"]["100"]["source_commit"] = "a" * 40
        reverted = self.poll(moved, now=LATER)
        self.assertEqual(self.candidate(reverted)["observations"], candidate["observations"])
        self.assertEqual(self.candidate(reverted)["current_fingerprint"], original["fingerprint"])

    def test_changed_observed_image_digest_is_a_distinct_revision(self):
        first = self.poll()
        self.snapshot["sources"][0]["identities"]["100"]["image_digest"] = "sha256:" + "a" * 64
        second = self.poll(first, now=LATER)
        self.assertEqual(len(self.candidate(second)["observations"]), 2)
        self.assertTrue(all(item["status"] == "untested" for item in discover.proposals(second, self.manifest)))

    def test_asset_download_counters_and_urls_do_not_create_spurious_changes(self):
        release = self.snapshot["sources"][0]["pages"][0]["releases"][0]
        release["assets"] = [{"id": 1, "name": "synthetic.zip", "size": 10, "digest": None, "download_count": 1, "url": "https://synthetic.example/old"}]
        first = self.poll()
        release["assets"][0].update(download_count=2, url="https://synthetic.example/new")
        second = self.poll(first, now=LATER)
        self.assertEqual(len(self.candidate(second)["observations"]), 1)
        release["assets"][0]["digest"] = "sha256:" + "d" * 64
        self.assertEqual(len(self.candidate(self.poll(second, now=LATER))["observations"]), 2)

    def test_release_prose_changes_are_hashed_without_becoming_issue_text(self):
        first = self.poll()
        sentinel = "synthetic-private-value `touch /synthetic` $(do-not-run)"
        self.snapshot["sources"][0]["pages"][0]["releases"][0]["body"] = sentinel
        second = self.poll(first, now=LATER)
        self.assertEqual(len(self.candidate(second)["observations"]), 2)
        self.assertNotIn(sentinel, discover.encoded(second).decode())
        self.assertNotIn(sentinel, json.dumps(discover.proposals(second, self.manifest)))

    def test_unsafe_tags_remain_unresolved_and_are_not_sent_to_identity_resolver(self):
        self.snapshot["sources"][0]["pages"][0]["releases"][0]["tag_name"] = "../../synthetic?token=value"
        source = discover.FixtureSource(self.snapshot)
        source.identity = Mock(wraps=source.identity)
        state = discover.poll(self.manifest, self.state, source, NOW, ["mail-archiver"])
        observation = self.candidate(state)["observations"][0]
        self.assertIsNone(observation["tag"])
        self.assertEqual(observation["source_commit"], discover.unresolved("unsafe_tag"))
        self.assertEqual(source.identity.call_count, 1)  # Only the second safe release.

    def test_pagination_failure_is_transactional_per_source_and_does_not_advance_heartbeat(self):
        first = self.poll()
        del self.snapshot["sources"][0]["pages"][1]
        second = self.poll(first, now=LATER)
        self.assertEqual(second["sources"][0]["candidates"], first["sources"][0]["candidates"])
        self.assertEqual(second["sources"][0]["last_success"], first["sources"][0]["last_success"])
        self.assertEqual(second["sources"][0]["last_error"]["code"], "pagination_incomplete")
        self.assertEqual(second["sources"][1]["last_success"]["at"], LATER)

    def test_duplicate_page_and_page_limit_are_visible_failures(self):
        self.snapshot["sources"][0]["pages"][1] = copy.deepcopy(self.snapshot["sources"][0]["pages"][0])
        state = self.poll()
        self.assertIsNone(state["sources"][0]["last_success"])
        with patch.object(discover, "MAX_PAGES", 1):
            state = self.poll()
        self.assertTrue(all(item["last_error"]["code"] == "pagination_incomplete" for item in state["sources"]))

    def test_duplicate_release_across_pages_is_deduplicated(self):
        self.snapshot["sources"][0]["pages"][1]["releases"].append(copy.deepcopy(self.snapshot["sources"][0]["pages"][0]["releases"][0]))
        self.assertEqual(len(self.poll()["sources"][0]["candidates"]), 2)

    def test_conflicting_duplicate_release_does_not_publish_partial_poll(self):
        duplicate = copy.deepcopy(self.snapshot["sources"][0]["pages"][0]["releases"][0])
        duplicate["body"] = "Changed during enumeration"
        self.snapshot["sources"][0]["pages"][1]["releases"].append(duplicate)
        state = self.poll()
        self.assertEqual(state["sources"][0]["candidates"], [])
        self.assertIsNotNone(state["sources"][0]["last_error"])

    def test_missing_or_malformed_metadata_is_failure_not_no_updates(self):
        for field, value in (("id", True), ("draft", "false"), ("updated_at", "2026-99-99T00:00:00Z"), ("assets", {})):
            snapshot = copy.deepcopy(self.snapshot)
            snapshot["sources"][0]["pages"][0]["releases"][0][field] = value
            state = self.poll(snapshot=snapshot)
            self.assertEqual(state["sources"][0]["last_error"]["code"], "malformed_response")
            self.assertIsNone(state["sources"][0]["last_success"])

    def test_successful_empty_poll_has_a_heartbeat_and_does_not_erase_queue(self):
        first = self.poll()
        for source in self.snapshot["sources"]:
            source["pages"] = [{"releases": [], "has_next": False}]
        empty = self.poll(first, now=LATER)
        self.assertEqual(self.candidate(empty), self.candidate(first))
        self.assertEqual(empty["sources"][0]["last_success"]["at"], LATER)

    def test_inventory_change_preserves_old_observations_and_queues_new_context(self):
        first = self.poll()
        self.manifest["backends"][0]["release_evidence"]["limitations"].append("quantitative_limits_unmeasured")
        second = self.poll(first, now=LATER)
        observations = self.candidate(second)["observations"]
        self.assertEqual(len(observations), 2)
        self.assertNotEqual(observations[0]["inventory_digest"], observations[1]["inventory_digest"])

    def test_issue_delivery_is_separate_from_discovery_and_update_is_idempotent(self):
        state = self.poll()
        candidate = self.candidate(state)
        candidate["reporting"] = {"issue_number": 77, "reported_fingerprint": candidate["current_fingerprint"]}
        self.assertEqual(len(discover.proposals(state, self.manifest)), 5)
        self.snapshot["sources"][0]["identities"]["100"]["source_commit"] = "d" * 40
        next_state = self.poll(state, now=LATER)
        proposal = discover.proposals(next_state, self.manifest)[0]
        self.assertEqual((proposal["action"], proposal["issue_number"]), ("update", 77))
        self.assertEqual(self.candidate(next_state)["reporting"], candidate["reporting"])

    def test_candidate_and_history_capacity_do_not_drop_earlier_evidence(self):
        with patch.object(discover, "MAX_CANDIDATES", 1):
            state = self.poll()
        self.assertTrue(all(item["last_error"]["code"] == "state_capacity" and not item["candidates"] for item in state["sources"]))
        first = self.poll()
        self.snapshot["sources"][0]["identities"]["100"]["source_commit"] = "d" * 40
        with patch.object(discover, "MAX_OBSERVATIONS", 1):
            second = self.poll(first, now=LATER)
        self.assertEqual(second["sources"][0]["candidates"], first["sources"][0]["candidates"])

    def test_state_rejects_unknown_fields_duplicate_sources_and_forged_fingerprints(self):
        for change in ("unknown", "duplicate", "fingerprint", "clock"):
            state = self.poll()
            if change == "unknown":
                state["synthetic-field"] = "synthetic-sensitive-value"
            elif change == "duplicate":
                state["sources"][1] = copy.deepcopy(state["sources"][0])
            elif change == "fingerprint":
                self.candidate(state)["observations"][0]["fingerprint"] = "sha256:" + "f" * 64
            else:
                self.candidate(state)["first_seen"] = LATER
            with self.assertRaises(metadata.ValidationError):
                discover.validate_state(state, self.manifest)

    def test_backwards_poll_clock_is_rejected(self):
        with self.assertRaises(metadata.ValidationError):
            self.poll(self.poll(now=LATER), now=NOW)

    def test_local_state_write_is_atomic_and_stale_writers_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_bytes(discover.encoded(self.state))
            expected = discover.digest(self.state)
            first = self.poll()
            discover.write_state(path, expected, first)
            self.assertEqual(metadata.load_json(path), first)
            with self.assertRaises(metadata.ValidationError):
                discover.write_state(path, expected, first)
            self.assertFalse(path.with_suffix(".json.lock").exists())
            before = path.read_bytes()
            with patch.object(discover.os, "replace", side_effect=OSError("synthetic failure")), self.assertRaises(OSError):
                discover.write_state(path, discover.digest(first), self.poll(first, now=LATER))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual([item.name for item in Path(directory).iterdir()], ["state.json"])

    def test_existing_writer_lock_is_never_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_bytes(discover.encoded(self.state))
            lock = path.with_name(path.name + ".lock")
            lock.write_text("another writer")
            with self.assertRaises(metadata.ValidationError):
                discover.write_state(path, discover.digest(self.state), self.poll())
            self.assertEqual(lock.read_text(), "another writer")

    def test_cli_is_read_only_by_default_and_only_explicitly_writes_local_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path, report = Path(directory) / "state.json", Path(directory) / "report.json"
            path.write_bytes(discover.encoded(self.state))
            before = path.read_bytes()
            args = ["--snapshot", str(ROOT / "test/fixtures/compatibility/releases.json"), "--state", str(path)]
            with patch.object(discover, "GitHubSource", side_effect=AssertionError("network used")), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(discover.main(args), 0)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(discover.main(args + ["--write-state", "--report", str(report)]), 0)
            self.assertEqual(len(metadata.load_json(report)["proposals"]), 6)
            self.assertTrue(all(item["origin"] == "fixture" for item in metadata.load_json(report)["proposals"]))
            self.assertTrue(all(candidate["reporting"]["issue_number"] is None for source in metadata.load_json(path)["sources"] for candidate in source["candidates"]))

    def test_cli_failure_never_echoes_input_secrets_or_uses_state_as_report(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-sensitive-path.json"
            state = copy.deepcopy(self.state)
            state["synthetic-sensitive-member"] = "synthetic-sensitive-value"
            path.write_text(json.dumps(state))
            args = ["--snapshot", str(ROOT / "test/fixtures/compatibility/releases.json"), "--state", str(path)]
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(discover.main(args), 1)
                self.assertEqual(discover.main(args + ["--report", str(path)]), 1)
            self.assertNotIn("synthetic-sensitive", out.getvalue() + err.getvalue())

    def test_report_destination_cannot_overwrite_any_input_document(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest, state, snapshot = [Path(directory) / name for name in ("manifest.json", "state.json", "snapshot.json")]
            for path, value in ((manifest, self.manifest), (state, self.state), (snapshot, self.snapshot)):
                path.write_text(json.dumps(value))
            before = {path: path.read_bytes() for path in (manifest, state, snapshot)}
            for destination in before:
                with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(discover.main(["--manifest", str(manifest), "--state", str(state), "--snapshot", str(snapshot), "--report", str(destination)]), 1)
            self.assertTrue(all(path.read_bytes() == raw for path, raw in before.items()))


class GitHubReaderTests(unittest.TestCase):
    def setUp(self):
        self.backend = metadata.load_json(ROOT / "config/backend-compatibility.json")["backends"][2]
        self.source = discover.GitHubSource("synthetic_token")
        self.source.opener = Mock()

    def response(self, value):
        return io.BytesIO(json.dumps(value).encode())

    def error(self, code, headers=None):
        message = Message()
        for key, value in (headers or {}).items():
            message[key] = value
        return HTTPError("https://api.github.com/synthetic", code, "synthetic-sensitive-message", message, io.BytesIO(b"synthetic-sensitive-body"))

    def test_only_allowlisted_get_urls_and_fixed_headers_are_used(self):
        self.source.opener.open.return_value = self.response([])
        self.assertFalse(self.source.page(self.backend, 2)["has_next"])
        request = self.source.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/rustmailer/bichon/releases?per_page=100&page=2")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic_token")
        self.assertIsNone(discover._NoRedirect().redirect_request(None, None, 302, "", {}, "https://synthetic.example"))

    def test_tag_resolution_uses_full_sha_not_target_commitish(self):
        self.source.opener.open.return_value = self.response({"ref": "refs/tags/v2.4.2", "object": {"type": "commit", "sha": "a" * 40}})
        commit, image = self.source.identity(self.backend, 123, "v2.4.2")
        self.assertEqual(commit, {"state": "recorded", "value": "a" * 40})
        self.assertEqual(image["state"], "unresolved")
        request = self.source.opener.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/git/ref/tags/v2.4.2"))
        self.source.opener.open.return_value = self.response({"sha": "main"})
        with self.assertRaises(discover.DiscoveryError):
            self.source.identity(self.backend, 123, "v2.4.2")

    def test_branch_or_prefix_match_is_not_accepted_as_the_named_tag(self):
        for name in ("refs/heads/v2.4.2", "refs/tags/v2.4.20"):
            self.source.opener.open.return_value = self.response({"ref": name, "object": {"type": "commit", "sha": "a" * 40}})
            with self.assertRaises(discover.DiscoveryError):
                self.source.identity(self.backend, 123, "v2.4.2")

    def test_annotated_tag_resolves_only_through_validated_tag_objects(self):
        self.source.opener.open.side_effect = [self.response({"ref": "refs/tags/v2.4.2", "object": {"type": "tag", "sha": "a" * 40}}), self.response({"sha": "a" * 40, "object": {"type": "commit", "sha": "b" * 40}})]
        self.assertEqual(self.source.identity(self.backend, 123, "v2.4.2")[0]["value"], "b" * 40)
        self.assertTrue(self.source.opener.open.call_args.args[0].full_url.endswith("/git/tags/" + "a" * 40))

    def test_tag_cycles_wrong_objects_and_identity_mismatch_are_refused(self):
        for target in ({"type": "tree", "sha": "a" * 40}, {"type": "commit", "sha": "main"}):
            self.source.opener.open.return_value = self.response({"ref": "refs/tags/v2.4.2", "object": target})
            with self.assertRaises(discover.DiscoveryError):
                self.source.identity(self.backend, 123, "v2.4.2")
        self.source.opener.open.side_effect = [self.response({"ref": "refs/tags/v2.4.2", "object": {"type": "tag", "sha": "a" * 40}}), self.response({"sha": "a" * 40, "object": {"type": "tag", "sha": "a" * 40}})]
        with self.assertRaises(discover.DiscoveryError):
            self.source.identity(self.backend, 123, "v2.4.2")

    def test_unsafe_direct_tag_lookup_does_not_make_a_request(self):
        self.assertEqual(self.source.identity(self.backend, 123, "../synthetic")[0]["reason"], "unsafe_tag")
        self.source.opener.open.assert_not_called()

    def test_missing_tag_is_unresolved_but_authentication_is_a_poll_failure(self):
        self.source.opener.open.side_effect = self.error(404)
        self.assertEqual(self.source.identity(self.backend, 123, "v2.4.2")[0]["state"], "unresolved")
        self.source.opener.open.side_effect = self.error(401)
        with self.assertRaisesRegex(discover.DiscoveryError, "^authentication_failed$"):
            self.source.page(self.backend, 1)

    def test_token_shape_accepts_hosted_formats_and_refuses_header_injection(self):
        for token in ("ghs_synthetic", "synthetic.header-part.sig_part~1", "a" * 8192):
            self.assertEqual(discover.GitHubSource(token).token, token)
        for token in ("", "a" * 8193, "synthetic token", "synthetic\r\nX-Injected: 1", "synthetic\ttoken", "synthétique", 123):
            with self.assertRaisesRegex(discover.DiscoveryError, "^authentication_failed$"):
                discover.GitHubSource(token)

    def test_short_retry_after_is_bounded_and_long_delay_defers(self):
        self.source.opener.open.side_effect = [self.error(429, {"Retry-After": "0"}), self.response([])]
        with patch.object(discover.time, "sleep") as sleep:
            self.source.page(self.backend, 1)
        sleep.assert_called_once_with(0)
        self.source.opener.open.reset_mock()
        self.source.opener.open.side_effect = self.error(429, {"Retry-After": "999"})
        with self.assertRaisesRegex(discover.DiscoveryError, "^rate_limited$"):
            self.source.page(self.backend, 1)
        self.assertEqual(self.source.opener.open.call_count, 1)

    def test_rate_limit_reset_is_visible_without_unbounded_retry(self):
        self.source.opener.open.side_effect = self.error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"})
        with self.assertRaisesRegex(discover.DiscoveryError, "^rate_limited$"):
            self.source.page(self.backend, 1)
        self.assertEqual(self.source.opener.open.call_count, 1)

    def test_bad_json_oversize_nonfinite_and_bad_shapes_are_rejected(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":1e999}', b'[' + b' ' * metadata.MAX_BYTES + b']', b'{}'):
            self.source.opener.open.return_value = io.BytesIO(raw)
            with self.assertRaisesRegex(discover.DiscoveryError, "^malformed_response$"):
                self.source.page(self.backend, 1)

    def test_request_and_deadline_budgets_fail_before_network_access(self):
        self.source.requests = discover.MAX_REQUESTS
        with self.assertRaisesRegex(discover.DiscoveryError, "^request_budget_exhausted$"):
            self.source.page(self.backend, 1)
        self.source.requests = 0
        self.source.deadline = 0
        with self.assertRaisesRegex(discover.DiscoveryError, "^request_budget_exhausted$"):
            self.source.page(self.backend, 1)
        self.source.opener.open.assert_not_called()

    def test_forged_repository_is_rejected_without_network_access(self):
        self.backend["repository"] = "synthetic/elsewhere"
        with self.assertRaises(discover.DiscoveryError):
            self.source.page(self.backend, 1)
        self.source.opener.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
