"""Owner/main-only all-source health preview and opt-in verified incident delivery."""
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
    from . import advisories, advisory_history as history, incidents, monitor, state, validate as metadata, workflow
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import advisories, advisory_history as history, incidents, monitor, state, validate as metadata, workflow

WORKFLOW_NAME = "backend-compatibility-incidents.yml"


def expected_workflow():
    def steps(mode, env):
        return [
            {"name": "Check out run source", "uses": workflow.CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
            {"name": "Validate compatibility workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
            {"name": "Run guarded health incident stage", "id": "incident", "env": {"GITHUB_TOKEN": "${{ github.token }}", **env}, "run": "python3 tools/compatibility/incident_workflow.py --" + mode},
        ]
    guard = "(" + workflow.GUARD + ") && inputs.publish == true"
    return {"name": "Backend compatibility incidents", "on": {"workflow_dispatch": {"inputs": {
        "publish": {"description": "Publish or recover the all-backend health issue and verify GitHub delivery", "required": True, "type": "boolean", "default": False},
    }}}, "permissions": {"contents": "read"}, "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False}, "jobs": {
        "preview": {"if": "${{ " + workflow.GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 5,
            "permissions": {"contents": "read", "actions": "read"}, "outputs": {"plan": "${{ steps.incident.outputs.plan }}"}, "steps": steps("preview", {})},
        "publish": {"needs": "preview", "if": "${{ always() && " + guard + " && (needs.preview.result == 'success' || (needs.preview.result == 'failure' && needs.preview.outputs.plan != '')) }}",
            "runs-on": "ubuntu-24.04", "timeout-minutes": 3, "permissions": {"contents": "read", "issues": "write"}, "outputs": {"receipt": "${{ steps.incident.outputs.receipt }}"},
            "steps": steps("publish", {"INCIDENT_PLAN": "${{ needs.preview.outputs.plan }}"})},
        "acknowledge": {"needs": ["preview", "publish"], "if": "${{ always() && " + guard + " && needs.publish.result == 'success' }}",
            "runs-on": "ubuntu-24.04", "timeout-minutes": 2, "permissions": {"contents": "write", "issues": "read"},
            "steps": steps("acknowledge", {"INCIDENT_PLAN": "${{ needs.preview.outputs.plan }}", "INCIDENT_RECEIPT": "${{ needs.publish.outputs.receipt }}"})},
    }}


def checked_context(environment):
    workflow.check_policy()
    event = metadata.load_json(environment["GITHUB_EVENT_PATH"])
    from compatibility.entrypoints import monitor_event
    if 'operation' in event.get('inputs', {}):
        event = monitor_event(event, 'incidents')
    metadata.require(isinstance(event, dict) and isinstance(event.get("inputs"), dict) and set(event["inputs"]) == {"publish"}, "Unexpected incident inputs")
    value = event["inputs"]["publish"]
    metadata.require(type(value) is bool or (isinstance(value, str) and value in {"true", "false"}), "Invalid incident publication choice")
    context = copy.deepcopy(event)
    context["inputs"] = {"backend": "all"}
    workflow.authorize(environment, context)
    checkout = subprocess.run(["git", "rev-parse", "HEAD"], cwd=metadata.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    metadata.require(checkout == environment["GITHUB_SHA"], "Workflow checkout differs from run source")
    return value is True or value == "true"


def output(environment, name, value):
    with Path(environment["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(name + "=" + state.encode_proposal(value) + "\n")


def run(environment, mode):
    opted = checked_context(environment)
    metadata.require(mode in {"preview", "publish", "acknowledge"} and (mode == "preview" or opted), "Incident publication was not requested")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    token = environment.get("GITHUB_TOKEN")
    stores = {"discovery": state.StateStore(state.StateClient(token), manifest), "advisory": history.AdvisoryStore(history.AdvisoryStateClient(token), manifest), "health": incidents.HealthStore(incidents.HealthClient(token, writer=mode == "acknowledge"), manifest)}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    attention = False
    if mode == "preview":
        snapshots = incidents.read_snapshots(stores)
        metadata.require(stores["health"].head("main") == environment["GITHUB_SHA"], "Incident source changed")
        polls = advisories.poll(manifest, advisories.GitHubAdvisories(token), now, list(metadata.BACKENDS))
        workflows = monitor.WorkflowSource(token).inspect()
        plan = incidents.make_plan(snapshots, manifest, environment, polls, workflows, now)
        event = incidents.validate_plan(plan, snapshots, manifest, environment, now)
        if opted: output(environment, "plan", plan)
        attention = event["status"] == "attention_needed"
        summary = "## All-backend health incident preview\n\n" + incidents.render(event)["body"]
        summary += "\nPreview made no remote writes. Publishing defaults off and requires an explicit owner choice. Advisory/discovery history is read only; GitHub delivery and durable acknowledgement use separate jobs. This preview does not assess scheduling.\n"
        log = {"backends": list(metadata.BACKENDS), "status": event["status"], "fingerprint": event["fingerprint"], "publish_requested": opted, "health_generation": snapshots["health"]["state"]["generation"]}
        print(json.dumps(log, sort_keys=True))
    else:
        plan = state.decode_proposal(environment.get("INCIDENT_PLAN", ""))
        client = incidents.IssueClient(token, writer=mode == "publish")
        if mode == "publish":
            receipt = incidents.publish(plan, stores, client, environment, now)
            output(environment, "receipt", receipt)
            summary = f"## Health issue independently verified\n\nAction: `{receipt['action']}`; issue: `{receipt['issue_number']}`. Durable delivery acknowledgement is separate; notification arrival is unverified.\n"
        else:
            receipt = state.decode_proposal(environment.get("INCIDENT_RECEIPT", ""))
            incidents.require(isinstance(receipt, dict) and receipt.get("plan") == plan)
            head = incidents.acknowledge(receipt, stores, client, environment, now)
            summary = f"## GitHub health delivery acknowledged\n\nHealth data commit: `{head}`. An unchanged delivery makes no commit. Discovery/advisory history and compatibility claims are unchanged; notification arrival is unverified.\n"
        print("Public health incident stage completed.")
    metadata.require(len(summary.encode("utf-8")) <= 16 * 1024, "Incident summary limit exceeded")
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(summary)
    return 1 if attention else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("preview", "publish", "acknowledge"):
        modes.add_argument("--" + mode, action="store_true")
    args = parser.parse_args(argv)
    mode = "preview" if args.preview else "publish" if args.publish else "acknowledge"
    try:
        return run(os.environ, mode)
    except (ValueError, TypeError, OSError, KeyError, subprocess.SubprocessError) as error:
        reason = error.code if isinstance(error, incidents.IncidentError) else workflow.refusal_reason(error)
        scope = "Preview made no remote writes" if mode == "preview" else "Inspect the health issue and data branch before a new owner dispatch; a remote write may have completed"
        print(f"Health incident stage stopped ({reason}). {scope}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
