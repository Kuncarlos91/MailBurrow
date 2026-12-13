"""Synthetic issue/Git APIs only; no hosted workflows or remote writes."""
import contextlib
import copy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from compatibility import advisories, advisory_history as history, discover, incident_workflow, incidents, monitor, state, validate as metadata, workflow
from test_backend_durable_state import FakeGit, ENV, NOW, LATER
from test_backend_monitor import AdvisoryPages, Workflows, advisory
from test_backend_release_reporting import FakeIssues

ROOT = Path(__file__).resolve().parents[1]
T3 = "2026-12-01T01:02:00Z"
T4 = "2026-12-01T01:03:00Z"


class IncidentFixture(unittest.TestCase):
    def setUp(self):
        self.manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
        self.git = {key: FakeGit() for key in ("discovery", "advisory", "health")}
        self.stores = {"discovery": state.StateStore(self.git["discovery"], self.manifest), "advisory": history.AdvisoryStore(self.git["advisory"], self.manifest), "health": incidents.HealthStore(self.git["health"], self.manifest)}
        seed = discover.initial_state(self.manifest)
        for row in seed["sources"]: row["last_success"] = {"at": NOW, "origin": "github"}
        self.stores["discovery"]._commit(self.stores["discovery"].read(), seed, ENV["GITHUB_SHA"])
        self.issues = FakeIssues()
        self.workflows = Workflows(monitor.WORKFLOWS[0]).inspect()
        self.polls = advisories.poll(self.manifest, AdvisoryPages(), NOW, list(metadata.BACKENDS))
        for git in self.git.values(): git.calls.clear()

    def plan(self, now=NOW, env=None, polls=None, workflows=None):
        return incidents.make_plan(incidents.read_snapshots(self.stores), self.manifest, env or ENV, self.polls if polls is None else polls, self.workflows if workflows is None else workflows, now)

    def publish(self, plan=None, now=NOW, env=None):
        return incidents.publish(plan or self.plan(now, env), self.stores, self.issues, env or ENV, now)

    def ack(self, receipt, now=NOW, env=None):
        reader = copy.copy(self.issues)
        reader.writer = False
        return incidents.acknowledge(receipt, self.stores, reader, env or ENV, now)

    def mutation_count(self):
        return len([row for row in self.issues.calls if row[0] != "GET"])


class IncidentTests(IncidentFixture):
    def test_create_verify_and_acknowledge_only_health_branch(self):
        before = incidents.read_snapshots(self.stores)
        receipt = self.publish()
        self.assertEqual(receipt["action"], "created")
        self.assertTrue(all(call[0] == "GET" for git in self.git.values() for call in git.calls))
        head = self.ack(receipt)
        saved = self.stores["health"].read()["state"]
        self.assertEqual(saved["generation"], 1)
        self.assertEqual((saved["issue_number"], saved["issue_id"]), (1, 5001))
        self.assertEqual(saved["deliveries"][0]["event"]["status"], "attention_needed")
        self.assertEqual(incidents.read_snapshots(self.stores)["discovery"], before["discovery"])
        self.assertEqual(incidents.read_snapshots(self.stores)["advisory"], before["advisory"])
        commit = self.git["health"].commits[head]
        self.assertEqual(commit["parents"], [])
        tree = self.git["health"].trees[commit["tree"]["sha"]]["tree"]
        self.assertEqual([(row["path"], row["mode"]) for row in tree], [(incidents.STATE_PATH, "100644")])

    def test_unchanged_check_posts_nothing_and_creates_no_commit(self):
        self.ack(self.publish())
        head = self.git["health"].head
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        receipt = self.publish(self.plan(LATER, env), LATER, env)
        self.assertEqual(receipt["action"], "unchanged")
        self.assertEqual(self.ack(receipt, LATER, env), head)
        self.assertEqual(self.mutation_count(), 1)
        self.assertEqual(self.stores["health"].read()["state"]["generation"], 1)

    def test_recovery_closes_and_new_incident_reopens_same_issue(self):
        self.ack(self.publish())
        self.workflows = Workflows().inspect()
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        receipt = self.publish(self.plan(LATER, env), LATER, env)
        self.assertEqual(self.issues.issues[1]["state"], "closed")
        self.ack(receipt, LATER, env)
        self.workflows = Workflows(monitor.WORKFLOWS[0]).inspect()
        env = {**ENV, "GITHUB_RUN_ID": "125"}
        receipt = self.publish(self.plan(T3, env), T3, env)
        self.assertEqual(self.issues.issues[1]["state"], "open")
        self.ack(receipt, T3, env)
        self.assertEqual(len(self.issues.issues), 1)
        self.assertEqual(self.stores["health"].read()["state"]["generation"], 3)
        self.assertEqual([row[0] for row in self.issues.calls].count("POST"), 1)

    def test_healthy_first_check_creates_no_issue_or_data_branch(self):
        self.workflows = Workflows().inspect()
        receipt = self.publish()
        self.assertEqual(receipt["action"], "none")
        self.assertIsNone(self.ack(receipt))
        self.assertEqual(self.mutation_count(), 0)
        self.assertIsNone(self.git["health"].head)

    def test_lost_ack_or_create_response_recovers_without_duplicate_issue(self):
        def lose(_client): raise discover.DiscoveryError("upstream_unavailable")
        self.issues.after_write = lose
        with self.assertRaises(discover.DiscoveryError): self.publish()
        self.issues.after_write = None
        self.assertIsNone(self.git["health"].head)
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        receipt = self.publish(self.plan(LATER, env), LATER, env)
        self.assertEqual(receipt["action"], "unchanged")
        self.ack(receipt, LATER, env)
        self.assertEqual(self.mutation_count(), 1)

    def test_lost_recovery_ack_is_recovered_while_issue_remains_closed(self):
        self.ack(self.publish())
        self.workflows = Workflows().inspect()
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        self.publish(self.plan(LATER, env), LATER, env)
        env = {**ENV, "GITHUB_RUN_ID": "125"}
        receipt = self.publish(self.plan(T3, env), T3, env)
        self.ack(receipt, T3, env)
        self.assertEqual(self.mutation_count(), 2)
        self.assertEqual(self.issues.issues[1]["state"], "closed")
        self.assertEqual(self.stores["health"].read()["state"]["generation"], 2)

    def test_new_and_retained_advisories_prevent_false_recovery(self):
        self.workflows = Workflows().inspect()
        self.polls = advisories.poll(self.manifest, AdvisoryPages({("bichon", None): {"rows": [advisory()], "next_cursor": None}}), NOW, list(metadata.BACKENDS))
        receipt = self.publish()
        self.ack(receipt)
        snapshot = self.stores["advisory"].read()
        self.stores["advisory"].publish(history.make_proposal(snapshot, self.polls, self.manifest, ENV, list(metadata.BACKENDS), NOW), ENV, NOW)
        self.polls = advisories.poll(self.manifest, AdvisoryPages(), LATER, list(metadata.BACKENDS))
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        receipt = self.publish(self.plan(LATER, env), LATER, env)
        self.assertEqual(self.issues.issues[1]["state"], "open")
        event = incidents.inspect_issue(self.issues.issues[1])
        self.assertIn("retained_advisory_review_required", event["summary"]["reasons"])
        self.assertEqual(event["summary"]["advisories"][2]["retained_review_required"], 1)

    def test_advisory_not_saved_separately_still_retains_review_in_delivery_history(self):
        self.workflows = Workflows().inspect()
        self.polls = advisories.poll(self.manifest, AdvisoryPages({("bichon", None): {"rows": [advisory()], "next_cursor": None}}), NOW, list(metadata.BACKENDS))
        self.ack(self.publish())
        self.polls = advisories.poll(self.manifest, AdvisoryPages(), LATER, list(metadata.BACKENDS))
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        self.ack(self.publish(self.plan(LATER, env), LATER, env), LATER, env)
        self.assertEqual(self.issues.issues[1]["state"], "open")
        self.assertIn("retained_advisory_review_required", incidents.inspect_issue(self.issues.issues[1])["summary"]["reasons"])
        self.assertIsNone(self.git["advisory"].head)

    def test_unacknowledged_advisory_cannot_be_erased_by_empty_feed_recovery(self):
        self.workflows = Workflows().inspect()
        self.polls = advisories.poll(self.manifest, AdvisoryPages({("bichon", None): {"rows": [advisory()], "next_cursor": None}}), NOW, list(metadata.BACKENDS))
        self.publish()
        self.polls = advisories.poll(self.manifest, AdvisoryPages(), LATER, list(metadata.BACKENDS))
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        with self.assertRaisesRegex(incidents.IncidentError, "incident_issue_conflict"):
            self.publish(self.plan(LATER, env), LATER, env)
        self.assertEqual(self.issues.issues[1]["state"], "open")
        self.assertEqual(self.mutation_count(), 1)
        self.assertIsNone(self.git["health"].head)

    def test_failed_source_stale_discovery_and_disabled_workflow_remain_attention(self):
        for source in ("poll", "discovery", "workflow"):
            with self.subTest(source=source):
                workflows = Workflows().inspect()
                polls = copy.deepcopy(self.polls)
                snapshots = incidents.read_snapshots(self.stores)
                if source == "poll": polls[0].update(poll_complete=False, error_code="rate_limited")
                elif source == "discovery": snapshots["discovery"]["state"]["sources"][0]["last_success"] = None
                else: workflows = self.workflows
                plan = incidents.make_plan(snapshots, self.manifest, ENV, polls, workflows, NOW)
                self.assertEqual(incidents.validate_plan(plan, snapshots, self.manifest, ENV, NOW)["status"], "attention_needed")

    def test_tampered_stale_expired_or_partial_plan_stops_before_writes(self):
        plan = self.plan()
        for key, value in (("run_id", "999"), ("source_sha", "b"*40), ("run_attempt", "2"), ("manifest_digest", "sha256:"+"b"*64), ("kind", "other"), ("extra", "synthetic")):
            with self.subTest(key=key), self.assertRaises((ValueError, TypeError)):
                self.publish({**plan, key: value})
        for key in ("discovery", "advisory", "health"):
            tampered = copy.deepcopy(plan)
            tampered["bindings"][key]["digest"] = "sha256:" + "b"*64
            with self.assertRaises(incidents.IncidentError): self.publish(tampered)
        for change in ("partial", "fixture", "extra_poll", "extra_workflow", "missing_workflow", "raw_text"):
            bad = copy.deepcopy(plan)
            if change == "partial": bad["polls"].pop()
            elif change == "fixture": bad["polls"][0]["origin"] = "fixture"
            elif change == "extra_poll": bad["polls"][0]["extra"] = "synthetic-sensitive"
            elif change == "extra_workflow": bad["workflows"][0]["extra"] = "synthetic-sensitive"
            elif change == "missing_workflow": bad["workflows"].pop()
            else: bad["polls"][0]["advisories"] = [{"summary": "synthetic-sensitive"}]
            with self.subTest(change=change), self.assertRaises(ValueError): self.publish(bad)
        for when in ("2026-12-01T00:59:59Z", "2026-12-01T01:15:01Z"):
            with self.assertRaisesRegex(incidents.IncidentError, "incident_expired"): self.publish(plan, when)
        self.git["discovery"].main = "b"*40
        with self.assertRaisesRegex(incidents.IncidentError, "incident_stale"): self.publish(plan)
        self.assertEqual(self.mutation_count(), 0)

    def test_edited_locked_manual_closed_foreign_and_duplicate_issues_refuse_writes(self):
        self.publish()
        original = copy.deepcopy(self.issues.issues[1])
        for key, value in (("title", "Edited"), ("body", original["body"]+"Human note"), ("state", "closed"), ("locked", True), ("user", {**original["user"], "id": 1}), ("pull_request", {}), ("html_url", "https://example.invalid/1")):
            self.issues.issues[1] = {**copy.deepcopy(original), key: value}
            with self.subTest(key=key), self.assertRaises(ValueError): self.publish()
        self.issues.issues[1] = original
        self.issues.add(incidents.render(incidents.inspect_issue(original)))
        with self.assertRaisesRegex(incidents.IncidentError, "incident_issue_conflict"): self.publish()
        self.assertEqual(self.mutation_count(), 1)

    def test_deleted_or_replaced_bound_issue_cannot_be_silently_recreated(self):
        self.ack(self.publish())
        del self.issues.issues[1]
        with self.assertRaisesRegex(incidents.IncidentError, "incident_issue_conflict"): self.publish()
        self.assertEqual(self.mutation_count(), 1)

    def test_incomplete_duplicate_and_malformed_scans_fail_without_mutation(self):
        rows = [{"number": i+1, "title": "Unrelated", "body": None} for i in range(100)]
        for pages in (lambda _: rows, lambda page: [{"number": (page-1)*100+i+1, "title": "Unrelated", "body": None} for i in range(100)], lambda _: {}, lambda _: [{"number": 1, "body": []}]):
            self.issues.pages = pages
            with self.assertRaisesRegex(incidents.IncidentError, "incident_scan_incomplete"): self.publish()
        self.assertEqual(self.mutation_count(), 0)

    def test_tampered_receipt_or_post_publish_edit_never_acknowledges(self):
        receipt = self.publish()
        for key, value in (("issue_id", 999), ("issue_number", True), ("body_digest", "sha256:"+"b"*64), ("action", "other"), ("extra", "synthetic")):
            with self.subTest(key=key), self.assertRaises(ValueError): self.ack({**receipt, key: value})
        self.issues.issues[1]["body"] += "Human note"
        with self.assertRaises(ValueError): self.ack(receipt)
        self.assertIsNone(self.git["health"].head)

    def test_state_race_leaves_issue_unacknowledged_without_force_or_retry(self):
        receipt = self.publish()
        self.git["health"].before_ref_write = lambda git: setattr(git, "head", "d"*40)
        with self.assertRaisesRegex(state.StateError, "state_conflict"): self.ack(receipt)
        self.assertEqual(self.git["health"].head, "d"*40)
        self.assertEqual(self.mutation_count(), 1)
        self.assertTrue(all(payload["force"] is False for method, _, payload in self.git["health"].calls if method == "PATCH"))

    def test_source_moves_during_scan_or_issue_changes_during_write_stop_visibly(self):
        def scan(_page):
            self.git["discovery"].main = "b"*40
            return []
        self.issues.pages = scan
        with self.assertRaisesRegex(incidents.IncidentError, "incident_stale"): self.publish()
        self.assertEqual(self.mutation_count(), 0)
        self.git["discovery"].main = ENV["GITHUB_SHA"]
        self.issues.pages = None
        self.issues.after_write = lambda client: client.issues[1].update(body="Edited after write")
        with self.assertRaises(ValueError): self.publish()
        self.assertIsNone(self.git["health"].head)

    def test_issue_contains_only_bounded_normalized_summary_and_public_context(self):
        self.polls = advisories.poll(self.manifest, AdvisoryPages({("bichon", None): {"rows": [advisory()], "next_cursor": None}}), NOW, list(metadata.BACKENDS))
        self.publish()
        body = self.issues.issues[1]["body"]
        for text in ("@everyone", "<script>", "synthetic-package", "< 3.0.0", "synthetic-sensitive"):
            self.assertNotIn(text, body)
        self.assertIn("does not prove notification arrival", body)
        self.assertLessEqual(len(body.encode()), incidents.MAX_BODY)
        event = incidents.inspect_issue(self.issues.issues[1])
        event["status"] = "observed_checks_ok"
        event["summary"]["reasons"] = []
        with self.assertRaises(ValueError): incidents.validate_event(event)

    def test_full_ledger_refuses_changed_issue_before_mutation(self):
        self.ack(self.publish())
        self.workflows = Workflows().inspect()
        with patch.object(incidents, "MAX_DELIVERIES", 1), self.assertRaisesRegex(incidents.IncidentError, "incident_capacity"):
            self.plan(LATER)
        self.assertEqual(self.mutation_count(), 1)

    def test_schema_refuses_history_pruning_forged_digest_and_backwards_clock(self):
        self.ack(self.publish())
        value = self.stores["health"].read()["state"]
        for field, bad in (("generation", 0), ("issue_number", None), ("extra", "synthetic")):
            with self.assertRaises(ValueError): incidents.encoded({**value, field: bad}, self.manifest)
        changed = copy.deepcopy(value)
        changed["deliveries"][0]["body_digest"] = "sha256:"+"b"*64
        with self.assertRaises(ValueError): incidents.encoded(changed, self.manifest)
        with self.assertRaisesRegex(incidents.IncidentError, "incident_stale"): self.plan("2026-12-01T00:59:59Z")

    def test_issue_client_has_only_bounded_repo_issue_routes_and_no_retry(self):
        reader = incidents.IssueClient()
        with self.assertRaisesRegex(incidents.IncidentError, "incident_read_only"): reader.call("POST", payload={"title": incidents.TITLE, "body": "Synthetic"})
        client = incidents.IssueClient(writer=True)
        with patch.object(client, "_request", return_value={}) as request:
            client.call("PATCH", 1, {"title": incidents.TITLE, "body": "Synthetic", "state": "closed"})
            self.assertEqual(request.call_args.args[1], state.PREFIX+"/issues/1")
            for args in (("DELETE", 1), ("PATCH", "https://example.invalid"), ("POST", 1)):
                with self.assertRaises(ValueError): client.call(*args)
            with self.assertRaises(ValueError): client.call("PATCH", 1, {"state": "closed"})
        client.opener.open = Mock(side_effect=HTTPError("https://api.github.com",429,"Synthetic",{},None))
        with self.assertRaises(discover.DiscoveryError): client.call("POST", payload={"title": incidents.TITLE, "body": "Synthetic"})
        self.assertEqual(client.opener.open.call_count, 1)

    def test_health_client_cannot_write_discovery_advisory_or_app_targets(self):
        client = incidents.HealthClient(writer=True)
        with patch.object(client, "_request", return_value={}) as request:
            for branch in (state.BRANCH, history.BRANCH, "main"):
                with self.assertRaises(ValueError): client.call("PATCH", "/git/refs/heads/"+branch, {"sha": "a"*40, "force": False})
            for path in (state.STATE_PATH, history.STATE_PATH, ".github/workflows/ci.yml"):
                with self.assertRaises(ValueError): client.call("POST", "/git/trees", {"tree": [{"path":path,"mode":"100644","type":"blob","sha":"a"*40}]})
            request.assert_not_called()


class IncidentWorkflowTests(IncidentFixture):
    def event(self, publish="false"):
        return {"repository": {"id": state.REPOSITORY_ID, "full_name": state.REPOSITORY, "private": False, "owner": {"id": state.OWNER_ID}}, "sender": {"id": state.OWNER_ID}, "inputs": {"publish": publish}}

    def test_workflow_default_off_roles_and_closed_policy(self):
        workflow.check_policy()
        policy = incident_workflow.expected_workflow()
        self.assertEqual(set(policy["on"]), {"workflow_dispatch"})
        self.assertFalse(policy["on"]["workflow_dispatch"]["inputs"]["publish"]["default"])
        self.assertEqual(policy["concurrency"], workflow.expected_workflow()["concurrency"])
        self.assertEqual(policy["jobs"]["preview"]["permissions"], {"contents":"read","actions":"read"})
        self.assertEqual(policy["jobs"]["publish"]["permissions"], {"contents":"read","issues":"write"})
        self.assertEqual(policy["jobs"]["acknowledge"]["permissions"], {"contents":"write","issues":"read"})
        self.assertIn("always()", policy["jobs"]["publish"]["if"])
        self.assertIn("always()", policy["jobs"]["acknowledge"]["if"])
        for job in policy["jobs"].values():
            self.assertIn(workflow.GUARD, job["if"])
            self.assertEqual(job["runs-on"], "ubuntu-24.04")
            self.assertFalse(job["steps"][0]["with"]["persist-credentials"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root/".github/workflows"
            path.mkdir(parents=True)
            for source in (ROOT/".github/workflows").glob("backend-compatibility-*"): (path/source.name).write_bytes(source.read_bytes())
            from compatibility import entrypoints as e
            for change in ("default", "combined", "schedule", "runner", "command", "storage", "guard", "input"):
                bad = e.monitor_policy()
                if change == "default": bad["on"]["workflow_dispatch"]["inputs"]["publish"]["default"] = True
                elif change == "combined": bad["jobs"]["incidents_publish"]["permissions"]["contents"] = "write"
                elif change == "schedule": bad["on"]["schedule"] = [{"cron":"0 * * * *"}]
                elif change == "runner": bad["jobs"]["incidents_preview"]["runs-on"] = "self-hosted"
                elif change == "command": bad["jobs"]["incidents_publish"]["steps"][-1]["run"] += " ${{ inputs.publish }}"
                elif change == "storage": bad["jobs"]["incidents_preview"]["steps"].append({"uses":"actions/upload-artifact@synthetic"})
                elif change == "guard": bad["jobs"]["incidents_acknowledge"]["if"] = "true"
                else: bad["on"]["workflow_dispatch"]["inputs"]["url"] = {"type":"string"}
                (path/e.MONITOR).write_text(json.dumps(bad))
                with self.assertRaises(ValueError): workflow.check_policy(root)

    def test_context_and_opt_in_refuse_before_clients_or_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"event.json"
            path.write_text(json.dumps(self.event()))
            env = {**ENV, "GITHUB_EVENT_PATH":str(path)}
            with patch.object(incident_workflow.subprocess, "run", return_value=SimpleNamespace(stdout=ENV["GITHUB_SHA"])):
                self.assertFalse(incident_workflow.checked_context(env))
                for key in workflow.CONTEXT:
                    with self.subTest(key=key), self.assertRaises(ValueError): incident_workflow.checked_context({**env,key:"other"})
                for inputs in ({"publish":True,"backend":"bichon"},{"publish":"yes"},{"publish":1},{}):
                    event = self.event(); event["inputs"] = inputs; path.write_text(json.dumps(event))
                    with self.assertRaises(ValueError): incident_workflow.checked_context(env)
            with patch.object(incident_workflow, "checked_context", return_value=False), patch.object(incident_workflow.state, "StateClient") as client:
                with self.assertRaises(ValueError): incident_workflow.run(ENV, "publish")
                client.assert_not_called()

    def test_guarded_preview_is_read_only_and_keeps_attention_failure(self):
        snapshots = incidents.read_snapshots(self.stores)
        for opted in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                summary, output = Path(directory)/"summary", Path(directory)/"output"
                env = {**ENV,"GITHUB_STEP_SUMMARY":str(summary),"GITHUB_OUTPUT":str(output)}
                with patch.object(incident_workflow,"checked_context",return_value=opted), patch.object(incidents,"read_snapshots",return_value=snapshots), patch.object(incidents.HealthStore,"head",return_value=ENV["GITHUB_SHA"]), patch.object(incident_workflow.advisories,"poll",return_value=self.polls), patch.object(monitor,"WorkflowSource",return_value=Workflows(monitor.WORKFLOWS[0])), patch.object(incident_workflow,"datetime") as clock, contextlib.redirect_stdout(io.StringIO()) as log:
                    clock.now.return_value=datetime(2026,12,1,1,0,tzinfo=timezone.utc)
                    self.assertEqual(incident_workflow.run(env,"preview"),1)
                self.assertEqual(output.exists(), opted)
                self.assertIn('"publish_requested": '+str(opted).lower(),log.getvalue())
                self.assertNotIn("synthetic-sensitive",summary.read_text()+log.getvalue())
                if opted: self.assertEqual(state.decode_proposal(output.read_text().split("=",1)[1].strip())["polls"], self.polls)
        self.assertEqual(self.mutation_count(), 0)

    def test_guarded_publication_and_separate_acknowledgement_round_trip(self):
        plan = self.plan()
        with tempfile.TemporaryDirectory() as directory:
            summary, output = Path(directory)/"summary", Path(directory)/"output"
            env = {**ENV,"GITHUB_STEP_SUMMARY":str(summary),"GITHUB_OUTPUT":str(output),"INCIDENT_PLAN":state.encode_proposal(plan)}
            def issue_client(_token, *, writer):
                client = copy.copy(self.issues); client.writer = writer
                return client
            with patch.object(incident_workflow,"checked_context",return_value=True), patch.object(incident_workflow.state,"StateStore",return_value=self.stores["discovery"]), patch.object(incident_workflow.history,"AdvisoryStore",return_value=self.stores["advisory"]), patch.object(incidents,"HealthStore",return_value=self.stores["health"]), patch.object(incidents,"IssueClient",side_effect=issue_client), patch.object(incident_workflow,"datetime") as clock, contextlib.redirect_stdout(io.StringIO()):
                clock.now.return_value=datetime(2026,12,1,1,0,tzinfo=timezone.utc)
                self.assertEqual(incident_workflow.run(env,"publish"),0)
                self.assertIsNone(self.git["health"].head)
                env["INCIDENT_RECEIPT"] = output.read_text().split("=",1)[1].strip()
                self.assertEqual(incident_workflow.run(env,"acknowledge"),0)
            self.assertEqual(self.stores["health"].read()["state"]["generation"],1)
            self.assertEqual(self.mutation_count(),1)

    def test_fixed_failure_diagnostics_never_echo_payload_or_token(self):
        for mode in ("preview", "publish", "acknowledge"):
            err=io.StringIO()
            with patch.object(incident_workflow,"run",side_effect=OSError("synthetic-sensitive")), contextlib.redirect_stderr(err):
                self.assertEqual(incident_workflow.main(["--"+mode]),1)
            self.assertNotIn("synthetic-sensitive",err.getvalue())
            self.assertIn("OSError",err.getvalue())


if __name__ == "__main__":
    unittest.main()
