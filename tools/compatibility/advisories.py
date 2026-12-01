"""Bounded snapshots of published repository advisories; no affected-version verdict."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlsplit

from . import discover, validate as metadata

MAX_PAGES = 5
MAX_ADVISORIES = 200
GHSA = r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}"
SEVERITIES = {"low", "medium", "high", "critical", "unknown"}
ERRORS = {"malformed_advisory", "advisory_capacity", "advisory_pagination_incomplete"}


class AdvisoryError(ValueError):
    def __init__(self, code):
        metadata.require(code in ERRORS, "Unknown advisory error")
        self.code = code
        super().__init__(code)


def require(condition, code="malformed_advisory"):
    if not condition:
        raise AdvisoryError(code)


def opaque(value, maximum):
    if value is None or value == "":
        return None
    require(isinstance(value, str) and 0 < len(value) <= maximum and all(ord(char) >= 32 and ord(char) != 127 for char in value))
    return value


def normalize(raw, repository, now):
    # Refuse private/unpublished rows before touching their content or identity.
    require(isinstance(raw, dict) and raw.get("state") == "published")
    identifier = raw.get("ghsa_id")
    require(isinstance(identifier, str) and re.fullmatch(GHSA, identifier))
    for key, expected in (("url", f"https://api.github.com/repos/{repository}/security-advisories/{identifier}"), ("html_url", f"https://github.com/{repository}/security/advisories/{identifier}")):
        require(isinstance(raw.get(key), str) and raw[key].casefold() == expected.casefold())
    cve = raw.get("cve_id")
    require(cve is None or (isinstance(cve, str) and re.fullmatch(r"CVE-[0-9]{4}-[0-9]{4,19}", cve)))
    times = {}
    for key in ("published_at", "updated_at", "withdrawn_at"):
        value = raw.get(key)
        if key != "withdrawn_at" or value is not None:
            try:
                require(discover._timestamp_value(value) <= discover._timestamp_value(now))
            except metadata.ValidationError:
                raise AdvisoryError("malformed_advisory") from None
        times[key] = value
    severity = raw.get("severity")
    require(severity is None or (isinstance(severity, str) and severity in SEVERITIES))
    affected = raw.get("vulnerabilities")
    require(affected is None or (isinstance(affected, list) and len(affected) <= 64))
    ranges = []
    for row in affected or []:
        require(isinstance(row, dict))
        package = row.get("package")
        require(package is None or isinstance(package, dict))
        package = package or {}
        ranges.append({"ecosystem": opaque(package.get("ecosystem"), 80), "package": opaque(package.get("name"), 160), "range": opaque(row.get("vulnerable_version_range"), 512), "patched": opaque(row.get("patched_versions"), 512)})
    complete = bool(ranges) and severity not in {None, "unknown"} and all(all(row[key] is not None for key in ("ecosystem", "package", "range")) for row in ranges)
    prose = {}
    for key in ("summary", "description"):
        value = raw.get(key)
        require(value is None or (isinstance(value, str) and len(value) <= 512 * 1024))
        prose[key] = discover.digest(value)
    content = {"ghsa_id": identifier, "cve_id": cve, "severity": severity or "unknown", **times, "affected": ranges, "prose_hashes": prose}
    return {"ghsa_id": identifier, "cve_id": cve, "severity": severity or "unknown", **times, "withdrawn": times["withdrawn_at"] is not None, "affected_count": len(ranges), "metadata_complete": complete, "metadata_digest": discover.digest(content), "assessment": "review_required"}


class GitHubAdvisories(discover.GitHubSource):
    capture_links = True

    def __init__(self, token=None):
        super().__init__(token)
        self.repositories = {}

    def repository(self, backend):
        require(backend["id"] in metadata.BACKENDS and backend["repository"] == metadata.BACKENDS[backend["id"]][0])
        name = backend["repository"]
        if name not in self.repositories:
            raw = self._request("GET", "/repos/" + name)
            require(isinstance(raw, dict) and raw.get("private") is False and isinstance(raw.get("full_name"), str) and raw["full_name"].casefold() == name.casefold() and type(raw.get("id")) is int and raw["id"] > 0)
            self.repositories[name] = raw["id"]
        return self.repositories[name]

    def page(self, backend, cursor):
        identity = self.repository(backend)
        require(cursor is None or (isinstance(cursor, str) and re.fullmatch(r"[!-~]{1,512}", cursor)))
        path = "/repos/" + backend["repository"] + "/security-advisories?state=published&per_page=100&sort=published&direction=asc"
        if cursor is not None:
            path += "&after=" + quote(cursor, safe="")
        rows = self._request("GET", path)
        require(isinstance(rows, list) and len(rows) <= 100)
        next_cursor = pagination(self.last_link, backend["repository"], identity)
        require(len(rows) < 100 or next_cursor is not None, "advisory_pagination_incomplete")
        return {"rows": rows, "next_cursor": next_cursor}


def pagination(header, repository, identity):
    require(isinstance(header, str) and len(header) <= 8192)
    if not header:
        return None
    found, relations = None, set()
    for part in header.split(","):
        match = re.fullmatch(r'\s*<([^<>]+)>;\s*rel="(next|prev|first|last)"\s*', part)
        require(match is not None, "advisory_pagination_incomplete")
        uri, relation = match.groups()
        require(relation not in relations, "advisory_pagination_incomplete")
        relations.add(relation)
        try:
            parsed = urlsplit(uri)
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=6)
        except ValueError:
            raise AdvisoryError("advisory_pagination_incomplete") from None
        paths = {"/repos/" + repository + "/security-advisories", f"/repositories/{identity}/security-advisories"}
        require(parsed.scheme == "https" and parsed.netloc == "api.github.com" and parsed.path.casefold() in {path.casefold() for path in paths} and not parsed.fragment, "advisory_pagination_incomplete")
        fixed = {"state": "published", "per_page": "100", "sort": "published", "direction": "asc"}
        require(set(query) <= set(fixed) | {"after", "before"} and all(query.get(key) == [value] for key, value in fixed.items()) and all(len(values) == 1 for values in query.values()) and not {"after", "before"} <= set(query), "advisory_pagination_incomplete")
        if relation == "next":
            require("after" in query and re.fullmatch(r"[!-~]{1,512}", query["after"][0]), "advisory_pagination_incomplete")
            found = query["after"][0]
    return found


def poll(manifest, source, now, backend_ids):
    metadata.validate_manifest(manifest)
    discover._timestamp_value(now)
    metadata.require(isinstance(backend_ids, list) and bool(backend_ids) and all(isinstance(item, str) and item in metadata.BACKENDS for item in backend_ids) and len(set(backend_ids)) == len(backend_ids), "Unknown advisory source")
    metadata.require(source.origin in {"github", "fixture"}, "Unknown advisory provenance")
    results = []
    for backend in manifest["backends"]:
        if backend["id"] not in backend_ids:
            continue
        values, seen, cursors = [], set(), set()
        cursor = None
        try:
            for _ in range(MAX_PAGES):
                page = source.page(backend, cursor)
                require(isinstance(page, dict) and set(page) == {"rows", "next_cursor"} and isinstance(page["rows"], list) and len(page["rows"]) <= 100)
                for raw in page["rows"]:
                    value = normalize(raw, backend["repository"], now)
                    require(value["ghsa_id"] not in seen, "advisory_pagination_incomplete")
                    seen.add(value["ghsa_id"])
                    values.append(value)
                    require(len(values) <= MAX_ADVISORIES, "advisory_capacity")
                cursor = page["next_cursor"]
                if cursor is None:
                    break
                require(bool(page["rows"]) and isinstance(cursor, str) and re.fullmatch(r"[!-~]{1,512}", cursor) and cursor not in cursors, "advisory_pagination_incomplete")
                cursors.add(cursor)
            else:
                raise AdvisoryError("advisory_pagination_incomplete")
            results.append({"backend_id": backend["id"], "origin": source.origin, "poll_complete": True, "error_code": None, "advisories": sorted(values, key=lambda item: item["ghsa_id"])})
        except (AdvisoryError, discover.DiscoveryError) as error:
            results.append({"backend_id": backend["id"], "origin": source.origin, "poll_complete": False, "error_code": error.code, "advisories": []})
    return results
