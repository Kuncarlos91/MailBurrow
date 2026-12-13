"""Independent, read-only snapshot of saved heartbeats and public Actions activity."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import advisories as feeds, advisory_history, discover, health, state, validate, workflow

CAP = 120
WINDOW = timedelta(days=7)
STAMP = "%Y-%m-%dT%H:%M:%SZ"
ERRORS = (ValueError, TypeError, KeyError, OSError, OverflowError)


def queues(releases, advisories, manifest, now):
    advisory_history.validate(advisories, manifest)
    rows = health.assess(releases, manifest, now)["sources"]
    current = discover._timestamp_value(now)
    baseline = discover.reviewed_baseline()
    for row in rows:
        def source(snapshot):
            return next(item for item in snapshot["sources"] if item["backend_id"] == row["backend_id"])

        release = source(releases)
        pending = [(item["first_seen"], item["release_id"]) for item in release["candidates"]
                   if discover.report_status(item, baseline) == "pending"]
        row["oldest_pending_at"] = min(pending)[0] if pending else None
        row["recent_pending_ids"] = [identity for _, identity in sorted(pending, reverse=True)[:10]]
        row["discovery_at"] = (release["last_success"] or {}).get("at")
        saved = source(advisories)
        success = saved["last_success"]
        row["advisory_at"] = success["at"] if success else None
        if not success or success["origin"] != "github":
            row["reasons"].append("missing_live_advisory_poll")
        elif not timedelta() <= current - discover._timestamp_value(success["at"]) < timedelta(hours=health.STALE_HOURS):
            row["reasons"].append("invalid_or_stale_advisory_heartbeat")
        if saved["last_error"]:
            row["reasons"].append("advisory_error")
        if saved["advisories"]:
            row["reasons"].append("retained_advisory_review")
        if advisories["inventory_digest"] != discover.digest(manifest):
            row["reasons"].append("advisory_inventory_changed")
        row["status"] = "attention_needed" if row["reasons"] else "snapshot_ok"
    return rows


def candidate_pins():
    """Local reviewed identities only. No tag from a feed selects an image."""
    from compatibility import bichon_recipe, mail_archiver_recipe, open_archiver_contracts

    try:
        return {
            "bichon": list(bichon_recipe.config()["candidates"].values()),
            "mail-archiver": list(mail_archiver_recipe.candidates()["candidates"].values()),
            "open-archiver": [open_archiver_contracts.review()["candidate"]],
        }
    except bichon_recipe.RecipeError:
        raise ValueError("Review candidate configuration") from None


def matched_version(backend, item, pins):
    observation = next(value for value in item["observations"]
                       if value["fingerprint"] == item["current_fingerprint"])
    if observation["origin"] != "github" or observation["prerelease"]:
        return None
    for pin in pins[backend]:
        tag = ("v" if backend == "open-archiver" else "") + pin["version"]
        if (item["release_id"] == pin["release_id"] and observation["tag"] == tag
                and observation["source_commit"] == {"state": "recorded", "value": pin["source_commit"]}):
            return pin["version"]
    return None


def compare_live(rows, releases, current, polls):
    """Compare a fresh empty-seed scan without resetting any saved heartbeat."""
    def index(snapshot, backend):
        source = next(item for item in snapshot["sources"] if item["backend_id"] == backend)
        return source, {item["release_id"]: item["current_fingerprint"] for item in source["candidates"]}

    pins = candidate_pins()
    for row in rows:
        backend = row["backend_id"]
        _, previous = index(releases, backend)
        source, observed = index(current, backend)
        poll = next(item for item in polls if item["backend_id"] == backend)
        if source["last_error"] or (source["last_success"] or {}).get("origin") != "github":
            row["reasons"].append("release_scan_incomplete")
        else:
            row["new_ids"] = sorted(observed.keys() - previous.keys())
            row["changed_ids"] = sorted(i for i in observed.keys() & previous.keys() if observed[i] != previous[i])
            row["no_longer_listed_ids"] = sorted(previous.keys() - observed.keys())
            row["pending_source_matches"] = []
            for item in source["candidates"]:
                identity = item["release_id"]
                if identity in row["recent_pending_ids"] and previous.get(identity) == observed[identity]:
                    version = matched_version(backend, item, pins)
                    if version:
                        row["pending_source_matches"].append({"release_id": identity, "version": version})
            if observed != previous:
                row["reasons"].append("review_release_drift")
        if not poll["poll_complete"] or poll["origin"] != "github":
            row["reasons"].append("advisory_scan_incomplete")
        else:
            row["published_advisories"] = len(poll["advisories"])
            if poll["advisories"]:
                row["reasons"].append("published_advisory_review")
        if row["reasons"]:
            row["status"] = "attention_needed"


def positive(value):
    state.require(type(value) is int and 0 < value < 10**20)
    return value


def page(data, key, limit):
    items = data[key]
    state.require(isinstance(items, list) and type(data["total_count"]) is int
                  and len(items) == data["total_count"] <= limit)
    return items


RETIRED = {f".github/workflows/backend-compatibility-{suffix}.yml" for suffix in (
    "dry-run", "monitor", "report", "incidents", "bichon", "mail-archiver", "open-archiver")}


def retired_runs(get, start, now):
    """Retain recent manual runs in the budget after their workflow files disappear."""
    route = "runs?event=workflow_dispatch&created=" + start.strftime(STAMP) + ".." + now.strftime(STAMP)
    seen, result = set(), []
    total = None
    for index in range(1, 11):
        data = get(route + f"&per_page=20&page={index}")
        if total is None:
            total = data["total_count"]
        state.require(type(total) is int and 0 <= total <= 200 and data["total_count"] == total)
        rows = data["workflow_runs"]
        state.require(isinstance(rows, list) and len(rows) == min(20, total - len(seen)))
        for run in rows:
            identity = positive(run["id"])
            state.require(identity not in seen and isinstance(run["path"], str))
            seen.add(identity)
            if run["path"] in RETIRED:
                state.require(run["event"] == "workflow_dispatch")
                result.append(run)
        if len(seen) == total:
            return result
    raise ValueError("Incomplete dispatch history")


def activity(client, name, now, *, exclude=None):
    # Only policy-checked local filenames and validated numeric IDs select routes.
    def get(path):
        return client._request("GET", state.PREFIX + "/actions/" + path)

    path = ".github/workflows/" + name
    route = "workflows/" + name
    info = get(route)
    state.require(info["path"] == path)
    positive(info["id"])
    start = now - WINDOW
    runs = page(get(route + "/runs?per_page=20&created=" + start.strftime(STAMP)
                    + ".." + now.strftime(STAMP)), "workflow_runs", 20)
    if name == "backend-compatibility-cycle.yml":
        runs += retired_runs(get, start, now)
    seen = set()
    minutes = failures = 0
    for run in runs:
        identity = positive(run["id"])
        if identity == exclude:
            state.require(identity not in seen and run["path"] == path and run["repository"]["id"] == state.REPOSITORY_ID
                          and positive(run["workflow_id"]) == positive(info["id"])
                          and start <= discover._timestamp_value(run["created_at"]) <= now
                          and run["status"] == "in_progress" and positive(run["run_attempt"]) == 1)
            seen.add(identity)
            continue
        current = run["path"] == path and positive(run["workflow_id"]) == positive(info["id"])
        state.require(identity not in seen and (current or (name == "backend-compatibility-cycle.yml"
                      and run["path"] in RETIRED and run["event"] == "workflow_dispatch"))
                      and run["repository"]["id"] == state.REPOSITORY_ID
                      and run["status"] == "completed" and positive(run["run_attempt"]) == 1
                      and start <= discover._timestamp_value(run["created_at"]) <= now)
        seen.add(identity)
        jobs = page(get(f"runs/{identity}/jobs?per_page=20&filter=all"), "jobs", 20)
        state.require(bool(jobs))
        ids = set()
        for job in jobs:
            job_id = positive(job["id"])
            state.require(job_id not in ids and job["run_id"] == identity and job["status"] == "completed")
            ids.add(job_id)
            if job["conclusion"] == "skipped":
                continue
            state.require(job["labels"] == ["ubuntu-24.04"] and job["runner_group_name"] == "GitHub Actions")
            begin, end = (discover._timestamp_value(job[key]) for key in ("started_at", "completed_at"))
            state.require(start <= begin <= end <= now)
            minutes += max(1, (int((end - begin).total_seconds()) + 59) // 60)
        failures += int(run["conclusion"] != "success"
                        or any(job["conclusion"] not in ("skipped", "success") for job in jobs)
                        or not any(job["conclusion"] == "success" for job in jobs))
    return {"active": info["state"] == "active", "runs": len(runs),
            "unsuccessful": failures, "estimated_job_minutes": minutes}


def audit(now, token=None):
    workflow.check_policy()
    manifest = validate.load_json(validate.ROOT / "config/backend-compatibility.json")
    report = {"as_of": now.strftime(STAMP), "scope": "manual_snapshot", "billing_verified": False,
              "scheduling_enabled": None, "workflows": {}, "weekly_target_minutes": CAP}
    attention = False
    try:
        releases = state.StateStore(state.StateClient(token), manifest).read()
        advisories = advisory_history.AdvisoryStore(advisory_history.AdvisoryStateClient(token), manifest).read()
        report["sources"] = queues(releases["state"], advisories["state"], manifest, report["as_of"])
        current = discover.poll(manifest, discover.initial_state(manifest), discover.GitHubSource(token), report["as_of"])
        polls = feeds.poll(manifest, feeds.GitHubAdvisories(token), report["as_of"], list(validate.BACKENDS))
        compare_live(report["sources"], releases["state"], current, polls)
        attention = any(row["reasons"] for row in report["sources"])
    except ERRORS:
        report.pop("sources", None)
        report["state_unavailable"] = True
        attention = True
    client = discover.GitHubSource(token)
    minutes = 0
    complete = True
    for path in sorted((validate.ROOT / ".github/workflows").glob("backend-compatibility-*.yml")):
        try:
            item = activity(client, path.name, now)
            minutes += item["estimated_job_minutes"]
            attention |= not item["active"] or bool(item["unsuccessful"])
        except ERRORS:
            item = {"incomplete": True}
            complete = False
            attention = True
        report["workflows"][path.name] = item
    report["estimated_job_minutes"] = minutes if complete else None
    report["status"] = "attention_needed" if attention or minutes >= CAP else "snapshot_ok"
    return report


def main():
    try:
        result = audit(datetime.now(timezone.utc).replace(microsecond=0), os.environ.get("GITHUB_TOKEN"))
    except ERRORS:
        print("Compatibility snapshot refused.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return int(result["status"] != "snapshot_ok")


if __name__ == "__main__":
    raise SystemExit(main())
