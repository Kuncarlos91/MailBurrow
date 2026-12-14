"""One verified all-backend health issue; isolated bounded delivery history.

Issue existence is delivery to GitHub, not proof a person received a notification.
No schedule, review acknowledgement or backend compatibility verdict is supplied.
"""
from __future__ import annotations

import copy
import re

from . import advisories, advisory_history as history, discover, monitor, report, state, validate as metadata

BRANCH = "compatibility-health"
STATE_PATH = "backend-health-state.json"
MESSAGE = "Record verified public compatibility health delivery"
TITLE = "Backend compatibility monitor health"
MARKER = "<!-- mailburrow-compatibility-health:v1 -->"
MAX_DELIVERIES = 64
MAX_BODY = 12 * 1024
ERRORS = {"incident_invalid", "incident_expired", "incident_stale", "incident_issue_conflict", "incident_issue_modified", "incident_scan_incomplete", "incident_read_only", "incident_capacity"}


class IncidentError(ValueError):
    def __init__(self, code):
        metadata.require(code in ERRORS, "Unknown incident error")
        self.code = code
        super().__init__(code)


def require(condition, code="incident_invalid"):
    if not condition:
        raise IncidentError(code)


obj, text, array, nullable = discover._object, discover._text, discover._array, discover._nullable
digest = text(discover.DIGEST_PATTERN)
positive = {"type": "integer", "minimum": 1, "maximum": 2**53 - 1}
count = {"type": "integer", "minimum": 0, "maximum": 2**53 - 1}
backend = {"enum": list(metadata.BACKENDS)}
error = nullable({"enum": sorted(set(discover.ERRORS) | advisories.ERRORS)})
reasons = ["discovery_state_attention", "advisory_source_unavailable", "advisory_review_required", "retained_advisory_review_required", "fixture_advisory_source", "workflow_unavailable"]
discovery_reasons = ["never_polled", "fixture_only", "future_heartbeat", "stale_heartbeat", "source_error", "future_error", "inventory_changed", "future_candidate", "queue_overdue"]
SUMMARY_SCHEMA = obj({
    "reasons": array({"enum": reasons}, len(reasons)),
    "discovery": array(obj({"backend_id": backend, "reasons": array({"enum": discovery_reasons}, len(discovery_reasons)), "pending_reports": count, "overdue_reports": count, "last_error_code": error}), 3, 3),
    "advisories": array(obj({"backend_id": backend, "complete": {"type": "boolean"}, "error_code": error, "listed": count, "retained_review_required": count}), 3, 3),
    "workflows": array(obj({"workflow": {"enum": list(monitor.WORKFLOWS + monitor.LEGACY_WORKFLOWS)}, "state": {"enum": sorted(monitor.WORKFLOW_STATES | {"unavailable"})}, "error_code": error}), len(monitor.LEGACY_WORKFLOWS), len(monitor.WORKFLOWS)),
})
EVENT_SCHEMA = obj({"source_sha": text(discover.SHA_PATTERN), "run_id": text(r"[1-9][0-9]{0,19}"), "checked_at": text(discover.TIME_PATTERN), "fingerprint": digest, "status": {"enum": ["attention_needed", "observed_checks_ok"]}, "summary": SUMMARY_SCHEMA})
STATE_SCHEMA = obj({"schema_version": {"const": 1}, "generation": {"type": "integer", "minimum": 0, "maximum": MAX_DELIVERIES}, "issue_number": nullable(positive), "issue_id": nullable(positive), "deliveries": array(obj({"event": EVENT_SCHEMA, "body_digest": digest}), MAX_DELIVERIES)})


def validate_event(event):
    metadata._bounded(event)
    metadata._validate(event, EVENT_SCHEMA, EVENT_SCHEMA)
    discover._timestamp_value(event["checked_at"])
    summary = event["summary"]
    require(event["status"] == ("attention_needed" if summary["reasons"] else "observed_checks_ok"))
    require(len(set(summary["reasons"])) == len(summary["reasons"]))
    for key in ("discovery", "advisories"):
        require([row["backend_id"] for row in summary[key]] == list(metadata.BACKENDS))
    require([row["workflow"] for row in summary["workflows"]] in (list(monitor.WORKFLOWS), list(monitor.LEGACY_WORKFLOWS)))
    for row in summary["discovery"]:
        require(row["reasons"] == sorted(set(row["reasons"])) and row["overdue_reports"] <= row["pending_reports"])
    for row in summary["advisories"]:
        require(row["complete"] == (row["error_code"] is None) and row["listed"] <= advisories.MAX_ADVISORIES and row["retained_review_required"] <= history.MAX_TRACKED)
    for row in summary["workflows"]:
        require((row["state"] == "unavailable") == (row["error_code"] is not None))
    expected = set()
    if any(row["reasons"] for row in summary["discovery"]): expected.add("discovery_state_attention")
    if any(not row["complete"] for row in summary["advisories"]): expected.add("advisory_source_unavailable")
    if any(row["listed"] for row in summary["advisories"]): expected.add("advisory_review_required")
    if any(row["retained_review_required"] for row in summary["advisories"]): expected.add("retained_advisory_review_required")
    if any(row["state"] != "active" for row in summary["workflows"]): expected.add("workflow_unavailable")
    require(set(summary["reasons"]) == expected)


def initial(_manifest):
    return {"schema_version": 1, "generation": 0, "issue_number": None, "issue_id": None, "deliveries": []}


def encoded(value, manifest):
    metadata.validate_manifest(manifest)
    metadata._bounded(value)
    metadata._validate(value, STATE_SCHEMA, STATE_SCHEMA)
    require(value["generation"] == len(value["deliveries"]))
    require((value["issue_number"] is None) == (not value["deliveries"]) == (value["issue_id"] is None))
    previous = None
    seen = set()
    for row in value["deliveries"]:
        event = row["event"]
        validate_event(event)
        require(previous is None or previous <= event["checked_at"])
        require(row["body_digest"] == discover.digest(render(event)["body"]) and row["body_digest"] not in seen)
        seen.add(row["body_digest"])
        previous = event["checked_at"]
    raw = discover.encoded(value)
    require(len(raw) <= state.MAX_STATE_BYTES, "incident_capacity")
    return raw


class HealthClient(state.StateClient):
    branch, state_path, commit_message = BRANCH, STATE_PATH, MESSAGE


class HealthStore(state.StateStore):
    branch, state_path, commit_message = BRANCH, STATE_PATH, MESSAGE

    def initial(self): return initial(self.manifest)
    def state_bytes(self, value): return encoded(value, self.manifest)


def read_snapshots(stores):
    require(set(stores) == {"discovery", "advisory", "health"})
    return {key: store.read() for key, store in stores.items()}


def event_for(plan, snapshots, manifest):
    history.validate_polls(plan["polls"], list(metadata.BACKENDS), plan["created_at"])
    require([row["backend_id"] for row in plan["polls"]] == list(metadata.BACKENDS) and all(row["origin"] == "github" for row in plan["polls"]))
    metadata._validate(plan["workflows"], SUMMARY_SCHEMA["properties"]["workflows"], SUMMARY_SCHEMA)
    require([row["workflow"] for row in plan["workflows"]] == list(monitor.WORKFLOWS))
    for source in snapshots["advisory"]["state"]["sources"]:
        require(source["last_success"] is None or source["last_success"]["origin"] == "github")
        require(all(item["origin"] == "github" for row in source["advisories"] for item in row["observations"]))
    result = monitor.assessment(snapshots["discovery"], manifest, plan["polls"], plan["workflows"], plan["created_at"], list(metadata.BACKENDS), snapshots["advisory"])
    summary = {
        "reasons": result["reasons"],
        "discovery": [{key: row[key] for key in ("backend_id", "reasons", "pending_reports", "overdue_reports", "last_error_code")} for row in result["discovery"]["sources"]],
        "advisories": [{"backend_id": row["backend_id"], "complete": row["poll_complete"], "error_code": row["error_code"], "listed": len(row["advisories"]), "retained_review_required": change["retained_review_required"]} for row, change in zip(result["advisories"], result["advisory_history"]["changes"])],
        "workflows": result["workflows"],
    }
    # An incident can observe an advisory before the separate history saver runs.
    # Retain its review count in delivery history; disappearance is not review.
    prior = snapshots["health"]["state"]["deliveries"]
    if prior:
        for row, old in zip(summary["advisories"], prior[-1]["event"]["summary"]["advisories"]):
            row["retained_review_required"] = max(row["retained_review_required"], old["retained_review_required"])
    if any(row["retained_review_required"] for row in summary["advisories"]) and "retained_advisory_review_required" not in summary["reasons"]:
        summary["reasons"].append("retained_advisory_review_required")
    event = {"source_sha": plan["source_sha"], "run_id": plan["run_id"], "checked_at": plan["created_at"], "fingerprint": discover.digest({"monitor": result["health_proposal"]["fingerprint"], "summary": summary}), "status": "attention_needed" if summary["reasons"] else "observed_checks_ok", "summary": summary}
    validate_event(event)
    return event


def make_plan(snapshots, manifest, environment, polls, workflows, now):
    plan = {"schema_version": 1, "kind": "public_health_incident", "repository": state.REPOSITORY, "source_sha": environment["GITHUB_SHA"], "run_id": environment["GITHUB_RUN_ID"], "run_attempt": "1", "created_at": now, "manifest_digest": discover.digest(manifest), "bindings": {key: {"head": value["head"], "digest": discover.digest(value["state"])} for key, value in snapshots.items()}, "polls": polls, "workflows": workflows}
    validate_plan(plan, snapshots, manifest, environment, now)
    state.encode_proposal(plan)
    state.encode_proposal({"schema_version": 1, "plan": plan, "issue_number": 2**53 - 1, "issue_id": 2**53 - 1, "body_digest": "sha256:" + "f" * 64, "action": "unchanged"})
    return plan


def validate_plan(plan, snapshots, manifest, environment, now):
    fields = {"schema_version", "kind", "repository", "source_sha", "run_id", "run_attempt", "created_at", "manifest_digest", "bindings", "polls", "workflows"}
    require(isinstance(plan, dict) and set(plan) == fields and type(plan["schema_version"]) is int and plan["schema_version"] == 1 and plan["kind"] == "public_health_incident" and plan["repository"] == state.REPOSITORY)
    state.sha(plan["source_sha"])
    require(plan["source_sha"] == environment["GITHUB_SHA"] and plan["run_id"] == environment["GITHUB_RUN_ID"] and plan["run_attempt"] == environment["GITHUB_RUN_ATTEMPT"] == "1")
    require(isinstance(plan["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", plan["run_id"]))
    age = (discover._timestamp_value(now) - discover._timestamp_value(plan["created_at"])).total_seconds()
    require(0 <= age <= state.MAX_PROPOSAL_AGE_SECONDS, "incident_expired")
    require(plan["manifest_digest"] == discover.digest(manifest) and isinstance(plan["bindings"], dict) and set(plan["bindings"]) == set(snapshots) == {"discovery", "advisory", "health"}, "incident_stale")
    for key, value in snapshots.items():
        binding = plan["bindings"][key]
        require(isinstance(binding, dict) and set(binding) == {"head", "digest"} and binding == {"head": value["head"], "digest": discover.digest(value["state"])}, "incident_stale")
        if binding["head"] is not None: state.sha(binding["head"])
    encoded(snapshots["health"]["state"], manifest)
    event = event_for(plan, snapshots, manifest)
    deliveries = snapshots["health"]["state"]["deliveries"]
    require(not deliveries or deliveries[-1]["event"]["checked_at"] <= event["checked_at"], "incident_stale")
    # Refuse new transitions before touching an issue when the ledger is full.
    require(len(deliveries) < MAX_DELIVERIES or deliveries[-1]["event"]["fingerprint"] == event["fingerprint"], "incident_capacity")
    return event


def render(event):
    validate_event(event)
    feeds = ", ".join(f"[{identifier}](https://github.com/{details[0]}/security/advisories)" for identifier, details in metadata.BACKENDS.items())
    body = (MARKER + "\n\nStatus: **" + event["status"] + "**.\n\n"
            "Scope: published repository advisories, saved discovery state and manual workflow availability for all three backends. Recovery closes this health issue only; it makes no security-review or mail API compatibility verdict. Empty feeds do not prove absence of vulnerabilities. GitHub issue verification does not prove notification arrival.\n\n"
            "Public advisory feeds: " + feeds + ".\n\n"
            "```json\n" + discover.encoded(event).decode("utf-8").rstrip() + "\n```\n\n"
            f"Health report: https://github.com/{state.REPOSITORY}/actions/runs/{event['run_id']}\n")
    require(len(body.encode("utf-8")) <= MAX_BODY)
    return {"title": TITLE, "body": body}


def issue_state(event):
    return "open" if event["status"] == "attention_needed" else "closed"


def inspect_issue(issue):
    require(isinstance(issue, dict) and report.positive(issue.get("number")) and report.positive(issue.get("id")) and "pull_request" not in issue, "incident_issue_conflict")
    number = issue["number"]
    require(issue.get("url") == f"https://api.github.com{state.PREFIX}/issues/{number}" and issue.get("html_url") == f"https://github.com/{state.REPOSITORY}/issues/{number}", "incident_issue_conflict")
    author = issue.get("user")
    require(isinstance(author, dict) and all(type(author.get(key)) is type(value) and author[key] == value for key, value in report.BOT.items()), "incident_issue_conflict")
    body = issue.get("body")
    require(issue.get("locked") is False and isinstance(body, str) and len(body.encode("utf-8")) <= MAX_BODY, "incident_issue_modified")
    match = re.findall(r"```json\n(.*?)\n```", body, re.DOTALL)
    require(len(match) == 1, "incident_issue_modified")
    event = metadata.decode_json(match[0].encode("utf-8"))
    validate_event(event)
    require({"title": issue.get("title"), "body": body} == render(event) and issue.get("state") == issue_state(event), "incident_issue_modified")
    return event


class IssueClient(report.IssueClient):
    def call(self, method, number=None, payload=None, *, page=None):
        # The common reader has no comment, assignment, label or cross-repo route.
        if method == "GET": return super().call(method, number, payload, page=page)
        require(self.writer, "incident_read_only")
        require(page is None and ((method == "POST" and number is None) or (method == "PATCH" and report.positive(number))))
        expected = {"title", "body"} if method == "POST" else {"title", "body", "state"}
        require(isinstance(payload, dict) and set(payload) == expected and payload.get("title") == TITLE and isinstance(payload.get("body"), str) and 0 < len(payload["body"].encode("utf-8")) <= MAX_BODY)
        if method == "PATCH": require(payload["state"] in {"open", "closed"})
        return self._request(method, state.PREFIX + "/issues" + ("/" + str(number) if number is not None else ""), payload)


def find_issue(client, ledger):
    matches, seen = [], set()
    for page in range(1, report.MAX_ISSUE_PAGES + 1):
        rows = client.call("GET", page=page)
        require(isinstance(rows, list) and len(rows) <= 100, "incident_scan_incomplete")
        for row in rows:
            require(isinstance(row, dict) and report.positive(row.get("number")) and row["number"] not in seen, "incident_scan_incomplete")
            seen.add(row["number"])
            body = row.get("body")
            require(body is None or isinstance(body, str), "incident_scan_incomplete")
            if row.get("title") == TITLE or (body and MARKER in body):
                inspect_issue(row)
                matches.append(row)
        if len(rows) < 100: break
    else: raise IncidentError("incident_scan_incomplete")
    require(len(matches) <= 1, "incident_issue_conflict")
    expected = ledger["issue_number"]
    require(expected is None or (len(matches) == 1 and matches[0]["number"] == expected and matches[0]["id"] == ledger["issue_id"]), "incident_issue_conflict")
    if not matches: return None
    issue = client.call("GET", matches[0]["number"])
    require(isinstance(issue, dict) and issue.get("number") == matches[0]["number"] and issue.get("id") == matches[0]["id"], "incident_issue_conflict")
    inspect_issue(issue)
    return issue


def checked(plan, stores, manifest, environment, now):
    snapshots = read_snapshots(stores)
    event = validate_plan(plan, snapshots, manifest, environment, now)
    require(all(store.head("main") == plan["source_sha"] for store in stores.values()), "incident_stale")
    return snapshots, event


def publish(plan, stores, client, environment, now):
    require(client.writer, "incident_read_only")
    manifest = stores["health"].manifest
    snapshots, event = checked(plan, stores, manifest, environment, now)
    issue = find_issue(client, snapshots["health"]["state"])
    # Shared non-cancelling concurrency plus immediate state/source rechecks.
    # GitHub issues have no atomic CAS; external edits can still race this check.
    checked(plan, stores, manifest, environment, now)
    if issue is None and event["status"] == "observed_checks_ok":
        return {"schema_version": 1, "plan": plan, "issue_number": None, "issue_id": None, "body_digest": None, "action": "none"}
    if issue is None:
        issue = client.call("POST", payload=render(event))
        action = "created"
    else:
        old = inspect_issue(issue)
        require(old["checked_at"] <= event["checked_at"], "incident_stale")
        # An unacknowledged issue can be ahead of the ledger after interruption.
        # Refuse to erase review attention observed only in that issue.
        require(all(previous["retained_review_required"] <= current["retained_review_required"] for previous, current in zip(old["summary"]["advisories"], event["summary"]["advisories"])), "incident_issue_conflict")
        if old["fingerprint"] == event["fingerprint"]:
            require(old["summary"] == event["summary"] and old["status"] == event["status"], "incident_issue_modified")
            action = "unchanged"
        else:
            issue = client.call("PATCH", issue["number"], {**render(event), "state": issue_state(event)})
            action = "updated"
    require(isinstance(issue, dict) and report.positive(issue.get("number")) and report.positive(issue.get("id")))
    verified = client.call("GET", issue["number"])
    require(isinstance(verified, dict) and verified.get("number") == issue["number"] and verified.get("id") == issue["id"], "incident_issue_conflict")
    observed = inspect_issue(verified)
    require(observed["fingerprint"] == event["fingerprint"] and observed["summary"] == event["summary"] and observed["status"] == event["status"], "incident_issue_modified")
    return {"schema_version": 1, "plan": plan, "issue_number": verified["number"], "issue_id": verified["id"], "body_digest": discover.digest(verified["body"]), "action": action}


def acknowledge(receipt, stores, client, environment, now):
    store = stores["health"]
    require(store.client.writer and not client.writer, "incident_read_only")
    require(isinstance(receipt, dict) and set(receipt) == {"schema_version", "plan", "issue_number", "issue_id", "body_digest", "action"} and type(receipt["schema_version"]) is int and receipt["schema_version"] == 1)
    require(receipt["action"] in {"none", "created", "updated", "unchanged"})
    snapshots, event = checked(receipt["plan"], stores, store.manifest, environment, now)
    before = snapshots["health"]
    if receipt["action"] == "none":
        require(receipt["issue_number"] is None and receipt["issue_id"] is None and receipt["body_digest"] is None and before["state"]["issue_number"] is None and event["status"] == "observed_checks_ok")
        require(find_issue(client, before["state"]) is None, "incident_issue_conflict")
        return before["head"]
    require(report.positive(receipt["issue_number"]) and report.positive(receipt["issue_id"]))
    issue = find_issue(client, before["state"])
    require(issue is not None and issue["number"] == receipt["issue_number"] and issue["id"] == receipt["issue_id"], "incident_issue_conflict")
    observed = inspect_issue(issue)
    require(observed["checked_at"] <= event["checked_at"] and observed["fingerprint"] == event["fingerprint"] and observed["summary"] == event["summary"] and observed["status"] == event["status"] and discover.digest(issue["body"]) == receipt["body_digest"], "incident_issue_modified")
    deliveries = before["state"]["deliveries"]
    if deliveries and deliveries[-1]["body_digest"] == receipt["body_digest"]:
        return before["head"]
    require(len(deliveries) < MAX_DELIVERIES, "incident_capacity")
    after = copy.deepcopy(before["state"])
    after["generation"] += 1
    after["issue_number"], after["issue_id"] = issue["number"], issue["id"]
    after["deliveries"].append({"event": observed, "body_digest": receipt["body_digest"]})
    encoded(after, store.manifest)
    checked(receipt["plan"], stores, store.manifest, environment, now)
    return store._commit(before, after, receipt["plan"]["source_sha"])
