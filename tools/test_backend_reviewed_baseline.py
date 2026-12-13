"""Only the immutable reviewed discovery cohort can leave the reporting queue."""
import copy
from collections import Counter
import unittest
from unittest.mock import patch

from compatibility import advisory_history, discover, health, report, validate, watchdog

FIRST = "2026-01-01T00:00:00Z"
NOW = "2026-01-09T00:00:00Z"


class ReviewedBaselineTests(unittest.TestCase):
    def setUp(self):
        self.manifest = validate.load_json(validate.ROOT / "config/backend-compatibility.json")
        self.fixture = validate.load_json(validate.ROOT / "test/fixtures/compatibility/releases.json")
        self.state = self.poll(discover.initial_state(self.manifest), FIRST)
        self.baseline = {"first_seen": FIRST, "observations": {
            item["issue_key"]: item["current_fingerprint"]
            for source in self.state["sources"] for item in source["candidates"]}}

    def poll(self, state, when=NOW):
        source = discover.FixtureSource(self.fixture)
        source.origin = "github"
        return discover.poll(self.manifest, state, source, when)

    def test_committed_cohort_is_exact_and_digest_bound(self):
        data = discover.reviewed_baseline()
        keys = data["observations"]
        self.assertEqual(Counter(key.split(":")[0] for key in keys),
                         {"mail-archiver": 63, "open-archiver": 16, "bichon": 58})
        for key, value in keys.items():
            self.assertRegex(value, discover.DIGEST_PATTERN)
            self.assertNotIn(key.split(":")[-1], {"467937238", "472373168", "478663375"})
        keys.clear()
        with patch.object(validate, "load_json", return_value=data), self.assertRaises(validate.ValidationError):
            discover.reviewed_baseline()

    def test_unchanged_history_retained_without_delivery_or_pending_age(self):
        state = self.poll(self.state)
        before = copy.deepcopy(state)
        with patch.object(discover, "reviewed_baseline", return_value=self.baseline):
            self.assertEqual(discover.proposals(state, self.manifest), [])
            self.assertEqual(health.assess(state, self.manifest, NOW)["status"], "observed_sources_ok")
            rows = watchdog.queues(state, advisory_history.initial(self.manifest), self.manifest, NOW)
            for row in rows:
                self.assertEqual(row["historical_observations"], 2)
                self.assertEqual(row["recent_pending_ids"], [])
                self.assertIsNone(row["oldest_pending_at"])
                self.assertEqual(row["overdue_reports"], 0)
            with self.assertRaisesRegex(report.ReportError, "report_historical"):
                report.candidate({"head": "a" * 40, "state": state}, self.manifest, "mail-archiver", 100, NOW)
        self.assertEqual(state, before)

    def test_moved_tag_and_reversion_stay_actionable(self):
        identity = self.fixture["sources"][0]["identities"]["100"]
        original = identity["source_commit"]
        identity["source_commit"] = "d" * 40
        changed = self.poll(self.state)
        identity["source_commit"] = original
        reverted = self.poll(changed)
        with patch.object(discover, "reviewed_baseline", return_value=self.baseline):
            for state in (changed, reverted):
                proposals = discover.proposals(state, self.manifest)
                self.assertEqual(len(proposals), 1)
                self.assertEqual(proposals[0]["action"], "create")
                row = health.assess(state, self.manifest, NOW)["sources"][0]
                self.assertEqual(row["reasons"], ["queue_overdue"])
                self.assertEqual(row["overdue_reports"], 1)
                report.candidate({"head": "a" * 40, "state": state}, self.manifest, "mail-archiver", 100, NOW)

    def test_delivery_binding_wins_and_new_observations_age_normally(self):
        state = self.poll(self.state)
        reported, bound = state["sources"][0]["candidates"]
        reported["reporting"] = {"issue_number": 42, "reported_fingerprint": reported["current_fingerprint"]}
        bound["reporting"]["issue_number"] = 43
        del self.baseline["observations"][state["sources"][1]["candidates"][0]["issue_key"]]
        with patch.object(discover, "reviewed_baseline", return_value=self.baseline):
            proposals = discover.proposals(state, self.manifest)
            self.assertEqual([(p["action"], p["issue_number"]) for p in proposals], [("update", 43), ("create", None)])
            rows = health.assess(state, self.manifest, NOW)["sources"]
            self.assertEqual([r["overdue_reports"] for r in rows], [1, 1, 0])

    def test_new_first_seen_fixture_and_stale_state_are_not_silenced(self):
        item = self.state["sources"][0]["candidates"][0]
        for key, value in (("first_seen", NOW), ("issue_key", "fixture-other"), ("current_fingerprint", "fixture-new")):
            self.assertEqual(discover.report_status({**item, key: value}, self.baseline), "pending")
        with patch.object(discover, "reviewed_baseline", return_value=self.baseline):
            for row in health.assess(self.state, self.manifest, NOW)["sources"]:
                self.assertEqual(row["reasons"], ["stale_heartbeat"])
        item["observations"][0]["origin"] = "fixture"
        self.assertEqual(discover.report_status(item, self.baseline), "pending")
