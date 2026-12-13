"""State-health signals and public manual workflow boundary regressions."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compatibility import discover, health, validate as metadata, workflow

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-11-30T18:00:00Z"


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
        self.seed = metadata.load_json(ROOT / "config/backend-discovery-state.json")
        self.snapshot = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")

    def state(self, live=True, when=NOW):
        source = discover.FixtureSource(self.snapshot)
        # Fictional input with a controlled origin solely to test health logic.
        if live:
            source.origin = "github"
        return discover.poll(self.manifest, self.seed, source, when)

    def assess(self, state, now=NOW, **kwargs):
        return health.assess(state, self.manifest, now, **kwargs)

    def test_empty_seed_and_recent_fixtures_cannot_look_healthy(self):
        for state, reason in ((self.seed, "never_polled"), (self.state(live=False), "fixture_only")):
            result = self.assess(state)
            self.assertEqual(result["status"], "attention_needed")
            self.assertTrue(all(reason in row["reasons"] for row in result["sources"]))

    def test_recent_live_observations_are_only_discovery_state_evidence(self):
        result = self.assess(self.state())
        self.assertEqual(result["status"], "observed_sources_ok")
        self.assertEqual(result["scope"], "discovery_state_only")
        self.assertTrue(all(row["pending_reports"] == 2 for row in result["sources"]))

    def test_stale_and_future_heartbeats_are_not_healthy(self):
        for when, reason in (("2026-11-28T18:00:00Z", "stale_heartbeat"), ("2026-11-30T18:00:01Z", "future_heartbeat")):
            result = self.assess(self.state(when=when))
            self.assertTrue(all(reason in row["reasons"] for row in result["sources"]))
        self.assertEqual(self.assess(self.state(when="2026-11-28T18:00:01Z"))["status"], "observed_sources_ok")

    def test_queue_age_is_not_reset_by_a_fresh_poll(self):
        state = self.state(when="2026-11-23T18:00:00Z")
        for source in state["sources"]:
            source["last_success"]["at"] = NOW
        result = self.assess(state)
        self.assertTrue(all(row["overdue_reports"] == 2 and "queue_overdue" in row["reasons"] for row in result["sources"]))
        for source in state["sources"]:
            for candidate in source["candidates"]:
                candidate["reporting"] = {"issue_number": 1, "reported_fingerprint": candidate["current_fingerprint"]}
        self.assertEqual(self.assess(state)["status"], "observed_sources_ok")

    def test_source_errors_future_state_and_deduplicated_health_key(self):
        state = self.state()
        for source in state["sources"]:
            source["last_error"] = {"at": "2026-11-30T18:00:01Z", "code": "rate_limited"}
        result = self.assess(state)
        self.assertTrue(all({"source_error", "future_error"} <= set(row["reasons"]) for row in result["sources"]))
        self.assertEqual(result["health_issue_key"], self.assess(self.seed)["health_issue_key"])

    def test_mixed_fixture_queue_and_old_inventory_are_visible(self):
        state = self.state(live=False)
        for source in state["sources"]:
            source["last_success"]["origin"] = "github"
        self.assertTrue(all("fixture_only" in row["reasons"] for row in self.assess(state)["sources"]))
        self.manifest["backends"][0]["release_evidence"]["limitations"].append("quantitative_limits_unmeasured")
        self.assertTrue(all("inventory_changed" in row["reasons"] for row in self.assess(state)["sources"]))

    def test_selected_source_health_does_not_claim_the_other_sources_were_polled(self):
        result = self.assess(self.state(), backend_ids=["bichon"])
        self.assertEqual([row["backend_id"] for row in result["sources"]], ["bichon"])

    def test_health_cli_has_no_network_or_state_writes(self):
        state_path = ROOT / "config/backend-discovery-state.json"
        before = state_path.read_bytes()
        with patch.object(discover, "GitHubSource", side_effect=AssertionError("network used")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(health.main(["--now", NOW]), 1)
        self.assertEqual(state_path.read_bytes(), before)

    def test_invalid_health_input_is_rejected_without_echoing_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-sensitive.json"
            state = copy.deepcopy(self.seed)
            state["synthetic-sensitive-member"] = "synthetic-sensitive-value"
            path.write_text(json.dumps(state))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(health.main(["--state", str(path), "--now", NOW]), 2)
            self.assertNotIn("synthetic-sensitive", out.getvalue() + err.getvalue())


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.env = {**workflow.CONTEXT, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "123", "GITHUB_TOKEN": "synthetic-sensitive-token"}
        self.event = {"repository": {"id": 1451770492, "private": False, "full_name": "Kuncarlos91/MailBurrow", "owner": {"id": 42720570}}, "sender": {"id": 42720570}, "inputs": {"backend": "bichon"}}

    def test_committed_policy_has_only_the_reviewed_public_read_only_job(self):
        workflow.check_policy()
        policy = workflow.expected_workflow()
        self.assertEqual(set(policy["on"]), {"workflow_dispatch"})
        self.assertEqual(policy["permissions"], {"contents": "read"})
        job = policy["jobs"]["discovery"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["timeout-minutes"], 5)
        self.assertFalse(job["steps"][0]["with"]["persist-credentials"])
        self.assertEqual(job["steps"][0]["with"]["ref"], "${{ github.sha }}")
        self.assertNotIn("secrets.", json.dumps(policy))
        self.assertIn("github.event.repository.private == false", job["if"])

    def test_policy_rejects_paid_runners_write_tokens_caches_uploads_and_schedules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / ".github/workflows" / workflow.WORKFLOW_NAME
            target.parent.mkdir(parents=True)
            from compatibility import incident_workflow, monitor, report_workflow
            (target.parent / incident_workflow.WORKFLOW_NAME).write_text(json.dumps(incident_workflow.expected_workflow()))
            (target.parent / report_workflow.WORKFLOW_NAME).write_text(json.dumps(report_workflow.expected_workflow()))
            (target.parent / monitor.WORKFLOW_NAME).write_text(json.dumps(monitor.expected_workflow()))
            target.write_text(json.dumps(workflow.expected_workflow()))
            from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
            (target.parent / bichon_workflow.WORKFLOW_NAME).write_text(json.dumps(bichon_workflow.expected_workflow()))
            (target.parent / mail_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(mail_archiver_workflow.expected_workflow()))
            (target.parent / open_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(open_archiver_workflow.expected_workflow()))
            from compatibility import cycle
            (target.parent / cycle.NAME).write_text(json.dumps(cycle.expected_workflow()))
            workflow.check_policy(root)
            for change in ("runner", "permission", "schedule", "cache", "artifact", "command", "checkout", "input", "alias"):
                policy = workflow.expected_workflow()
                job = policy["jobs"]["discovery"]
                if change == "runner":
                    job["runs-on"] = ["self-hosted", "large"]
                elif change == "permission":
                    policy["permissions"]["contents"] = "write"
                elif change == "schedule":
                    policy["on"]["schedule"] = [{"cron": "0 * * * *"}]
                elif change in {"cache", "artifact"}:
                    job["steps"].append({"uses": "actions/cache@synthetic" if change == "cache" else "actions/upload-artifact@synthetic"})
                elif change == "command":
                    job["steps"][-1]["run"] += " ${{ inputs.backend }}"
                elif change == "checkout":
                    job["steps"][0]["with"]["persist-credentials"] = True
                elif change == "input":
                    policy["on"]["workflow_dispatch"]["inputs"]["url"] = {"type": "string"}
                else:
                    job["steps"][0]["uses"] = "actions/checkout@main"
                target.write_text(json.dumps(policy))
                with self.assertRaises(metadata.ValidationError):
                    workflow.check_policy(root)
            target.write_text(json.dumps(workflow.expected_workflow()))
            (target.parent / "backend-compatibility-extra.yml").write_text("{}")
            with self.assertRaises(metadata.ValidationError):
                workflow.check_policy(root)

    def test_context_gate_refuses_non_owner_other_branch_reruns_and_other_repositories(self):
        self.assertEqual(workflow.authorize(self.env, self.event), "bichon")
        for key in workflow.CONTEXT:
            env = {**self.env, key: "synthetic-other"}
            with self.assertRaises(metadata.ValidationError):
                workflow.authorize(env, self.event)

    def test_event_gate_refuses_private_forks_wrong_senders_and_shell_inputs(self):
        for change in ("private", "repository", "owner", "sender", "input", "extra"):
            event = copy.deepcopy(self.event)
            if change == "private":
                event["repository"]["private"] = True
            elif change == "repository":
                event["repository"]["id"] = 1
            elif change == "owner":
                event["repository"]["owner"]["id"] = 1
            elif change == "sender":
                event["sender"]["id"] = 1
            elif change == "input":
                event["inputs"]["backend"] = "bichon; synthetic"
            else:
                event["inputs"]["url"] = "https://synthetic.example"
            with self.assertRaises(metadata.ValidationError):
                workflow.authorize(self.env, event)

    def test_guarded_run_uses_sanitized_summary_without_persisting_state(self):
        snapshot = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")
        source = discover.FixtureSource(snapshot)
        source.origin = "github"  # Controlled simulated source, never live proof.
        seed = ROOT / "config/backend-discovery-state.json"
        before = seed.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            event_path, summary = Path(directory) / "event.json", Path(directory) / "summary.md"
            event_path.write_text(json.dumps(self.event))
            env = {**self.env, "GITHUB_EVENT_PATH": str(event_path), "GITHUB_STEP_SUMMARY": str(summary)}
            snapshot = {"head": None, "state": metadata.load_json(seed)}
            with patch.object(workflow.durable.StateStore, "read", return_value=snapshot), patch.object(discover, "GitHubSource", return_value=source), patch.object(discover, "write_state", side_effect=AssertionError("state written")), patch.object(workflow.subprocess, "run", return_value=SimpleNamespace(stdout="a" * 40)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(workflow.run(env), 0)
            output = summary.read_text()
            self.assertIn("Candidates: 2", output)
            self.assertNotIn("synthetic-sensitive", output)
            self.assertNotIn("Fictional release", output)
        self.assertEqual(seed.read_bytes(), before)

    def test_bad_context_and_stale_checkout_stop_before_any_api_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event.json"
            path.write_text(json.dumps(self.event))
            for actor, sha in (("other", "a" * 40), (workflow.OWNER_ID, "b" * 40)):
                env = {**self.env, "GITHUB_ACTOR_ID": actor, "GITHUB_EVENT_PATH": str(path)}
                with patch.object(discover, "GitHubSource") as source, patch.object(workflow.subprocess, "run", return_value=SimpleNamespace(stdout=sha)), self.assertRaises(metadata.ValidationError):
                    workflow.run(env)
                source.assert_not_called()

    def test_failed_poll_requires_attention_in_the_summary(self):
        snapshot = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")
        snapshot["sources"] = []
        source = discover.FixtureSource(snapshot)
        source.origin = "github"
        with tempfile.TemporaryDirectory() as directory:
            event_path, summary = Path(directory) / "event.json", Path(directory) / "summary.md"
            event_path.write_text(json.dumps(self.event))
            env = {**self.env, "GITHUB_EVENT_PATH": str(event_path), "GITHUB_STEP_SUMMARY": str(summary)}
            snapshot = {"head": None, "state": metadata.load_json(ROOT / "config/backend-discovery-state.json")}
            with patch.object(workflow.durable.StateStore, "read", return_value=snapshot), patch.object(discover, "GitHubSource", return_value=source), patch.object(workflow.subprocess, "run", return_value=SimpleNamespace(stdout="a" * 40)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(workflow.run(env), 1)
            self.assertIn("pagination_incomplete", summary.read_text())
            self.assertIn("attention_needed", summary.read_text())


    def test_refusal_names_only_a_fixed_reason(self):
        cases = ((discover.DiscoveryError("authentication_failed"), "authentication_failed"),
                 (metadata.ValidationError("Untrusted discovery workflow context"), "Untrusted discovery workflow context"),
                 (metadata.ValidationError("value ghs_secret123 leaked"), "ValidationError"),
                 (KeyError("GITHUB_EVENT_PATH"), "KeyError"),
                 (OSError(2, "No such file", "/home/runner/private"), "FileNotFoundError"))
        for error, reason in cases:
            stderr = io.StringIO()
            with patch.object(workflow, "check_policy", side_effect=error), contextlib.redirect_stderr(stderr):
                self.assertEqual(workflow.main(["--check-policy"]), 1)
            self.assertEqual(stderr.getvalue(), f"Compatibility workflow refused ({reason}); no remote writes were made.\n")


if __name__ == "__main__":
    unittest.main()
