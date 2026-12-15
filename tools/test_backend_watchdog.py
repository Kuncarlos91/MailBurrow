"""Independent monitor checks using fictional data and GET-only transports."""
import copy
import json
import unittest
from unittest.mock import Mock, patch

from compatibility import advisory_history, discover, validate, watchdog as w

NOW = "2026-12-12T18:00:00Z"
NAME = "backend-compatibility-monitor.yml"


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.manifest = validate.load_json(validate.ROOT / "config/backend-compatibility.json")
        source = discover.FixtureSource(validate.load_json(validate.ROOT / "test/fixtures/compatibility/releases.json"))
        source.origin = "github"
        self.releases = discover.poll(self.manifest, discover.initial_state(self.manifest), source, NOW)
        self.saved = advisory_history.initial(self.manifest)
        self.polls = []
        for row in self.saved["sources"]:
            row["last_success"] = {"origin": "github", "at": NOW}
            self.polls.append(dict(backend_id=row["backend_id"], origin="github", poll_complete=True, advisories=[]))

    def rows(self):
        return w.queues(self.releases, self.saved, self.manifest, NOW)

    def test_matches_only_reviewed_stable_github_tag_id_and_commit(self):
        pins = w.candidate_pins()
        for backend, identities in pins.items():
            for pin in identities:
                obs = dict(fingerprint="fixture-current", origin="github", prerelease=False,
                           source_commit=dict(state="recorded", value=pin["source_commit"]),
                           tag=("v" if backend == "open-archiver" else "") + pin["version"])
                item = dict(current_fingerprint=obs["fingerprint"], release_id=pin["release_id"],
                            observations=[obs])
                self.assertEqual(w.matched_version(backend, item, pins), pin["version"])
                self.assertIsNone(w.matched_version(backend, dict(item, release_id=1), pins))
                for change in (dict(origin="fixture"), dict(prerelease=True), dict(tag="latest"),
                               dict(source_commit=dict(state="recorded", value="a"*40))):
                    changed = dict(item, observations=[{**obs, **change}])
                    self.assertIsNone(w.matched_version(backend, changed, pins))

    def test_pending_match_requires_complete_scan_and_unchanged_fingerprint(self):
        current = copy.deepcopy(self.releases)
        candidate = current["sources"][0]["candidates"][0]
        with patch.object(w, "matched_version", return_value="fixture-reviewed"):
            rows = self.rows()
            w.compare_live(rows, self.releases, current, self.polls)
            self.assertEqual(len(rows[0]["pending_source_matches"]), 2)
            candidate["current_fingerprint"] = "fixture-changed"
            rows = self.rows()
            w.compare_live(rows, self.releases, current, self.polls)
            self.assertEqual(len(rows[0]["pending_source_matches"]), 1)
            current["sources"][0]["last_error"] = {"code": "rate_limited"}
            rows = self.rows()
            w.compare_live(rows, self.releases, current, self.polls)
            self.assertNotIn("pending_source_matches", rows[0])

    def test_advisory_age_is_independent(self):
        self.assertFalse(self.rows()[0]["reasons"])
        for when in ("2026-12-10T18:00:00Z", "2026-12-12T18:00:01Z"):
            self.saved["sources"][0]["last_success"]["at"] = when
            self.assertIn("invalid_or_stale_advisory_heartbeat", self.rows()[0]["reasons"])
        self.saved["sources"][0]["last_success"] = None
        self.assertIn("missing_live_advisory_poll", self.rows()[0]["reasons"])

    def test_changed_new_missing_without_mutating_history(self):
        before = copy.deepcopy(self.releases)
        current = copy.deepcopy(before)
        first, second = current["sources"][0]["candidates"]
        old = first["release_id"]
        first["release_id"] = 987654321
        second["current_fingerprint"] = "fixture-changed"
        rows = self.rows()
        w.compare_live(rows, self.releases, current, self.polls)
        self.assertEqual(rows[0]["new_ids"], [987654321])
        self.assertEqual(rows[0]["changed_ids"], [second["release_id"]])
        self.assertEqual(rows[0]["no_longer_listed_ids"], [old])
        self.assertEqual(rows[0]["oldest_pending_at"], NOW)
        self.assertEqual(self.releases, before)

    def test_incomplete_is_not_empty_or_healthy(self):
        current = discover.initial_state(self.manifest)
        self.polls[0]["poll_complete"] = False
        self.polls[1]["advisories"] = ["fixture-private"]
        rows = self.rows()
        w.compare_live(rows, self.releases, current, self.polls)
        self.assertNotIn("new_ids", rows[0])
        self.assertNotIn("published_advisories", rows[0])
        self.assertIn("published_advisory_review", rows[1]["reasons"])
        self.assertNotIn("fixture-private", json.dumps(rows))
        self.assertTrue(all(row["status"] == "attention_needed" for row in rows))

    def activity(self, *, count=1, attempt=1, runner="ubuntu-24.04", conclusion="success", duplicate=False):
        client = Mock()
        info = dict(path=".github/workflows/" + NAME, state="active", id=12)
        run = dict(id=13, workflow_id=12, path=info["path"], repository=dict(id=w.state.REPOSITORY_ID),
                   status="completed", conclusion=conclusion, run_attempt=attempt, created_at="2026-12-12T17:58:00Z")
        job = dict(id=14, run_id=13, status="completed", conclusion="success", labels=[runner],
                   runner_group_name="GitHub Actions", started_at="2026-12-12T17:58:59Z", completed_at=NOW)
        jobs = [job, job if duplicate else dict(job, id=15, conclusion="skipped")]
        client._request.side_effect = [info, dict(total_count=count, workflow_runs=[run]), dict(total_count=2, jobs=jobs)]
        result = w.activity(client, NAME, discover._timestamp_value(NOW))
        self.assertTrue(all(call.args[0] == "GET" for call in client._request.call_args_list))
        return result

    def test_minutes_round_up_and_failure_visible(self):
        result = self.activity(conclusion="failure")
        self.assertEqual(result["estimated_job_minutes"], 2)
        self.assertEqual(result["unsuccessful"], 1)

    def test_partial_duplicate_rerun_and_unexpected_runners_refused(self):
        for kw in [dict(count=2), dict(attempt=2), dict(duplicate=True), dict(runner="self-hosted")]:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.activity(**kw)

    @patch.object(w.state.StateStore, "read")
    @patch.object(w.discover, "poll")
    @patch.object(w.feeds, "poll")
    @patch.object(w, "activity")
    def test_cap_disabled_and_incomplete(self, activity, polls, poll, read):
        polls.return_value = self.polls
        poll.return_value = self.releases
        def snapshot():
            read.side_effect = [dict(state=self.releases), dict(state=self.saved)]
            return w.audit(discover._timestamp_value(NOW))
        activity.return_value = dict(active=True, unsuccessful=0, estimated_job_minutes=56)
        self.assertEqual(snapshot()["status"], "snapshot_ok")
        activity.return_value["unsuccessful"] = 1
        result = snapshot()
        self.assertEqual(result["status"], "snapshot_ok")
        self.assertEqual(result["estimated_job_minutes"], 112)
        self.assertTrue(all(row["unsuccessful"] == 1 for row in result["workflows"].values()))
        with patch.object(w, "CAP", 112):
            self.assertEqual(snapshot()["status"], "attention_needed")
        activity.return_value["active"] = False
        self.assertEqual(snapshot()["status"], "attention_needed")
        activity.side_effect = ValueError("fixture-sensitive")
        result = snapshot()
        self.assertIsNone(result["estimated_job_minutes"])
        self.assertFalse(result["billing_verified"])
        self.assertNotIn("fixture-sensitive", json.dumps(result))
        self.assertEqual(len(result["workflows"]), 2)
