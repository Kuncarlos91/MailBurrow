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
    from . import discover, health, validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import discover, health, validate as metadata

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
        "name": "Backend compatibility discovery (dry run)",
        "on": {"workflow_dispatch": {"inputs": {"backend": {"description": "Public backend release repository to inspect", "required": True, "type": "choice", "default": "bichon", "options": list(metadata.BACKENDS)}}}},
        "permissions": {"contents": "read"},
        "concurrency": {"group": "backend-compatibility-dry-run", "cancel-in-progress": False},
        "jobs": {"discovery": {"if": "${{ " + GUARD + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 5,
            "steps": [
                {"name": "Check out run source", "uses": CHECKOUT, "with": {"persist-credentials": False, "ref": "${{ github.sha }}", "fetch-depth": 1}},
                {"name": "Validate discovery workflow policy", "run": "python3 tools/compatibility/workflow.py --check-policy"},
                {"name": "Read public releases and summarize dry run", "env": {"GITHUB_TOKEN": "${{ github.token }}"}, "run": "python3 tools/compatibility/workflow.py --run"},
            ]}},
    }


def check_policy(root=metadata.ROOT):
    directory = Path(root) / ".github/workflows"
    files = list(directory.glob("backend-compatibility-*"))
    metadata.require({path.name for path in files} == {WORKFLOW_NAME}, "Unreviewed compatibility workflow")
    actual = metadata.load_json(directory / WORKFLOW_NAME)
    # Canonical comparison also refuses type coercions, extra fields, different
    # shell commands, caching, publishing, secrets, schedules and larger runners.
    metadata.require(discover.digest(actual) == discover.digest(expected_workflow()), "Compatibility workflow policy changed")


def authorize(environment, event):
    metadata.require(all(environment.get(key) == value for key, value in CONTEXT.items()), "Untrusted discovery workflow context")
    metadata.require(isinstance(event, dict), "Invalid workflow event")
    repository = event.get("repository")
    sender = event.get("sender")
    metadata.require(isinstance(repository, dict) and isinstance(sender, dict), "Invalid workflow event")
    metadata.require(type(repository.get("id")) is int and str(repository["id"]) == REPOSITORY_ID and repository.get("private") is False and repository.get("full_name") == CONTEXT["GITHUB_REPOSITORY"], "Discovery requires the public source repository")
    owner = repository.get("owner")
    metadata.require(isinstance(owner, dict) and type(owner.get("id")) is int and str(owner["id"]) == OWNER_ID, "Wrong repository owner")
    metadata.require(type(sender.get("id")) is int and str(sender["id"]) == OWNER_ID, "Wrong workflow sender")
    inputs = event.get("inputs")
    metadata.require(isinstance(inputs, dict) and set(inputs) == {"backend"}, "Unexpected workflow inputs")
    backend = inputs["backend"]
    metadata.require(isinstance(backend, str) and backend in metadata.BACKENDS, "Unknown workflow backend")
    sha = environment.get("GITHUB_SHA", "")
    metadata.require(isinstance(sha, str) and re.fullmatch(discover.SHA_PATTERN, sha) is not None, "Invalid workflow source SHA")
    return backend


def run(environment):
    check_policy()
    event = metadata.load_json(environment["GITHUB_EVENT_PATH"])
    backend = authorize(environment, event)
    checkout = subprocess.run(["git", "rev-parse", "HEAD"], cwd=metadata.ROOT, check=True, capture_output=True, text=True).stdout.strip()
    metadata.require(checkout == environment["GITHUB_SHA"], "Workflow checkout differs from run source")
    manifest = metadata.load_json(metadata.ROOT / "config/backend-compatibility.json")
    state = metadata.load_json(metadata.ROOT / "config/backend-discovery-state.json")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    next_state = discover.poll(manifest, state, discover.GitHubSource(environment.get("GITHUB_TOKEN")), now, [backend])
    assessment = health.assess(next_state, manifest, now, [backend])
    row = next(source for source in next_state["sources"] if source["backend_id"] == backend)
    pending = sum(item["issue_key"].startswith(backend + ":") for item in discover.proposals(next_state, manifest))
    failed = row["last_error"] is not None
    attention = assessment["status"] == "attention_needed"
    # Only fixed labels, validated enum identifiers, counts and error codes can
    # reach the public summary; never tags, release prose, raw API data or tokens.
    summary = ("## Backend discovery dry run\n\n"
               f"Backend: `{backend}`\n\n"
               f"Candidates: {len(row['candidates'])}; pending issue proposals: {pending}.\n\n"
               f"Poll: {'failed' if failed else 'completed'}; state assessment: `{assessment['status']}`.\n\n"
               f"Error code: `{row['last_error']['code'] if failed else 'none'}`.\n\n"
               "Scope: selected-source discovery state only.\n\n"
               "No state or issues were written. No backend compatibility result was established.\n")
    metadata.require(len(summary.encode("utf-8")) <= 4096, "Workflow summary limit exceeded")
    with Path(environment["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(summary)
    print("Public release discovery dry run requires attention." if attention else "Public release discovery dry run completed.")
    return 1 if attention else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-policy", action="store_true")
    modes.add_argument("--run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check_policy:
            check_policy()
            print("Compatibility workflow policy passed.")
            return 0
        return run(os.environ)
    except (metadata.ValidationError, discover.DiscoveryError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f"Compatibility workflow refused ({refusal_reason(error)}); no remote writes were made.", file=sys.stderr)
        return 1


def refusal_reason(error):
    """A fixed reason: discovery error codes, the validator's fixed diagnostics, or only an error class."""
    if isinstance(error, discover.DiscoveryError):
        return error.code
    message = str(error) if isinstance(error, metadata.ValidationError) else ""
    if re.fullmatch(r"[A-Z][A-Za-z ,'-]{0,99}", message):
        return message
    return type(error).__name__


if __name__ == "__main__":
    raise SystemExit(main())
