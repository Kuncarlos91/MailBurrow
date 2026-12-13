"""Report bounded discovery-state health without contacting any service."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

if __package__:
    from . import discover, validate as metadata
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from compatibility import discover, validate as metadata

STALE_HOURS = 48
QUEUE_DAYS = 7


def assess(state, manifest, now, backend_ids=None):
    discover.validate_state(state, manifest)
    current_time = discover._timestamp_value(now)
    selected = set(backend_ids or metadata.BACKENDS)
    metadata.require(selected <= set(metadata.BACKENDS), "Unknown health source")
    baseline = discover.reviewed_baseline()
    rows = []
    for source in state["sources"]:
        if source["backend_id"] not in selected:
            continue
        reasons = []
        success = source["last_success"]
        if success is None:
            reasons.append("never_polled")
        else:
            age = (current_time - discover._timestamp_value(success["at"])).total_seconds()
            if success["origin"] != "github":
                reasons.append("fixture_only")
            if age < 0:
                reasons.append("future_heartbeat")
            elif age >= STALE_HOURS * 3600:
                reasons.append("stale_heartbeat")
        if source["last_error"] is not None:
            reasons.append("source_error")
            if discover._timestamp_value(source["last_error"]["at"]) > current_time:
                reasons.append("future_error")
        if state["inventory_digest"] != discover.digest(manifest):
            reasons.append("inventory_changed")
        pending = overdue = historical = 0
        for candidate in source["candidates"]:
            first, last = (discover._timestamp_value(candidate[key]) for key in ("first_seen", "last_seen"))
            if first > current_time or last > current_time:
                reasons.append("future_candidate")
            observation = next(item for item in candidate["observations"] if item["fingerprint"] == candidate["current_fingerprint"])
            if observation["origin"] != "github":
                reasons.append("fixture_only")
            if observation["inventory_digest"] != discover.digest(manifest):
                reasons.append("inventory_changed")
            status = discover.report_status(candidate, baseline)
            if status == "historical":
                historical += 1
            elif status == "pending":
                pending += 1
                overdue += (current_time - first).total_seconds() >= QUEUE_DAYS * 86400
        if overdue:
            reasons.append("queue_overdue")
        rows.append({"backend_id": source["backend_id"], "status": "attention_needed" if reasons else "observed_sources_ok", "reasons": sorted(set(reasons)), "historical_observations": historical, "pending_reports": pending, "overdue_reports": overdue, "last_error_code": source["last_error"]["code"] if source["last_error"] else None})
    return {"schema_version": 1, "scope": "discovery_state_only", "status": "attention_needed" if any(row["reasons"] for row in rows) else "observed_sources_ok", "health_issue_key": "backend-compatibility-monitor-health", "sources": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=metadata.ROOT / "config/backend-compatibility.json")
    parser.add_argument("--state", type=Path, default=metadata.ROOT / "config/backend-discovery-state.json")
    parser.add_argument("--backend", action="append", choices=list(metadata.BACKENDS))
    parser.add_argument("--now", default=None, help="UTC timestamp for repeatable offline checks")
    args = parser.parse_args(argv)
    try:
        now = args.now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = assess(metadata.load_json(args.state), metadata.load_json(args.manifest), now, args.backend)
        print(json.dumps(report, sort_keys=True))
        return 1 if report["status"] == "attention_needed" else 0
    except (metadata.ValidationError, OSError):
        print("Discovery health input rejected.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
