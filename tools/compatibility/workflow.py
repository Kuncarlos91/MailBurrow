"""Constrain the manual public discovery workflow and its sanitized output."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import discover, health, state as durable, validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import discover, health, state as durable, validate as metadata

WORKFLOW_NAME = "backend-compatibility-dry-run.yml"
OWNER_ID = "42720570"
REPOSITORY_ID = "1451770492"
OWNER = "Kuncarlos91"
CHECKOUT = "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803"
CONTEXT = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": "Kuncarlos91/MailBurrow", "GITHUB_REPOSITORY_ID": REPOSITORY_ID, "GITHUB_REPOSITORY_OWNER_ID": OWNER_ID, "GITHUB_ACTOR_ID": OWNER_ID, "GITHUB_TRIGGERING_ACTOR": OWNER, "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1"}
GUARD = " && ".join(["github.event_name == 'workflow_dispatch'", "github.repository_id == '1451770492'", "github.repository_owner_id == '42720570'", "github.actor_id == '42720570'", "github.triggering_actor == 'Kuncarlos91'", "github.ref == 'refs/heads/main'", "github.run_attempt == '1'", "github.event.repository.private == false"])


def expected_workflow():
    """A closed reviewed policy, stored as JSON (also valid YAML)."""
    return {
        "name": "Backend compatibility discovery",
        "on": {"workflow_dispatch": {"inputs": {
            "backend": {"description": "Public backend release repositories to inspect", "required": True, "type": "choice", "default": "all", "options": ["all", *metadata.BACKENDS]},
            "persist_state": {"description": "Save validated public discovery history on the dedicated state branch", "required": True, "type": "boolean", "default": False},
        }}},
        "permissions": {"contents": "read"},
        "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False},
        "jobs": {"discovery": {"if": "${{ " + GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 5,
            "permissions": {"contents": "read"},
            "outputs": {"state_proposal": "${{ steps.read.outputs.state_proposal }}"},
            "steps": [
                {"name": "Check out run source", "uses": CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                {"name": "Validate discovery workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                {"name": "Read public releases and summarize discovery", "id": "read", "env": {"GITHUB_TOKEN": "${{ github.token }}"}, "run": "python3 tools/compatibility/workflow.py --run"},
            ]},
            "persist": {"needs": "discovery", "if": "${{ always() && (" + GUARD + ") && inputs.persist_state == true && (needs.discovery.result == 'success' || (needs.discovery.result == 'failure' && needs.discovery.outputs.state_proposal != '')) }}",
                "runs-on": "ubuntu-24.04", "timeout-minutes": 2, "permissions": {"contents": "write"},
                "steps": [
                    {"name": "Check out run source", "uses": CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                    {"name": "Validate discovery workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                    {"name": "Persist validated public state", "env": {"GITHUB_TOKEN": "${{ github.token }}", "STATE_PROPOSAL": "${{ needs.discovery.outputs.state_proposal }}"}, "run": "python3 tools/compatibility/workflow.py --publish"},
                ]},
        },
    }


def check_policy(root=metadata.ROOT):
    if __package__:
        from . import bichon_workflow, incident_workflow, mail_archiver_workflow, open_archiver_workflow, monitor, report_workflow
    else:
        from compatibility import bichon_workflow, incident_workflow, mail_archiver_workflow, open_archiver_workflow, monitor, report_workflow
    from compatibility import cycle
    directory = Path(root) / ".github/workflows"
    files = list(directory.glob("backend-compatibility-*"))
    expected = {WORKFLOW_NAME: expected_workflow(), report_workflow.WORKFLOW_NAME: report_workflow.expected_workflow(), monitor.WORKFLOW_NAME: monitor.expected_workflow(), incident_workflow.WORKFLOW_NAME: incident_workflow.expected_workflow()}
    expected[cycle.NAME] = cycle.expected_workflow()
    expected[bichon_workflow.WORKFLOW_NAME] = bichon_workflow.expected_workflow()
    expected[mail_archiver_workflow.WORKFLOW_NAME] = mail_archiver_workflow.expected_workflow()
    expected[open_archiver_workflow.WORKFLOW_NAME] = open_archiver_workflow.expected_workflow()
    metadata.require({path.name for path in files} == set(expected), "Unreviewed compatibility workflow")
    # Canonical comparison refuses type coercions, extra fields and unreviewed
    # commands, permissions, storage, secrets, triggers or runner changes.
    for name, policy in expected.items():
        actual = metadata.load_json(directory / name)
        metadata.require(discover.digest(actual) == discover.digest(policy), "Compatibility workflow policy changed")


def authorize_context(environment, event):
    metadata.require(all(environment.get(key) == value for key, value in CONTEXT.items()), "Untrusted discovery workflow context")
    metadata.require(isinstance(event, dict), "Invalid workflow event")
    repository = event.get("repository")
    sender = event.get("sender")
    metadata.require(isinstance(repository, dict) and isinstance(sender, dict), "Invalid workflow event")
    metadata.require(type(repository.get("id")) is int and str(repository["id"]) == REPOSITORY_ID and repository.get("private") is False and repository.get("full_name") == CONTEXT["GITHUB_REPOSITORY"], "Discovery requires the public source repository")
    owner = repository.get("owner")
    metadata.require(isinstance(owner, dict) and type(owner.get("id")) is int and str(owner["id"]) == OWNER_ID, "Wrong repository owner")
    metadata.require(type(sender.get("id")) is int and str(sender["id"]) == OWNER_ID, "Wrong workflow sender")
    sha = environment.get("GITHUB_SHA", "")
    metadata.require(isinstance(sha, str) and re.fullmatch(discover.SHA_PATTERN, sha) is not None, "Invalid workflow source SHA")


def authorize(environment, event):
    authorize_context(environment, event)
    inputs = event.get("inputs")
    metadata.require(isinstance(inputs, dict) and "backend" in inputs and set(inputs) <= {"backend", "persist_state"}, "Unexpected workflow inputs")
    backend = inputs["backend"]
    metadata.require(isinstance(backend, str) and backend in {"all", *metadata.BACKENDS}, "Unknown workflow backend")
    persistence_requested(event)
    return backend


def persistence_requested(event):
    value = event["inputs"].get("persist_state", False)
    metadata.require(type(value) is bool or (isinstance(value, str) and value in {"true", "false"}), "Invalid persistence choice")
    return value is True or value == "true"


def selected_backends(choice):
    return list(metadata.BACKENDS) if choice == "all" else [choice]


def checked_context(environment):
    check_policy()
    event = metadata.load_json(environment["GITHUB_EVENT_PATH"])
    backend = authorize(environment, event)
    checkout = subprocess.run(["git", "rev-parse", "HEAD"], cwd=metadata.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    metadata.require(checkout == environment["GITHUB_SHA"], "Workflow checkout differs from run source")
    return event, selected_backends(backend)


def run(environment):
    event, backends = checked_context(environment)
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    store = durable.StateStore(durable.StateClient(environment.get("GITHUB_TOKEN")), manifest)
    snapshot = store.read()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    next_state = discover.poll(manifest, snapshot["state"], discover.GitHubSource(environment.get("GITHUB_TOKEN")), now, backends)
    assessment = health.assess(next_state, manifest, now, backends)
    if persistence_requested(event):
        proposal = durable.make_proposal(snapshot, next_state, manifest, environment, backends, now)
        payload = durable.encode_proposal(proposal)
        with Path(environment["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            stream.write("state_proposal=" + payload + "\n")
    attention = assessment["status"] == "attention_needed"
    # Only fixed labels, validated enum identifiers, counts and error codes can
    # reach the public summary; never tags, release prose, raw API data or tokens.
    summary = "## Backend release discovery\n\n"
    counts = {row["backend_id"]: row for row in assessment["sources"]}
    for row in next_state["sources"]:
        backend = row["backend_id"]
        if backend in backends:
            pending = counts[backend]["pending_reports"]
            historical = counts[backend]["historical_observations"]
            summary += f"Backend: `{backend}`; Candidates: {len(row['candidates'])}; historical observations: {historical}; pending issue proposals: {pending}. Error code: `{row['last_error']['code'] if row['last_error'] else 'none'}`.\n\n"
    summary += (f"State assessment: `{assessment['status']}`. Scope: selected-source discovery state only.\n\n"
                "The read job wrote no remote state or issues. No backend compatibility result was established.\n")
    if persistence_requested(event):
        summary += "An explicit state-saving request was passed to the separate guarded writer.\n"
    metadata.require(len(summary.encode("utf-8")) <= 4096, "Workflow summary limit exceeded")
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(summary)
    print("Public release discovery dry run requires attention." if attention else "Public release discovery dry run completed.")
    return 1 if attention else 0


def publish(environment):
    event, backends = checked_context(environment)
    metadata.require(persistence_requested(event), "State saving was not requested")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    proposal = durable.decode_proposal(environment.get("STATE_PROPOSAL", ""))
    metadata.require(isinstance(proposal, dict) and proposal.get("backends") == sorted(backends), "Proposal backend selection differs")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store = durable.StateStore(durable.StateClient(environment.get("GITHUB_TOKEN"), writer=True), manifest)
    identity = store.publish(proposal, environment, now)
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(f"## Public discovery state saved\n\nBranch: `{durable.BRANCH}`; commit: `{identity}`.\n\nOnly sanitized discovery history was committed. No issues or app releases were published.\n")
    print("Public discovery state saved on the dedicated state branch.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-policy", action="store_true")
    modes.add_argument("--run", action="store_true")
    modes.add_argument("--publish", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check_policy:
            check_policy()
            print("Compatibility workflow policy passed.")
            return 0
        return publish(os.environ) if args.publish else run(os.environ)
    except (metadata.ValidationError, discover.DiscoveryError, durable.StateError, OSError, KeyError, subprocess.SubprocessError) as error:
        if args.publish:
            print(f"State publication stopped ({refusal_reason(error)}); inspect the state branch before a new dispatch.", file=sys.stderr)
        else:
            print(f"Compatibility workflow refused ({refusal_reason(error)}); no remote writes were made.", file=sys.stderr)
        return 1


def refusal_reason(error):
    """A fixed reason: discovery error codes, the validator's fixed diagnostics, or only an error class."""
    if isinstance(error, (discover.DiscoveryError, durable.StateError)):
        return error.code
    message = str(error) if isinstance(error, metadata.ValidationError) else ""
    if re.fullmatch(r"[A-Z][A-Za-z ,'-]{0,99}", message):
        return message
    return type(error).__name__


if __name__ == "__main__":
    raise SystemExit(main())
