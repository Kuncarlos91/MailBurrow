"""Offline regression tests for compatibility claims, never live server proof."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from compatibility import validate as validator

ROOT = Path(__file__).resolve().parents[1]


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.manifest = validator.load_json(ROOT / "config/backend-compatibility.json")
        self.result = validator.load_json(ROOT / "test/fixtures/compatibility/untested.json")

    def reject_manifest(self, data):
        with self.assertRaises(validator.ValidationError):
            validator.validate_manifest(data)

    def reject_result(self, data, manifest=None):
        with self.assertRaises(validator.ValidationError):
            validator.validate_result(data, manifest or self.manifest)

    def passing_fixture(self):
        """Construct fictional complete evidence solely to test the gate."""
        manifest = copy.deepcopy(self.manifest)
        backend = manifest["backends"][2]
        identities = backend["execution"]["identities"]
        for key, value in identities.items():
            if isinstance(value, dict):
                value.clear()
                value.update(state="recorded", value=("sha256:" + "a" * 64 if "digest" in key else "a" * 40))
        backend["execution"]["runtime_dependencies"] = {"state": "recorded", "value": [{"name": "synthetic_database", "digest": "sha256:" + "b" * 64}]}
        result = copy.deepcopy(self.result)
        result.update(status="host_compatible", reason="all_required_checks_passed", run_url="https://github.com/Kuncarlos91/MailBurrow/actions/runs/1", inventory_digest=validator.inventory_digest(manifest))
        for phase in ("baseline", "candidate"):
            execution = result[phase]
            execution["identities"] = copy.deepcopy(identities)
            execution["state"] = "passed"
            execution["checks"] = [{"id": name, "required": True, "outcome": "pass"} for name in backend["contract"]["required_checks"]]
            self.recount(execution)
        return manifest, result

    def recount(self, execution):
        execution["counts"] = {name: sum(item["outcome"] == outcome for item in execution["checks"]) for name, outcome in (("passed", "pass"), ("failed", "fail"), ("skipped", "skip"))}

    def test_committed_inventory_and_example_are_valid_but_unexecuted(self):
        validator.validate_manifest(self.manifest)
        validator.validate_result(self.result, self.manifest)
        self.assertEqual(self.result["status"], "untested")
        for backend in self.manifest["backends"]:
            self.assertFalse(validator._ready(backend["execution"]["identities"]))

    def test_inventory_matches_published_matrix_without_promoting_ios(self):
        matrix = (ROOT / "docs/testing/status.md").read_text(encoding="utf-8")
        for backend in self.manifest["backends"]:
            self.assertIn(backend["reviewed_version"], matrix)
            self.assertEqual(backend["release_evidence"]["platforms"]["ios"], "unverified")

    def test_unknown_fields_rejected_at_each_depth(self):
        for location in (self.manifest, self.manifest["backends"][0], self.manifest["backends"][0]["execution"]["identities"]["image_digest"]):
            location["synthetic_unexpected"] = "do not echo"
            self.reject_manifest(self.manifest)
            del location["synthetic_unexpected"]
        for location in (self.result, self.result["candidate"], self.result["candidate"]["counts"]):
            location["synthetic_unexpected"] = "do not echo"
            self.reject_result(self.result)
            del location["synthetic_unexpected"]

    def test_missing_duplicate_or_unknown_backend_rejected(self):
        for change in ("missing", "duplicate", "unknown"):
            value = copy.deepcopy(self.manifest)
            if change == "missing":
                value["backends"].pop()
            elif change == "duplicate":
                value["backends"][1] = copy.deepcopy(value["backends"][0])
            else:
                value["backends"][0]["id"] = "synthetic_backend"
            self.reject_manifest(value)

    def test_repository_edition_and_credentials_cannot_be_substituted(self):
        for key, replacement in (("repository", "synthetic/project"), ("edition", "enterprise")):
            value = copy.deepcopy(self.manifest)
            value["backends"][2][key] = replacement
            self.reject_manifest(value)
        self.manifest["backends"][1]["contract"]["credential_header"] = "Authorization"
        self.reject_manifest(self.manifest)

    def test_mutating_post_and_duplicate_operation_rejected(self):
        operation = self.manifest["backends"][2]["contract"]["operations"][2]
        operation["path"] = "/api/v1/delete-message"
        self.reject_manifest(self.manifest)
        operation["path"] = "/api/v1/search-messages"
        self.manifest["backends"][2]["contract"]["operations"].append(copy.deepcopy(operation))
        self.reject_manifest(self.manifest)

    def test_mutable_or_malformed_identity_rejected(self):
        for value in ("latest", "v2.4.2", "sha256:" + "a" * 63, "sha256:" + "A" * 64):
            self.manifest["backends"][2]["execution"]["identities"]["image_digest"] = {"state": "recorded", "value": value}
            self.reject_manifest(self.manifest)

    def test_boolean_cannot_impersonate_schema_version_or_count(self):
        self.manifest["schema_version"] = True
        self.reject_manifest(self.manifest)
        self.result["candidate"]["counts"]["passed"] = False
        self.reject_result(self.result)

    def test_inventory_fingerprint_binds_result_to_reviewed_inputs(self):
        self.manifest["backends"][0]["reviewed_version"] = "2611.3"
        self.reject_result(self.result)

    def test_canonical_digest_ignores_json_format_and_key_order(self):
        reordered = json.loads(json.dumps(self.manifest, sort_keys=True, indent=4))
        self.assertEqual(validator.inventory_digest(self.manifest), validator.inventory_digest(reordered))

    def test_complete_synthetic_evidence_can_validate(self):
        manifest, result = self.passing_fixture()
        validator.validate_result(result, manifest)

    def test_empty_or_unexecuted_evidence_cannot_pass(self):
        self.result.update(status="host_compatible", reason="all_required_checks_passed")
        self.reject_result(self.result)

    def test_each_missing_identity_blocks_pass(self):
        for field in ("server_commit", "image_digest", "fixture_commit", "recipe_commit", "contract_digest"):
            manifest, result = self.passing_fixture()
            result["candidate"]["identities"][field] = {"state": "unresolved", "reason": "not_recorded"}
            self.reject_result(result, manifest)

    def test_uninventoried_runtime_dependencies_block_pass(self):
        manifest, result = self.passing_fixture()
        manifest["backends"][2]["execution"]["runtime_dependencies"] = {"state": "unresolved", "reason": "recipe_unverified"}
        result["inventory_digest"] = validator.inventory_digest(manifest)
        self.reject_result(result, manifest)

    def test_missing_skipped_failed_or_optional_required_check_blocks_pass(self):
        for change in ("missing", "skip", "fail", "optional", "unknown", "duplicate"):
            manifest, result = self.passing_fixture()
            execution = result["candidate"]
            if change == "missing":
                execution["checks"].pop()
            elif change in {"skip", "fail"}:
                execution["checks"][0]["outcome"] = change
            elif change == "optional":
                execution["checks"][0]["required"] = False
            elif change == "unknown":
                execution["checks"][0]["id"] = "synthetic_unknown_check"
            else:
                execution["checks"].append(copy.deepcopy(execution["checks"][0]))
            self.recount(execution)
            self.reject_result(result, manifest)

    def test_false_counts_are_rejected(self):
        manifest, result = self.passing_fixture()
        result["candidate"]["counts"]["passed"] += 1
        self.reject_result(result, manifest)

    def test_different_test_inputs_cannot_be_compared(self):
        for field in ("app_commit", "adapter_commit", "fixture_commit", "recipe_commit", "contract_digest"):
            manifest, result = self.passing_fixture()
            result["adapter_track"] = "development"
            old = result["candidate"]["identities"][field]
            if isinstance(old, dict):
                old["value"] = old["value"].replace("a", "c")
            else:
                result["candidate"]["identities"][field] = "c" * 40
            self.reject_result(result, manifest)

    def test_development_adapter_is_distinct_from_released_adapter(self):
        manifest, result = self.passing_fixture()
        for phase in ("baseline", "candidate"):
            result[phase]["identities"]["app_commit"] = "c" * 40
            result[phase]["identities"]["adapter_commit"] = "c" * 40
        self.reject_result(result, manifest)
        result["adapter_track"] = "development"
        validator.validate_result(result, manifest)

    def test_baseline_image_and_edition_must_match_inventory(self):
        manifest, result = self.passing_fixture()
        result["baseline"]["identities"]["image_digest"]["value"] = "sha256:" + "b" * 64
        self.reject_result(result, manifest)
        manifest, result = self.passing_fixture()
        result["edition"] = "enterprise"
        self.reject_result(result, manifest)

    def test_regression_needs_passing_baseline_and_failing_candidate(self):
        manifest, result = self.passing_fixture()
        result.update(status="action_needed", reason="candidate_regression")
        self.reject_result(result, manifest)
        result["candidate"]["state"] = "failed"
        result["candidate"]["checks"][0]["outcome"] = "fail"
        self.recount(result["candidate"])
        validator.validate_result(result, manifest)
        result["baseline"] = copy.deepcopy(result["candidate"])
        self.reject_result(result, manifest)
        result.update(status="infrastructure_failed", reason="infrastructure_error")
        validator.validate_result(result, manifest)

    def test_queue_infrastructure_and_security_review_remain_nonpassing(self):
        for status, reason in (("queued", "awaiting_execution"), ("action_needed", "security_review_required")):
            self.result.update(status=status, reason=reason)
            validator.validate_result(self.result, self.manifest)
        self.result.update(status="infrastructure_failed", reason="infrastructure_error", run_url="https://github.com/Kuncarlos91/MailBurrow/actions/runs/1")
        self.result["baseline"]["state"] = "infrastructure_failed"
        validator.validate_result(self.result, self.manifest)

    def test_execution_needs_sanitized_public_run_reference(self):
        for url in (None, "https://synthetic.example/run/1", "https://github.com/Kuncarlos91/MailShelf/actions/runs/1"):
            manifest, result = self.passing_fixture()
            result["run_url"] = url
            self.reject_result(result, manifest)

    def test_json_loader_rejects_duplicate_nonfinite_deep_and_oversized_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'\xff', b'[' * 50 + b'0' + b']' * 50, b' ' * (validator.MAX_BYTES + 1)):
                path.write_bytes(raw)
                with self.assertRaises(validator.ValidationError):
                    validator.load_json(path)

    def test_unknown_schema_vocabulary_and_external_references_rejected(self):
        for schema in ({"allOf": []}, {"$ref": "https://synthetic.example/schema.json"}, {"$ref": "file:///synthetic.json"}):
            with self.assertRaises(validator.ValidationError):
                validator._validate({}, schema, schema)

    def test_cli_failure_does_not_echo_input_values_or_untrusted_member_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-sensitive-path.json"
            self.result["synthetic-sensitive-member"] = "synthetic-sensitive-value"
            path.write_text(json.dumps(self.result), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(validator.main(["result", str(path)]), 1)
            self.assertNotIn("synthetic-sensitive", out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
