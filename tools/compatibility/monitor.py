"""Owner-operated read-only advisory snapshot and discovery/workflow health report."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import advisories, advisory_history as history, discover, health, report_workflow, state as durable, validate as metadata, workflow
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import advisories, advisory_history as history, discover, health, report_workflow, state as durable, validate as metadata, workflow

WORKFLOW_NAME = "backend-compatibility-monitor.yml"
LEGACY_WORKFLOWS = (workflow.WORKFLOW_NAME, report_workflow.WORKFLOW_NAME, WORKFLOW_NAME)
from compatibility.entrypoints import MONITOR, TEST
WORKFLOWS = (MONITOR, TEST)
WORKFLOW_STATES = {"active", "deleted", "disabled_fork", "disabled_inactivity", "disabled_manually"}
DISPLAY_LIMIT = 10


def expected_workflow():
    return {"name": "Backend compatibility health", "on": {"workflow_dispatch": {"inputs": {
        "backend": {"description": "Public advisory sources to inspect", "required": True, "type": "choice", "default": "all", "options": ["all", *metadata.BACKENDS]},
        "persist_advisories": {"description": "Save validated public advisory history on its dedicated data branch", "required": True, "type": "boolean", "default": False},
    }}}, "permissions": {"contents": "read"}, "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False},
        "jobs": {"inspect": {"if": "${{ " + workflow.GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 5,
            "permissions": {"contents": "read", "actions": "read"}, "outputs": {"advisory_proposal": "${{ steps.inspect.outputs.advisory_proposal }}"}, "steps": [
                {"name": "Check out run source", "uses": workflow.CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                {"name": "Validate compatibility workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                {"name": "Inspect public advisories and monitor health", "id": "inspect", "env": {"GITHUB_TOKEN": "${{ github.token }}"}, "run": "python3 tools/compatibility/monitor.py --run"},
            ]},
            "persist": {"needs": "inspect", "if": "${{ always() && (" + workflow.GUARD + ") && inputs.persist_advisories == true && (needs.inspect.result == 'success' || (needs.inspect.result == 'failure' && needs.inspect.outputs.advisory_proposal != '')) }}",
                "runs-on": "ubuntu-24.04", "timeout-minutes": 2, "permissions": {"contents": "write"}, "steps": [
                    {"name": "Check out run source", "uses": workflow.CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                    {"name": "Validate compatibility workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                    {"name": "Persist validated public advisory history", "env": {"GITHUB_TOKEN": "${{ github.token }}", "ADVISORY_PROPOSAL": "${{ needs.inspect.outputs.advisory_proposal }}"}, "run": "python3 tools/compatibility/monitor.py --persist"},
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


def inspect(snapshot, manifest, advisory_source, workflow_source, now, selected, history_snapshot=None):
    sources = advisories.poll(manifest, advisory_source, now, selected)
    workflows = workflow_source.inspect()
    return assessment(snapshot, manifest, sources, workflows, now, selected, history_snapshot)


def assessment(snapshot, manifest, sources, workflows, now, selected, history_snapshot=None):
    """Deterministic assessment shared with the isolated incident publisher."""
    discovery = health.assess(snapshot["state"], manifest, now, selected)
    prior = history_snapshot["state"] if history_snapshot is not None else history.initial(manifest)
    next_history = history.advance(prior, sources, manifest, selected, now)
    history_signal = history.signals(next_history, selected)
    # Do not hash wall time/heartbeat age: stable incident signals retain one
    # identity/fingerprint until reasons, queue counts or advisory metadata change.
    reasons = []
    if discovery["status"] == "attention_needed":
        reasons.append("discovery_state_attention")
    if any(not row["poll_complete"] for row in sources):
        reasons.append("advisory_source_unavailable")
    if any(row["advisories"] for row in sources):
        reasons.append("advisory_review_required")
    if any(row["advisories"] for row in history_signal):
        reasons.append("retained_advisory_review_required")
    if any(row["origin"] != "github" for row in sources):
        reasons.append("fixture_advisory_source")
    if any(row["state"] != "active" for row in workflows):
        reasons.append("workflow_unavailable")
    signal = {"discovery": discovery, "advisories": sources, "advisory_history_signal": history_signal, "workflows": workflows, "reasons": reasons}
    return {"schema_version": 1, "scope": "published_repository_advisories_and_discovery_state", "checked_at": now, "scheduled_monitoring": "not_assessed", **signal,
        "advisory_history": {"generation_before": prior["generation"], "generation_proposed": next_history["generation"], "changes": history.compare(prior, next_history, selected)},
        "status": "attention_needed" if reasons else "observed_checks_ok",
        "health_proposal": {"issue_key": "backend-compatibility-monitor-health", "action": "create_or_update" if reasons else "none", "fingerprint": discover.digest(signal), "published": False}}


def render(result):
    text = "## Public advisory and discovery health\n\n"
    text += f"Observed at: `{result['checked_at']}`; status: `{result['status']}`.\n\n"
    text += "Coverage is limited to published repository advisory feeds, saved discovery state and manual workflow availability. An empty feed is not proof of no vulnerabilities. No affected-version or mail API compatibility verdict is made.\n\n"
    for row in result["discovery"]["sources"]:
        reasons = ", ".join(row["reasons"]) or "none"
        text += f"Discovery `{row['backend_id']}`: reasons `{reasons}`; historical {row['historical_observations']}; pending {row['pending_reports']}; overdue {row['overdue_reports']}.\n\n"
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
    saved = result["advisory_history"]
    text += f"Advisory history comparison: prior generation {saved['generation_before']}; proposed generation {saved['generation_proposed']}.\n\n"
    for row in saved["changes"]:
        text += f"History `{row['backend_id']}`: new {row['new']}, changed {row['changed']}, newly withdrawn {row['withdrawn']}, reappeared {row['reappeared']}, no longer listed {row['no_longer_listed']}; retained review-required {row['retained_review_required']}.\n\n"
    proposal = result["health_proposal"]
    text += f"Health issue proposal: `{proposal['issue_key']}`; action `{proposal['action']}`; fingerprint `{proposal['fingerprint']}`; published `false`.\n\n"
    text += "The read job made no remote write or alert delivery. History saving requires an explicit choice and a separate writer. Schedule activation is checked separately. This manual check is not an independently scheduled watchdog.\n"
    metadata.require(len(text.encode("utf-8")) <= 16 * 1024, "Monitor summary limit exceeded")
    return text


def checked_context(environment):
    workflow.check_policy()
    event = metadata.load_json(environment["GITHUB_EVENT_PATH"])
    from compatibility.entrypoints import monitor_event
    if 'operation' in event.get('inputs', {}):
        event = monitor_event(event, 'health')
    metadata.require(isinstance(event, dict) and isinstance(event.get("inputs"), dict) and "backend" in event["inputs"] and set(event["inputs"]) <= {"backend", "persist_advisories"}, "Unexpected monitor inputs")
    value = event["inputs"].get("persist_advisories", False)
    metadata.require(type(value) is bool or (isinstance(value, str) and value in {"true", "false"}), "Invalid advisory saving choice")
    context = copy.deepcopy(event)
    context["inputs"] = {"backend": event["inputs"]["backend"]}
    backend = workflow.authorize(environment, context)
    checkout = subprocess.run(["git", "rev-parse", "HEAD"], cwd=metadata.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    metadata.require(checkout == environment["GITHUB_SHA"], "Workflow checkout differs from run source")
    return workflow.selected_backends(backend), value is True or value == "true"


def run(environment):
    selected, save = checked_context(environment)
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    store = durable.StateStore(durable.StateClient(environment.get("GITHUB_TOKEN")), manifest)
    snapshot = store.read()
    metadata.require(store.head("main") == environment["GITHUB_SHA"], "Monitor source changed")
    history_snapshot = history.AdvisoryStore(history.AdvisoryStateClient(environment.get("GITHUB_TOKEN")), manifest).read()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = inspect(snapshot, manifest, advisories.GitHubAdvisories(environment.get("GITHUB_TOKEN")), WorkflowSource(environment.get("GITHUB_TOKEN")), now, selected, history_snapshot)
    if save:
        proposal = history.make_proposal(history_snapshot, result["advisories"], manifest, environment, selected, now)
        with Path(environment["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            stream.write("advisory_proposal=" + durable.encode_proposal(proposal) + "\n")
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(render(result))
    attention = result["status"] == "attention_needed"
    log = {"backends": [{"backend_id": row["backend_id"], "complete": row["poll_complete"], "advisory_count": len(row["advisories"]), "error_code": row["error_code"]} for row in result["advisories"]], "history_generation_before": result["advisory_history"]["generation_before"], "history_generation_proposed": result["advisory_history"]["generation_proposed"], "save_requested": save, "status": result["status"]}
    log_text = json.dumps(log, sort_keys=True)
    metadata.require(len(log_text.encode("utf-8")) <= 4096, "Monitor log limit exceeded")
    print(log_text)
    print("Public advisory/health check requires attention." if attention else "Public advisory/health snapshot completed; coverage is limited.")
    return 1 if attention else 0


def persist(environment):
    selected, save = checked_context(environment)
    metadata.require(save, "Advisory saving was not requested")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    proposal = durable.decode_proposal(environment.get("ADVISORY_PROPOSAL", ""))
    durable.require(isinstance(proposal, dict) and proposal.get("backends") == sorted(selected), "state_proposal_invalid")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store = history.AdvisoryStore(history.AdvisoryStateClient(environment.get("GITHUB_TOKEN"), writer=True), manifest)
    head = store.publish(proposal, environment, now)
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(f"## Public advisory history saved\n\nBranch: `{history.BRANCH}`; commit: `{head}`.\n\nOnly sanitized advisory observations were saved. No incident delivery, vulnerability resolution or compatibility result was established.\n")
    print("Public advisory history saved on the dedicated state branch.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--run", action="store_true")
    modes.add_argument("--persist", action="store_true")
    args = parser.parse_args(argv)
    try:
        return persist(os.environ) if args.persist else run(os.environ)
    except (ValueError, TypeError, OSError, KeyError, subprocess.SubprocessError) as error:
        scope = "inspect the advisory state branch before a new dispatch; a write may have completed" if args.persist else "no remote writes were made"
        print(f"Public advisory/health check stopped ({workflow.refusal_reason(error)}); {scope}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
