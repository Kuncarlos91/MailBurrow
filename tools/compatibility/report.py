"""One explicitly selected public candidate, a managed issue and verified receipt.

No standalone CLI or automatic publication. The owner-operated workflow supplies
the context; issue and state writes use separate jobs/tokens. All data is public.
"""
from __future__ import annotations

import base64
import binascii
import copy
import re

from . import discover, state as durable, validate as metadata

# Preserve the exact previously acknowledged public report without allowing
# arbitrary template downgrades or rewriting it on an unchanged observation.
LEGACY_BODY_DIGEST = "sha256:2eab6d341ffaab2acb77ae695ad597e1d53de9116b244365b9691a8c45e316cb"
LEGACY_SCOPE = "Mail API contracts and Dart adapters have not been tested for this candidate."
DISCOVERY_SCOPE = "This discovery check does not test mail API contracts or Dart adapters."

MAX_TRANSFER = 16 * 1024
MAX_ISSUE_PAGES = 20
BOT = {"id": 41898282, "login": "github-actions[bot]", "type": "Bot"}
ERRORS = {"report_historical", "report_invalid", "report_expired", "report_stale", "report_source_unhealthy", "report_issue_conflict", "report_issue_modified", "report_issue_closed", "report_scan_incomplete", "report_read_only"}


class ReportError(ValueError):
    def __init__(self, code):
        metadata.require(code in ERRORS, "Unknown report error")
        self.code = code
        super().__init__(code)


def require(condition, code="report_invalid"):
    if not condition:
        raise ReportError(code)


def positive(value):
    return type(value) is int and 1 <= value <= 2**53 - 1


def encode(value):
    payload = base64.b64encode(discover.encoded(value)).decode("ascii")
    require(len(payload) <= MAX_TRANSFER)
    return payload


def decode(payload):
    require(isinstance(payload, str) and 0 < len(payload) <= MAX_TRANSFER)
    try:
        return metadata.decode_json(base64.b64decode(payload, validate=True))
    except (ValueError, binascii.Error):
        raise ReportError("report_invalid") from None


def candidate(snapshot, manifest, backend_id, release_id, now):
    durable.state_bytes(snapshot["state"], manifest)
    require(snapshot["head"] is not None)
    durable.sha(snapshot["head"])
    require(isinstance(backend_id, str) and backend_id in metadata.BACKENDS and positive(release_id))
    source = next(row for row in snapshot["state"]["sources"] if row["backend_id"] == backend_id)
    poll = source["last_success"]
    require(source["last_error"] is None and poll is not None and poll["origin"] == "github", "report_source_unhealthy")
    age = (discover._timestamp_value(now) - discover._timestamp_value(poll["at"])).total_seconds()
    require(0 <= age < 48 * 60 * 60, "report_source_unhealthy")
    matches = [row for row in source["candidates"] if row["release_id"] == release_id]
    require(len(matches) == 1)
    value = matches[0]
    require(discover.report_status(value, discover.reviewed_baseline()) != "historical", "report_historical")
    require(value["last_seen"] == poll["at"] and all(row["origin"] == "github" for row in value["observations"]), "report_source_unhealthy")
    return value


def make_plan(snapshot, manifest, environment, backend_id, release_id, now):
    value = candidate(snapshot, manifest, backend_id, release_id, now)
    plan = {"schema_version": 1, "repository": durable.REPOSITORY, "source_sha": environment["GITHUB_SHA"], "run_id": environment["GITHUB_RUN_ID"], "run_attempt": "1", "created_at": now, "manifest_digest": discover.digest(manifest), "expected_head": snapshot["head"], "expected_state_digest": discover.digest(snapshot["state"]), "backend_id": backend_id, "release_id": release_id, "fingerprint": value["current_fingerprint"]}
    validate_plan(plan, snapshot, manifest, environment, now)
    return plan


def validate_plan(plan, snapshot, manifest, environment, now):
    fields = {"schema_version", "repository", "source_sha", "run_id", "run_attempt", "created_at", "manifest_digest", "expected_head", "expected_state_digest", "backend_id", "release_id", "fingerprint"}
    require(isinstance(plan, dict) and set(plan) == fields and type(plan["schema_version"]) is int and plan["schema_version"] == 1 and plan["repository"] == durable.REPOSITORY)
    durable.sha(plan["source_sha"])
    durable.sha(plan["expected_head"])
    require(plan["source_sha"] == environment["GITHUB_SHA"] and plan["run_id"] == environment["GITHUB_RUN_ID"] and plan["run_attempt"] == environment["GITHUB_RUN_ATTEMPT"] == "1")
    require(isinstance(plan["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", plan["run_id"]))
    age = (discover._timestamp_value(now) - discover._timestamp_value(plan["created_at"])).total_seconds()
    require(0 <= age <= durable.MAX_PROPOSAL_AGE_SECONDS, "report_expired")
    require(plan["manifest_digest"] == discover.digest(manifest) and plan["expected_head"] == snapshot["head"] and plan["expected_state_digest"] == discover.digest(snapshot["state"]), "report_stale")
    value = candidate(snapshot, manifest, plan["backend_id"], plan["release_id"], now)
    require(plan["fingerprint"] == value["current_fingerprint"], "report_stale")
    return value


def marker(value):
    return "<!-- mailburrow-compatibility:v1:" + value["issue_key"] + " -->"


def render(value, manifest, source_sha, run_id, fingerprint=None):
    fingerprint = fingerprint or value["current_fingerprint"]
    observation = next(row for row in value["observations"] if row["fingerprint"] == fingerprint)
    backend_id = value["issue_key"].split(":", 1)[0]
    backend = next(row for row in manifest["backends"] if row["id"] == backend_id)
    def pin(name):
        item = observation[name]
        return item["value"] if item["state"] == "recorded" else "unresolved:" + item["reason"]
    title = f"Compatibility candidate: {backend_id} {backend['edition']} release {value['release_id']}"
    body = (f"{marker(value)}\n\nStatus: **untested**.\n\n"
            f"Backend: `{backend_id}`; edition: `{backend['edition']}`; release ID: `{value['release_id']}`.\n"
            f"Tag: `{observation['tag'] or 'unresolved'}`.\n"
            f"Observation: `{fingerprint}`.\n"
            f"Inventory: `{observation['inventory_digest']}`.\n"
            f"Source commit: `{pin('source_commit')}`.\n"
            f"Image digest: `{pin('image_digest')}`.\n"
            f"Upstream: https://github.com/{backend['repository']}\n"
            f"Automation source: `{source_sha}`.\n"
            f"Discovery report: https://github.com/{durable.REPOSITORY}/actions/runs/{run_id}\n\n"
            f"This records public release metadata only. {DISCOVERY_SCOPE} No supported-version change or application release is implied.\n")
    require(len(body.encode("utf-8")) <= 4096)
    return {"title": title, "body": body}


class IssueClient(discover.GitHubSource):
    def __init__(self, token=None, *, writer=False):
        require(type(writer) is bool)
        super().__init__(token)
        self.writer = writer

    def call(self, method, number=None, payload=None, *, page=None):
        require(method in {"GET", "POST", "PATCH"})
        require(number is None or positive(number))
        if page is not None:
            require(method == "GET" and number is None and type(page) is int and 1 <= page <= MAX_ISSUE_PAGES)
        if method == "GET":
            require(payload is None and (number is not None or page is not None))
        else:
            require(self.writer, "report_read_only")
            require(page is None and ((method == "POST" and number is None) or (method == "PATCH" and number is not None)))
            require(isinstance(payload, dict) and set(payload) == {"title", "body"} and isinstance(payload["title"], str) and 0 < len(payload["title"]) <= 160 and isinstance(payload["body"], str) and 0 < len(payload["body"].encode("utf-8")) <= 4096)
        path = durable.PREFIX + "/issues" + ("/" + str(number) if number else "")
        if page is not None:
            path += f"?state=all&per_page=100&page={page}"
        return self._request(method, path, payload)


def inspect_issue(issue, value, manifest):
    require(isinstance(issue, dict) and positive(issue.get("number")) and positive(issue.get("id")) and "pull_request" not in issue, "report_issue_conflict")
    number = issue["number"]
    require(issue.get("url") == "https://api.github.com" + durable.PREFIX + "/issues/" + str(number) and issue.get("html_url") == f"https://github.com/{durable.REPOSITORY}/issues/{number}", "report_issue_conflict")
    author = issue.get("user")
    require(isinstance(author, dict) and all(type(author.get(key)) is type(expected) and author[key] == expected for key, expected in BOT.items()), "report_issue_conflict")
    require(issue.get("state") == "open" and issue.get("locked") is False, "report_issue_closed")
    body = issue.get("body")
    require(isinstance(body, str) and len(body.encode("utf-8")) <= 4096, "report_issue_modified")
    fingerprint = re.findall(r"^Observation: `(sha256:[0-9a-f]{64})`\.$", body, re.MULTILINE)
    source = re.findall(r"^Automation source: `([0-9a-f]{40})`\.$", body, re.MULTILINE)
    run = re.findall(r"^Discovery report: https://github\.com/Kuncarlos91/MailBurrow/actions/runs/([1-9][0-9]{0,19})$", body, re.MULTILINE)
    require(len(fingerprint) == len(source) == len(run) == 1 and fingerprint[0] in {row["fingerprint"] for row in value["observations"]}, "report_issue_modified")
    expected = render(value, manifest, source[0], run[0], fingerprint[0])
    if (value["reporting"]["issue_number"] == number
            and value["reporting"]["reported_fingerprint"] == fingerprint[0]
            and discover.digest(body) == LEGACY_BODY_DIGEST):
        expected["body"] = expected["body"].replace(DISCOVERY_SCOPE, LEGACY_SCOPE)
    require({"title": issue.get("title"), "body": body} == expected, "report_issue_modified")
    return fingerprint[0]


def find_issue(client, value, manifest):
    matches, seen = [], set()
    title = render(value, manifest, "a" * 40, "1")["title"]
    for page in range(1, MAX_ISSUE_PAGES + 1):
        rows = client.call("GET", page=page)
        require(isinstance(rows, list) and len(rows) <= 100, "report_scan_incomplete")
        for row in rows:
            require(isinstance(row, dict) and positive(row.get("number")) and row["number"] not in seen, "report_scan_incomplete")
            seen.add(row["number"])
            body = row.get("body")
            require(body is None or isinstance(body, str), "report_scan_incomplete")
            if (body and marker(value) in body) or row.get("title") == title:
                inspect_issue(row, value, manifest)
                matches.append(row["number"])
        if len(rows) < 100:
            break
    else:
        raise ReportError("report_scan_incomplete")
    require(len(matches) <= 1, "report_issue_conflict")
    expected = value["reporting"]["issue_number"]
    require(expected is None or matches == [expected], "report_issue_conflict")
    if not matches:
        return None
    issue = client.call("GET", matches[0])
    require(isinstance(issue, dict) and issue.get("number") == matches[0], "report_issue_conflict")
    inspect_issue(issue, value, manifest)
    return issue


def publish(plan, store, client, environment, now):
    require(client.writer, "report_read_only")
    snapshot = store.read()
    value = validate_plan(plan, snapshot, store.manifest, environment, now)
    require(store.head("main") == plan["source_sha"], "report_stale")
    issue = find_issue(client, value, store.manifest)
    # Re-read source and state immediately before any mutation. Both workflows
    # also share a non-cancelling concurrency group. GitHub issues have no CAS.
    validate_plan(plan, store.read(), store.manifest, environment, now)
    require(store.head("main") == plan["source_sha"], "report_stale")
    if issue is None:
        issue = client.call("POST", payload=render(value, store.manifest, plan["source_sha"], plan["run_id"]))
        action = "created"
    elif inspect_issue(issue, value, store.manifest) != value["current_fingerprint"]:
        issue = client.call("PATCH", issue["number"], render(value, store.manifest, plan["source_sha"], plan["run_id"]))
        action = "updated"
    else:
        action = "recovered"
    require(isinstance(issue, dict) and positive(issue.get("number")))
    verified = client.call("GET", issue["number"])
    require(isinstance(verified, dict) and verified.get("number") == issue["number"] and verified.get("id") == issue.get("id"), "report_issue_conflict")
    require(inspect_issue(verified, value, store.manifest) == plan["fingerprint"], "report_issue_modified")
    receipt = {"schema_version": 1, "plan": plan, "issue_number": verified["number"], "issue_id": verified["id"], "body_digest": discover.digest(verified["body"]), "action": action}
    encode(receipt)
    return receipt


def acknowledge(receipt, store, client, environment, now):
    require(store.client.writer, "report_read_only")
    require(isinstance(receipt, dict) and set(receipt) == {"schema_version", "plan", "issue_number", "issue_id", "body_digest", "action"})
    require(type(receipt["schema_version"]) is int and receipt["schema_version"] == 1 and isinstance(receipt["action"], str) and receipt["action"] in {"created", "updated", "recovered"} and positive(receipt["issue_number"]) and positive(receipt["issue_id"]))
    plan = receipt["plan"]
    snapshot = store.read()
    value = validate_plan(plan, snapshot, store.manifest, environment, now)
    require(store.head("main") == plan["source_sha"], "report_stale")
    issue = client.call("GET", receipt["issue_number"])
    require(isinstance(issue, dict) and issue.get("number") == receipt["issue_number"] and issue.get("id") == receipt["issue_id"], "report_issue_conflict")
    require(inspect_issue(issue, value, store.manifest) == plan["fingerprint"] and discover.digest(issue["body"]) == receipt["body_digest"], "report_issue_modified")
    binding = {"issue_number": receipt["issue_number"], "reported_fingerprint": plan["fingerprint"]}
    require(value["reporting"]["issue_number"] in {None, receipt["issue_number"]}, "report_issue_conflict")
    if value["reporting"] == binding:
        return snapshot["head"]
    after = copy.deepcopy(snapshot["state"])
    after["generation"] += 1
    source = next(row for row in after["sources"] if row["backend_id"] == plan["backend_id"])
    target = next(row for row in source["candidates"] if row["release_id"] == plan["release_id"])
    target["reporting"] = binding
    # This transition changes only one verified reporting binding and generation;
    # no poll time, candidate, observation, or compatibility result is changed.
    durable.state_bytes(after, store.manifest)
    return store._commit(snapshot, after, plan["source_sha"])
