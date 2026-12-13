"""Synthetic reporting and Git APIs only; no issues or remote refs are written."""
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

from compatibility import discover, incident_workflow, monitor, report, report_workflow, state, validate as metadata, workflow
from test_backend_durable_state import FakeGit, ENV, NOW, LATER

ROOT = Path(__file__).resolve().parents[1]


class FakeIssues:
    writer = True

    def __init__(self):
        self.issues, self.calls = {}, []
        self.pages = None
        self.after_write = None

    def add(self, document):
        number = len(self.issues) + 1
        value = {"number": number, "id": 5000 + number, "url": f"https://api.github.com{state.PREFIX}/issues/{number}", "html_url": f"https://github.com/{state.REPOSITORY}/issues/{number}", "user": copy.deepcopy(report.BOT), "state": "open", "locked": False, **document}
        self.issues[number] = value
        return copy.deepcopy(value)

    def call(self, method, number=None, payload=None, *, page=None):
        self.calls.append((method, number, copy.deepcopy(payload), page))
        if method == "GET":
            if page is not None:
                return copy.deepcopy(self.pages(page) if self.pages else list(self.issues.values())[(page-1)*100:page*100])
            return copy.deepcopy(self.issues[number])
        value = self.add(payload) if method == "POST" else self.issues[number]
        if method == "PATCH":
            value.update(payload)
        if self.after_write:
            self.after_write(self)
        return copy.deepcopy(value)


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.manifest = metadata.load_json(ROOT / "config/backend-compatibility.json")
        self.fixture = metadata.load_json(ROOT / "test/fixtures/compatibility/releases.json")
        self.git = FakeGit()
        self.store = state.StateStore(self.git, self.manifest)
        self.issues = FakeIssues()
        source = discover.FixtureSource(self.fixture)
        source.origin = "github"
        before = self.store.read()
        after = discover.poll(self.manifest, before["state"], source, NOW)
        self.store.publish(state.make_proposal(before, after, self.manifest, ENV, list(metadata.BACKENDS), NOW), ENV, NOW)
        self.snapshot = self.store.read()
        self.release_id = self.snapshot["state"]["sources"][2]["candidates"][0]["release_id"]
        self.plan = report.make_plan(self.snapshot, self.manifest, ENV, "bichon", self.release_id, NOW)
        self.value = report.validate_plan(self.plan, self.snapshot, self.manifest, ENV, NOW)
        self.git.calls.clear()

    def publish(self, plan=None, env=None, now=NOW):
        return report.publish(plan or self.plan, self.store, self.issues, env or ENV, now)

    def test_scope_only_describes_discovery_and_preserves_exact_bound_legacy_body(self):
        self.publish()
        issue = self.issues.issues[1]
        self.assertIn(report.DISCOVERY_SCOPE, issue["body"])
        issue["body"] = issue["body"].replace(report.DISCOVERY_SCOPE, report.LEGACY_SCOPE)
        value = copy.deepcopy(self.value)
        with patch.object(report, "LEGACY_BODY_DIGEST", discover.digest(issue["body"])):
            with self.assertRaises(report.ReportError):
                report.inspect_issue(issue, value, self.manifest)
            value["reporting"] = {"issue_number": 1, "reported_fingerprint": value["current_fingerprint"]}
            self.assertEqual(report.inspect_issue(issue, value, self.manifest), value["current_fingerprint"])
            issue["body"] += " "
            with self.assertRaises(report.ReportError):
                report.inspect_issue(issue, value, self.manifest)
        issue["body"] = issue["body"][:-1]
        with self.assertRaises(report.ReportError):
            report.inspect_issue(issue, value, self.manifest)

    def test_one_exact_candidate_is_created_and_only_its_verified_reporting_is_acknowledged(self):
        receipt = self.publish()
        self.assertEqual(receipt["action"], "created")
        self.assertEqual(len(self.issues.issues), 1)
        self.assertTrue(all(method == "GET" for method, _, _ in self.git.calls))
        head = report.acknowledge(receipt, self.store, self.issues, ENV, NOW)
        saved = self.store.read()["state"]
        expected = copy.deepcopy(self.snapshot["state"])
        expected["generation"] += 1
        selected = next(x for x in expected["sources"][2]["candidates"] if x["release_id"] == self.release_id)
        selected["reporting"] = {"issue_number": 1, "reported_fingerprint": self.plan["fingerprint"]}
        self.assertEqual(saved, expected)
        self.assertEqual(self.git.commits[head]["parents"], [self.snapshot["head"]])
        self.assertEqual(len(discover.proposals(saved, self.manifest)), len(discover.proposals(self.snapshot["state"], self.manifest))-1)

    def test_lost_acknowledgement_is_recovered_without_creating_a_second_issue(self):
        self.publish()
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        plan = report.make_plan(self.store.read(), self.manifest, env, "bichon", self.release_id, LATER)
        receipt = self.publish(plan, env, LATER)
        self.assertEqual(receipt["action"], "recovered")
        report.acknowledge(receipt, self.store, self.issues, env, LATER)
        self.assertEqual([x[0] for x in self.issues.calls].count("POST"), 1)
        self.assertEqual([x[0] for x in self.issues.calls].count("PATCH"), 0)

    def test_lost_create_response_is_not_retried_and_fresh_scan_recovers_the_issue(self):
        def lose_response(_client):
            raise discover.DiscoveryError("upstream_unavailable")
        self.issues.after_write = lose_response
        with self.assertRaises(discover.DiscoveryError):
            self.publish()
        self.assertEqual(self.store.read(), self.snapshot)
        self.issues.after_write = None
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        plan = report.make_plan(self.store.read(), self.manifest, env, "bichon", self.release_id, LATER)
        receipt = self.publish(plan, env, LATER)
        self.assertEqual(receipt["action"], "recovered")
        self.assertEqual([x[0] for x in self.issues.calls].count("POST"), 1)
        report.acknowledge(receipt, self.store, self.issues, env, LATER)

    def test_upstream_prose_and_unsafe_tag_never_enter_the_public_issue(self):
        fixture = copy.deepcopy(self.fixture)
        for source in fixture["sources"]:
            if source["backend_id"] == "bichon":
                for page in source["pages"]:
                    for release in page["releases"]:
                        if release["id"] == self.release_id:
                            release.update(name="@everyone synthetic title", body="<script>synthetic prose</script>", tag_name="`synthetic-unsafe-tag` @everyone")
        source = discover.FixtureSource(fixture)
        source.origin = "github"
        after = discover.poll(self.manifest, self.snapshot["state"], source, LATER)
        value = report.candidate({"head": self.snapshot["head"], "state": after}, self.manifest, "bichon", self.release_id, LATER)
        document = report.render(value, self.manifest, ENV["GITHUB_SHA"], ENV["GITHUB_RUN_ID"])
        self.assertIn("Tag: `unresolved`", document["body"])
        for raw in ("@everyone", "synthetic title", "<script>", "synthetic prose", "synthetic-unsafe-tag"):
            self.assertNotIn(raw, json.dumps(document))

    def test_fresh_repeat_of_acknowledged_report_is_a_no_op(self):
        report.acknowledge(self.publish(), self.store, self.issues, ENV, NOW)
        env = {**ENV, "GITHUB_RUN_ID": "124"}
        snapshot = self.store.read()
        plan = report.make_plan(snapshot, self.manifest, env, "bichon", self.release_id, LATER)
        receipt = self.publish(plan, env, LATER)
        self.git.calls.clear()
        self.assertEqual(report.acknowledge(receipt, self.store, self.issues, env, LATER), snapshot["head"])
        self.assertTrue(all(x[0] == "GET" for x in self.git.calls))
        self.assertEqual(len(self.issues.issues), 1)

    def test_changed_observation_updates_the_same_issue_and_preserves_history(self):
        report.acknowledge(self.publish(), self.store, self.issues, ENV, NOW)
        fixture = copy.deepcopy(self.fixture)
        for source in fixture["sources"]:
            if source["backend_id"] == "bichon":
                for page in source["pages"]:
                    for release in page["releases"]:
                        if release["id"] == self.release_id:
                            release["body"] = "Synthetic changed metadata"
        source = discover.FixtureSource(fixture)
        source.origin = "github"
        snapshot = self.store.read()
        after = discover.poll(self.manifest, snapshot["state"], source, LATER, ["bichon"])
        self.store.publish(state.make_proposal(snapshot, after, self.manifest, ENV, ["bichon"], LATER), ENV, LATER)
        plan = report.make_plan(self.store.read(), self.manifest, ENV, "bichon", self.release_id, LATER)
        self.assertNotEqual(plan["fingerprint"], self.plan["fingerprint"])
        receipt = self.publish(plan, now=LATER)
        self.assertEqual(receipt["action"], "updated")
        report.acknowledge(receipt, self.store, self.issues, ENV, LATER)
        saved = self.store.read()["state"]["sources"][2]["candidates"][0]
        self.assertEqual(len(saved["observations"]), 2)
        self.assertEqual(saved["first_seen"], NOW)
        self.assertEqual(saved["reporting"], {"issue_number": 1, "reported_fingerprint": plan["fingerprint"]})
        self.assertEqual(len(self.issues.issues), 1)

    def test_forged_author_repository_or_pull_request_is_not_overwritten(self):
        original = self.issues.add(report.render(self.value, self.manifest, ENV["GITHUB_SHA"], ENV["GITHUB_RUN_ID"]))
        for changes in ({"user": {**report.BOT, "id": 1}}, {"url": "https://api.github.com/repos/example/synthetic/issues/1"}, {"html_url": "https://example.invalid/issues/1"}, {"pull_request": {}}):
            self.issues.issues[1] = {**copy.deepcopy(original), **changes}
            with self.assertRaises(report.ReportError):
                self.publish()
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_human_edits_and_closed_or_locked_issues_stop_without_new_issue_or_reopen(self):
        original = self.issues.add(report.render(self.value, self.manifest, ENV["GITHUB_SHA"], ENV["GITHUB_RUN_ID"]))
        for changes in ({"body": original["body"] + "Human note"}, {"state": "closed"}, {"locked": True}, {"body": "Marker removed"}):
            self.issues.issues[1] = {**copy.deepcopy(original), **changes}
            with self.assertRaises(report.ReportError):
                self.publish()
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_duplicate_markers_or_missing_existing_issue_binding_are_refused(self):
        document = report.render(self.value, self.manifest, ENV["GITHUB_SHA"], ENV["GITHUB_RUN_ID"])
        self.issues.add(document)
        self.issues.add(document)
        with self.assertRaisesRegex(report.ReportError, "report_issue_conflict"):
            self.publish()
        self.issues.issues.clear()
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["state"]["sources"][2]["candidates"][0]["reporting"]["issue_number"] = 91
        selected = report.candidate(snapshot, self.manifest, "bichon", self.release_id, NOW)
        with self.assertRaisesRegex(report.ReportError, "report_issue_conflict"):
            report.find_issue(self.issues, selected, self.manifest)
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_pagination_must_finish_before_any_write_and_includes_closed_issues(self):
        self.issues.pages = lambda page: [{"number": (page-1)*100+i+1, "title": "Synthetic unrelated", "body": None} for i in range(100)]
        with self.assertRaisesRegex(report.ReportError, "report_scan_incomplete"):
            self.publish()
        self.assertEqual(len(self.issues.calls), report.MAX_ISSUE_PAGES)
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_duplicate_pages_and_malformed_issue_results_refuse_publication(self):
        rows = [{"number": i+1, "title": "Synthetic unrelated", "body": None} for i in range(100)]
        for page_function in (lambda _: rows, lambda _: {}, lambda _: [{"number": 1, "body": []}]):
            self.issues.pages = page_function
            with self.assertRaises(report.ReportError):
                self.publish()
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_wrong_run_source_inventory_state_fingerprint_and_expired_plans_fail_before_issue_writes(self):
        for key, value in (("run_id", "999"), ("source_sha", "b"*40), ("run_attempt", "2"), ("manifest_digest", "sha256:"+"b"*64), ("expected_head", "b"*40), ("expected_state_digest", "sha256:"+"b"*64), ("fingerprint", "sha256:"+"b"*64), ("backend_id", "all"), ("release_id", True), ("extra", "synthetic")):
            with self.subTest(key=key), self.assertRaises((report.ReportError, state.StateError)):
                self.publish({**self.plan, key: value})
        for now in ("2026-12-01T00:59:59Z", "2026-12-01T01:15:01Z"):
            with self.assertRaises(report.ReportError):
                self.publish(now=now)
        self.git.main = "b"*40
        with self.assertRaisesRegex(report.ReportError, "report_stale"):
            self.publish()
        self.assertTrue(all(x[0] == "GET" for x in self.issues.calls))

    def test_fixture_failed_stale_or_missing_latest_candidates_cannot_be_reported(self):
        for kind in ("fixture", "error", "missing"):
            snapshot = copy.deepcopy(self.snapshot)
            src = snapshot["state"]["sources"][2]
            if kind == "fixture":
                src["last_success"]["origin"] = "fixture"
            elif kind == "error":
                src["last_error"] = {"at": NOW, "code": "upstream_unavailable"}
            else:
                src["last_success"]["at"] = LATER
            with self.assertRaises(report.ReportError):
                report.make_plan(snapshot, self.manifest, ENV, "bichon", self.release_id, LATER)
        with self.assertRaises(report.ReportError):
            report.make_plan(self.snapshot, self.manifest, ENV, "bichon", self.release_id, "2026-12-03T01:00:00Z")

    def test_receipt_tampering_or_issue_changes_cannot_acknowledge_delivery(self):
        receipt = self.publish()
        for key, value in (("issue_id", 999), ("issue_number", True), ("body_digest", "sha256:"+"b"*64), ("action", "unknown"), ("extra", "synthetic")):
            with self.subTest(key=key), self.assertRaises(report.ReportError):
                report.acknowledge({**receipt, key: value}, self.store, self.issues, ENV, NOW)
        self.issues.issues[1]["body"] += "Human note"
        with self.assertRaises(report.ReportError):
            report.acknowledge(receipt, self.store, self.issues, ENV, NOW)
        self.assertEqual(self.store.read(), self.snapshot)

    def test_state_cas_race_refuses_acknowledgement_without_force_or_duplicate_publication(self):
        receipt = self.publish()
        self.git.before_ref_write = lambda git: setattr(git, "head", "d"*40)
        with self.assertRaisesRegex(state.StateError, "state_conflict"):
            report.acknowledge(receipt, self.store, self.issues, ENV, NOW)
        self.assertEqual(self.git.head, "d"*40)
        self.assertTrue(all(payload["force"] is False for method, _, payload in self.git.calls if method == "PATCH"))
        self.assertEqual(len(self.issues.issues), 1)

    def test_output_is_bounded_and_contains_no_upstream_prose_or_compatibility_pass(self):
        document = report.render(self.value, self.manifest, ENV["GITHUB_SHA"], ENV["GITHUB_RUN_ID"])
        self.assertIn("**untested**", document["body"])
        self.assertNotIn("Synthetic changed metadata", document["body"])
        self.assertEqual(report.decode(report.encode(self.plan)), self.plan)
        for payload in ("", "%%%", "a"*(report.MAX_TRANSFER+1)):
            with self.assertRaises(report.ReportError):
                report.decode(payload)
        with self.assertRaises(report.ReportError):
            report.encode({"large": "a"*report.MAX_TRANSFER})

    def test_issue_reader_cannot_write_and_writer_has_no_cross_repo_or_comment_route(self):
        reader = report.IssueClient()
        with self.assertRaisesRegex(report.ReportError, "report_read_only"):
            reader.call("POST", payload={"title": "Synthetic", "body": "Synthetic"})
        client = report.IssueClient(writer=True)
        with patch.object(client, "_request", return_value=[]) as request:
            client.call("GET", page=1)
            self.assertEqual(request.call_args.args[1], state.PREFIX+"/issues?state=all&per_page=100&page=1")
            for args in (("DELETE", 1), ("PATCH", "https://example.invalid"), ("POST", 1)):
                with self.assertRaises(report.ReportError):
                    client.call(*args)
            with self.assertRaises(report.ReportError):
                client.call("PATCH", 1, {"state": "closed"})

    def test_issue_mutation_rate_limit_is_not_retried(self):
        client = report.IssueClient(writer=True)
        client.opener.open = Mock(side_effect=HTTPError("https://api.github.com",429,"Synthetic",{"Retry-After":"0"},None))
        with self.assertRaises(discover.DiscoveryError):
            client.call("POST", payload={"title":"Synthetic", "body":"Synthetic"})
        self.assertEqual(client.opener.open.call_count,1)


    def test_guarded_preview_publish_and_separate_acknowledgement_transfer(self):
        event={"repository":{"id":state.REPOSITORY_ID,"private":False,"full_name":state.REPOSITORY,"owner":{"id":state.OWNER_ID}},"sender":{"id":state.OWNER_ID},"inputs":{"backend":"bichon","release_id":str(self.release_id),"publish":"true"}}
        def git_client(_token, *, writer=False):
            self.git.writer=writer
            return self.git
        def issue_client(_token, *, writer=False):
            self.issues.writer=writer
            return self.issues
        with tempfile.TemporaryDirectory() as directory:
            event_path,output,summary=[Path(directory)/name for name in ("event.json","output.txt","summary.md")]
            event_path.write_text(json.dumps(event))
            env={**ENV,"GITHUB_EVENT_PATH":str(event_path),"GITHUB_OUTPUT":str(output),"GITHUB_STEP_SUMMARY":str(summary),"GITHUB_TOKEN":"synthetic-sensitive-token"}
            with patch.object(report_workflow.durable,"StateClient",side_effect=git_client),patch.object(report_workflow.report,"IssueClient",side_effect=issue_client),patch.object(workflow.subprocess,"run",return_value=SimpleNamespace(stdout=ENV["GITHUB_SHA"])),patch.object(report_workflow,"datetime") as clock,contextlib.redirect_stdout(io.StringIO()):
                clock.now.return_value=datetime(2026,12,1,1,0,tzinfo=timezone.utc)
                self.assertEqual(report_workflow.run(env,"preview"),0)
                env["REPORT_PLAN"]=output.read_text().splitlines()[0].split("=",1)[1]
                self.assertEqual(self.issues.calls,[])
                self.assertEqual(report_workflow.run(env,"publish"),0)
                self.assertTrue(all(method=="GET" for method,_,_ in self.git.calls))
                env["REPORT_RECEIPT"]=output.read_text().splitlines()[1].split("=",1)[1]
                self.assertEqual(report_workflow.run(env,"acknowledge"),0)
            self.assertNotIn("synthetic-sensitive-token",output.read_text()+summary.read_text())
            self.assertEqual(self.store.read()["state"]["generation"],2)
            self.assertEqual(len(self.issues.issues),1)


class ReportingPolicyTests(unittest.TestCase):
    def event(self):
        return {"repository":{"id":state.REPOSITORY_ID,"private":False,"full_name":state.REPOSITORY,"owner":{"id":state.OWNER_ID}},"sender":{"id":state.OWNER_ID},"inputs":{"backend":"bichon","release_id":"123","publish":"false"}}

    def test_default_preview_and_permission_separation_share_discovery_concurrency(self):
        policy=report_workflow.expected_workflow()
        self.assertEqual(set(policy["on"]),{"workflow_dispatch"})
        self.assertFalse(policy["on"]["workflow_dispatch"]["inputs"]["publish"]["default"])
        self.assertNotIn("all",policy["on"]["workflow_dispatch"]["inputs"]["backend"]["options"])
        self.assertEqual(policy["concurrency"],workflow.expected_workflow()["concurrency"])
        self.assertEqual(policy["jobs"]["preview"]["permissions"],{"contents":"read"})
        self.assertEqual(policy["jobs"]["report"]["permissions"],{"contents":"read","issues":"write"})
        self.assertEqual(policy["jobs"]["acknowledge"]["permissions"],{"contents":"write","issues":"read"})
        for name,job in policy["jobs"].items():
            self.assertIn(workflow.GUARD,job["if"])
            if name!="preview":self.assertIn("inputs.publish == true",job["if"])
            self.assertEqual(job["runs-on"],"ubuntu-24.04")
            self.assertNotIn("secrets.",json.dumps(job))
            self.assertFalse(job["steps"][0]["with"]["persist-credentials"])

    def test_policy_rejects_reporting_permission_trigger_command_and_storage_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); path=root/".github/workflows"; path.mkdir(parents=True)
            (path/workflow.WORKFLOW_NAME).write_text(json.dumps(workflow.expected_workflow()))
            (path/monitor.WORKFLOW_NAME).write_text(json.dumps(monitor.expected_workflow()))
            (path/incident_workflow.WORKFLOW_NAME).write_text(json.dumps(incident_workflow.expected_workflow()))
            from compatibility import bichon_workflow, mail_archiver_workflow, open_archiver_workflow
            (path/bichon_workflow.WORKFLOW_NAME).write_text(json.dumps(bichon_workflow.expected_workflow()))
            (path/mail_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(mail_archiver_workflow.expected_workflow()))
            (path/open_archiver_workflow.WORKFLOW_NAME).write_text(json.dumps(open_archiver_workflow.expected_workflow()))
            from compatibility import cycle
            (path/cycle.NAME).write_text(json.dumps(cycle.expected_workflow()))
            for kind in ("preview_write","combined_write","default_publish","schedule","runner","command","upload"):
                policy=report_workflow.expected_workflow()
                if kind=="preview_write":policy["jobs"]["preview"]["permissions"]["contents"]="write"
                elif kind=="combined_write":policy["jobs"]["report"]["permissions"]["contents"]="write"
                elif kind=="default_publish":policy["on"]["workflow_dispatch"]["inputs"]["publish"]["default"]=True
                elif kind=="schedule":policy["on"]["schedule"]=[{"cron":"0 * * * *"}]
                elif kind=="runner":policy["jobs"]["report"]["runs-on"]="self-hosted"
                elif kind=="command":policy["jobs"]["report"]["steps"][-1]["run"]+=" ${{ inputs.release_id }}"
                else:policy["jobs"]["report"]["steps"].append({"uses":"actions/upload-artifact@synthetic"})
                (path/report_workflow.WORKFLOW_NAME).write_text(json.dumps(policy))
                with self.assertRaises(metadata.ValidationError):workflow.check_policy(root)
            (path/report_workflow.WORKFLOW_NAME).write_text(json.dumps(report_workflow.expected_workflow()))
            workflow.check_policy(root)

    def test_context_requires_owner_main_attempt_one_exact_numeric_release_and_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"event.json"; path.write_text(json.dumps(self.event()))
            env={**ENV,"GITHUB_EVENT_PATH":str(path)}
            with patch.object(workflow.subprocess,"run",return_value=SimpleNamespace(stdout=ENV["GITHUB_SHA"])):
                self.assertEqual(report_workflow.checked_context(env),("bichon",123,False))
                for key in workflow.CONTEXT:
                    with self.subTest(key=key),self.assertRaises(metadata.ValidationError):report_workflow.checked_context({**env,key:"synthetic-other"})
                for field,value in (("backend","all"),("release_id","1; echo synthetic"),("release_id","01"),("release_id","9007199254740992"),("release_id",1),("publish",1),("publish","yes")):
                    event=self.event();event["inputs"][field]=value;path.write_text(json.dumps(event))
                    with self.assertRaises(metadata.ValidationError):report_workflow.checked_context(env)
                path.write_text(json.dumps(self.event()))
                with patch.object(report_workflow.durable,"StateClient") as client,self.assertRaises(metadata.ValidationError):report_workflow.run(env,"publish")
                client.assert_not_called()

    def test_failure_diagnostics_never_echo_exception_data_or_claim_no_writes_after_mutation(self):
        for mode in ("preview","publish","acknowledge"):
            stderr=io.StringIO()
            with patch.object(report_workflow,"run",side_effect=OSError("synthetic-sensitive-token")),contextlib.redirect_stderr(stderr):
                self.assertEqual(report_workflow.main(["--"+mode]),1)
            self.assertNotIn("synthetic-sensitive-token",stderr.getvalue())
            self.assertIn("Preview made no remote writes" if mode=="preview" else "a remote write may have completed",stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
