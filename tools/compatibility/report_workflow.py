"""Guarded manual preview, single-issue publication and separate acknowledgement."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import report, state as durable, validate as metadata, workflow
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import report, state as durable, validate as metadata, workflow

WORKFLOW_NAME = "backend-compatibility-report.yml"


def expected_workflow():
    def steps(mode, env):
        return [
            {"name": "Check out run source", "uses": workflow.CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
            {"name": "Validate compatibility workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
            {"name": "Run guarded reporting stage", "id": "report", "env": {"GITHUB_TOKEN": "${{ github.token }}", **env}, "run": "python3 tools/compatibility/report_workflow.py --" + mode},
        ]
    opted_in = "${{ " + workflow.GUARD + " && inputs.publish == true }}"
    return {
        "name": "Backend compatibility report",
        "on": {"workflow_dispatch": {"inputs": {
            "backend": {"description": "One saved backend to report", "required": True, "type": "choice", "default": "bichon", "options": list(metadata.BACKENDS)},
            "release_id": {"description": "Exact numeric upstream release ID from saved public state", "required": True, "type": "string"},
            "publish": {"description": "Publish or recover this one managed issue and acknowledge verified delivery", "required": True, "type": "boolean", "default": False},
        }}},
        "permissions": {"contents": "read"},
        "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False},
        "jobs": {
            "preview": {"if": "${{ " + workflow.GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 2,
                "permissions": {"contents": "read"}, "outputs": {"plan": "${{ steps.report.outputs.plan }}"}, "steps": steps("preview", {})},
            "report": {"needs": "preview", "if": opted_in, "runs-on": "ubuntu-24.04", "timeout-minutes": 3,
                "permissions": {"contents": "read", "issues": "write"}, "outputs": {"receipt": "${{ steps.report.outputs.receipt }}"},
                "steps": steps("publish", {"REPORT_PLAN": "${{ needs.preview.outputs.plan }}"})},
            "acknowledge": {"needs": ["preview", "report"], "if": opted_in, "runs-on": "ubuntu-24.04", "timeout-minutes": 2,
                "permissions": {"contents": "write", "issues": "read"},
                "steps": steps("acknowledge", {"REPORT_PLAN": "${{ needs.preview.outputs.plan }}", "REPORT_RECEIPT": "${{ needs.report.outputs.receipt }}"})},
        },
    }


def checked_context(environment):
    workflow.check_policy()
    event = metadata.load_json(environment["GITHUB_EVENT_PATH"])
    from compatibility.entrypoints import monitor_event
    if 'operation' in event.get('inputs', {}):
        event = monitor_event(event, 'release')
    metadata.require(isinstance(event, dict) and isinstance(event.get("inputs"), dict), "Invalid reporting event")
    inputs = event["inputs"]
    metadata.require(set(inputs) == {"backend", "release_id", "publish"}, "Unexpected reporting inputs")
    backend = inputs["backend"]
    metadata.require(isinstance(backend, str) and backend in metadata.BACKENDS, "Unknown reporting backend")
    release_id = inputs["release_id"]
    metadata.require(isinstance(release_id, str) and re.fullmatch(r"[1-9][0-9]{0,15}", release_id) and report.positive(int(release_id)), "Invalid reporting release identifier")
    opted = inputs["publish"]
    metadata.require(type(opted) is bool or (isinstance(opted, str) and opted in {"true", "false"}), "Invalid reporting publication choice")
    context_event = copy.deepcopy(event)
    context_event["inputs"] = {"backend": backend, "persist_state": False}
    workflow.authorize(environment, context_event)
    checkout = subprocess.run(["git", "rev-parse", "HEAD"], cwd=metadata.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    metadata.require(checkout == environment["GITHUB_SHA"], "Workflow checkout differs from run source")
    return backend, int(release_id), opted is True or opted == "true"


def run(environment, mode):
    backend, release_id, opted_in = checked_context(environment)
    metadata.require(mode == "preview" or opted_in, "Reporting publication was not requested")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    store = durable.StateStore(durable.StateClient(environment.get("GITHUB_TOKEN"), writer=mode == "acknowledge"), manifest)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if mode == "preview":
        snapshot = store.read()
        report.require(store.head("main") == environment["GITHUB_SHA"], "report_stale")
        plan = report.make_plan(snapshot, manifest, environment, backend, release_id, now)
        value = report.validate_plan(plan, snapshot, manifest, environment, now)
        document = report.render(value, manifest, plan["source_sha"], plan["run_id"])
        output(environment, "plan", plan)
        summary = "## Single-candidate report preview\n\n" + document["title"] + "\n\n" + document["body"]
        summary += "\nPreview wrote no issue or state. Publication requires an explicit owner choice.\n"
    else:
        plan = report.decode(environment.get("REPORT_PLAN", ""))
        report.require(isinstance(plan, dict) and plan.get("backend_id") == backend and plan.get("release_id") == release_id)
        client = report.IssueClient(environment.get("GITHUB_TOKEN"), writer=mode == "publish")
        if mode == "publish":
            receipt = report.publish(plan, store, client, environment, now)
            output(environment, "receipt", receipt)
            summary = f"## Single-candidate report verified\n\nIssue: https://github.com/{durable.REPOSITORY}/issues/{receipt['issue_number']}\n\nDelivery verified; durable acknowledgement is a separate stage. No compatibility result was established.\n"
        else:
            receipt = report.decode(environment.get("REPORT_RECEIPT", ""))
            report.require(isinstance(receipt, dict) and receipt.get("plan") == plan)
            head = report.acknowledge(receipt, store, client, environment, now)
            summary = f"## Single-candidate delivery acknowledged\n\nState commit: `{head}`. Only the selected reporting binding and state generation may change. No mail API or adapter compatibility was established.\n"
    metadata.require(len(summary.encode("utf-8")) <= 8192, "Reporting summary limit exceeded")
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(summary)
    print("Public compatibility reporting stage completed.")
    return 0


def output(environment, name, value):
    with Path(environment["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(name + "=" + report.encode(value) + "\n")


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
        reason = error.code if isinstance(error, report.ReportError) else workflow.refusal_reason(error)
        scope = "Preview made no remote writes" if mode == "preview" else "Inspect the managed issue and state before a new dispatch; a remote write may have completed"
        print(f"Compatibility reporting stopped ({reason}). {scope}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
