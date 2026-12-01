"""Owner-operated read-only advisory snapshot and discovery/workflow health report."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import advisories, discover, health, report_workflow, state as durable, validate as metadata, workflow
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import advisories, discover, health, report_workflow, state as durable, validate as metadata, workflow

WORKFLOW_NAME = "backend-compatibility-monitor.yml"
WORKFLOWS = (workflow.WORKFLOW_NAME, report_workflow.WORKFLOW_NAME, WORKFLOW_NAME)
WORKFLOW_STATES = {"active", "deleted", "disabled_fork", "disabled_inactivity", "disabled_manually"}
DISPLAY_LIMIT = 10


def expected_workflow():
    return {"name": "Backend compatibility health", "on": {"workflow_dispatch": {"inputs": {
        "backend": {"description": "Public sources to inspect without writes", "required": True, "type": "choice", "default": "all", "options": ["all", *metadata.BACKENDS]},
    }}}, "permissions": {"contents": "read"}, "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False},
        "jobs": {"inspect": {"if": "${{ " + workflow.GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 5,
            "permissions": {"contents": "read", "actions": "read"}, "steps": [
                {"name": "Check out run source", "uses": workflow.CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                {"name": "Validate compatibility workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                {"name": "Inspect public advisories and monitor health", "env": {"GITHUB_TOKEN": "${{ github.token }}"}, "run": "python3 tools/compatibility/monitor.py --run"},
            ]}}}


class WorkflowSource(discover.GitHubSource):
    def inspect(self):
        result = []
        for name in WORKFLOWS:
            try:
                value = self._request("GET", durable.PREFIX + "/actions/workflows/" + name)
                metadata.require(isinstance(value, dict) and type(value.get("id")) is int and value["id"] > 0 and value.get("path") == ".github/workflows/" + name and value.get("state") in WORKFLOW_STATES, "Invalid workflow metadata")
                result.append({"workflow": name, "state": value["state"], "error_code": None})
            except discover.DiscoveryError as error:
                result.append({"workflow": name, "state": "unavailable", "error_code": error.code})
            except (metadata.ValidationError, TypeError):
                result.append({"workflow": name, "state": "unavailable", "error_code": "malformed_response"})
        return result


def inspect(snapshot, manifest, advisory_source, workflow_source, now, selected):
    discovery = health.assess(snapshot["state"], manifest, now, selected)
    sources = advisories.poll(manifest, advisory_source, now, selected)
    workflows = workflow_source.inspect()
    # Do not hash wall time/heartbeat age: stable incident signals retain one
    # identity/fingerprint until reasons, queue counts or advisory metadata change.
    reasons = []
    if discovery["status"] == "attention_needed":
        reasons.append("discovery_state_attention")
    if any(not row["poll_complete"] for row in sources):
        reasons.append("advisory_source_unavailable")
    if any(row["advisories"] for row in sources):
        reasons.append("advisory_review_required")
    if any(row["origin"] != "github" for row in sources):
        reasons.append("fixture_advisory_source")
    if any(row["state"] != "active" for row in workflows):
        reasons.append("workflow_unavailable")
    signal = {"discovery": discovery, "advisories": sources, "workflows": workflows, "reasons": reasons}
    return {"schema_version": 1, "scope": "published_repository_advisories_and_discovery_state", "checked_at": now, "scheduled_monitoring": "disabled_by_design", **signal,
        "status": "attention_needed" if reasons else "observed_checks_ok",
        "health_proposal": {"issue_key": "backend-compatibility-monitor-health", "action": "create_or_update" if reasons else "none", "fingerprint": discover.digest(signal), "published": False}}


def render(result):
    text = "## Public advisory and discovery health\n\n"
    text += f"Observed at: `{result['checked_at']}`; status: `{result['status']}`.\n\n"
    text += "Coverage is limited to published repository advisory feeds, saved discovery state and manual workflow availability. An empty feed is not proof of no vulnerabilities. No affected-version or mail API compatibility verdict is made.\n\n"
    for row in result["discovery"]["sources"]:
        reasons = ", ".join(row["reasons"]) or "none"
        text += f"Discovery `{row['backend_id']}`: reasons `{reasons}`; pending {row['pending_reports']}; overdue {row['overdue_reports']}.\n\n"
    for row in result["advisories"]:
        text += f"Advisories `{row['backend_id']}`: complete `{str(row['poll_complete']).lower()}`; count {len(row['advisories'])}; error `{row['error_code'] or 'none'}`; origin `{row['origin']}`.\n\n"
        repository = metadata.BACKENDS[row["backend_id"]][0]
        for value in row["advisories"][:DISPLAY_LIMIT]:
            text += f"- [{value['ghsa_id']}](https://github.com/{repository}/security/advisories/{value['ghsa_id']}): `{value['severity']}`, withdrawn `{str(value['withdrawn']).lower()}`, metadata complete `{str(value['metadata_complete']).lower()}`; review required.\n"
        if len(row["advisories"]) > DISPLAY_LIMIT:
            text += f"\nDisplayed {DISPLAY_LIMIT} of {len(row['advisories'])}; all records contributed to the attention signal.\n"
        text += "\n"
    for row in result["workflows"]:
        text += f"Workflow `{row['workflow']}`: `{row['state']}`; error `{row['error_code'] or 'none'}`.\n\n"
    proposal = result["health_proposal"]
    text += f"Health issue proposal: `{proposal['issue_key']}`; action `{proposal['action']}`; fingerprint `{proposal['fingerprint']}`; published `false`.\n\n"
    text += "No issue/state update, alert delivery or durable advisory snapshot was performed. Schedules are disabled by design; this manual check is not an independently scheduled watchdog.\n"
    metadata.require(len(text.encode("utf-8")) <= 16 * 1024, "Monitor summary limit exceeded")
    return text


def run(environment):
    event, selected = workflow.checked_context(environment)
    metadata.require(set(event["inputs"]) == {"backend"}, "Unexpected monitor inputs")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    store = durable.StateStore(durable.StateClient(environment.get("GITHUB_TOKEN")), manifest)
    snapshot = store.read()
    metadata.require(store.head("main") == environment["GITHUB_SHA"], "Monitor source changed")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = inspect(snapshot, manifest, advisories.GitHubAdvisories(environment.get("GITHUB_TOKEN")), WorkflowSource(environment.get("GITHUB_TOKEN")), now, selected)
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(render(result))
    attention = result["status"] == "attention_needed"
    print("Public advisory/health check requires attention." if attention else "Public advisory/health snapshot completed; coverage is limited.")
    return 1 if attention else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, action="store_true")
    parser.parse_args(argv)
    try:
        return run(os.environ)
    except (ValueError, TypeError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f"Public advisory/health check stopped ({workflow.refusal_reason(error)}); no remote writes were made.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
