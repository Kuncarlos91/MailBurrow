# Backend compatibility metadata

[Main index](../../README.md) · [Tested servers](status.md#tested-servers) · [Test archive servers](../development/test-archive-servers.md) · [Setup and CI](../development/setup-and-ci.md)

The [inventory](../../config/backend-compatibility.json) records the published Android 0.5.0 tested-server baseline: Mail-Archiver 2611.2, Open Archiver 0.6.2 and Bichon 2.4.2 Community. It preserves the scope of the static release matrix. It does not establish a reproducible Linux test environment, compatibility with other versions or editions, or iOS support. The current Android release remains listed in [project status](status.md).

## Validate locally

From the repository root, using Python 3 and its standard library:

```sh
python3 tools/compatibility/validate.py manifest config/backend-compatibility.json
python3 tools/compatibility/validate.py result test/fixtures/compatibility/untested.json
python3 -m unittest discover -s tools -p 'test_backend_compatibility.py'
```

These commands read local JSON only. They do not fetch releases, start servers, contact an archive, create issues, enable schedules or change the supported-version matrix. The existing Linux checks also validate the inventory and untested example. No additional dependency or workflow is required.

The committed example is **unexecuted and untested**. Complete results constructed inside unit tests are fictional inputs for testing the validator, not backend evidence.

## Inventory fields

The structural contract is [backend-compatibility.schema.json](../../config/backend-compatibility.schema.json). Schema version 1 requires all three known backends once, their reviewed edition and discovery repository, a public release-matrix reference, release and adapter commits, platform scope and known limitations.

Each backend also records:

- A Linux/amd64 execution identity: server source commit, platform image digest, app/adapter commits, fixture and bootstrap-recipe commits, and contract SHA-256. An image digest identifies the specific platform's bytes, not merely an upstream tag or multi-platform index.
- Pinned runtime dependencies when known; unknown recipe/dependency identities remain unresolved.
- The credential header/scheme, reader scope and allowed read operations identified from the recorded adapter revision. These method/path templates omit actual addresses, identifiers and credential values. Bichon's search is the only allowed POST; bootstrap/admin/mutation operations are outside this app contract.
- Required coverage groups for the operations, authentication, account isolation, paging, transport limits and cancellation.

Each missing identity is an explicit `unresolved` object with a fixed reason, rather than a guessed hash or `latest` tag. The initial inventory leaves server/platform-image, fixture, recipe/dependency and complete contract identities unresolved. The source-level route list is not a full response/request contract or live coverage. A historical device result does not resolve those fields.

## Result fields and evidence rules

[backend-compatibility-result.schema.json](../../config/backend-compatibility-result.schema.json) describes a candidate result. The validator also enforces cross-field rules that JSON Schema alone cannot express. Use the provided validator for acceptance.

A result identifies the backend, edition, Linux execution platform, released/development adapter track, baseline/candidate versions and a canonical inventory digest. It records both phases' immutable inputs, check outcomes, pass/fail/skip counts and a public repository Actions run reference for executed evidence. The digest is SHA-256 over UTF-8 `json.dumps(inventory, sort_keys=True, separators=(',', ':'), ensure_ascii=True)`; the `inventory_digest()` helper implements this calculation. Changes in inventory content invalidate older results against that inventory. Whitespace and key order do not.

Coverage counts describe the listed required check groups, not every internal test assertion. Each group may aggregate several assertions; it passes only when its entire required scope passes. Duplicate or unknown groups, missing groups, optional relabelling, inconsistent counts and required skips cannot produce a passing phase. This first format contains only required groups; extend the reviewed schema before introducing optional coverage.

| Status | Required interpretation |
| --- | --- |
| `queued` | Neither phase has run; no compatibility claim. |
| `host_compatible` | Baseline and candidate passed every required group, with all evidence pins resolved and the baseline recipe/runtime dependencies inventoried. App/adapter, fixture, recipe and contract inputs match between phases. Only the recorded host scope is established. |
| `action_needed` | Either the identified candidate failed against a passing baseline using matching test inputs, or a security concern explicitly requires review. It does not expand support. |
| `infrastructure_failed` | Baseline checks or provisioning failed, so candidate compatibility cannot be established. |
| `untested` | Required evidence is missing; there is no green promotion. |

Released-track results must use the inventory's recorded app/adapter source commits. Development-track results identify the new commits explicitly and cannot be presented as proof for the released adapter. Baseline execution identities must match the inventory before a compatibility or regression claim is accepted. A new server version may have a different source commit and image digest; the test inputs must remain the same.

The validator checks structure and internal consistency. It does not prove that a commit/digest exists, that a cited run executed those bytes, or that a reported check is truthful. Review the actual immutable source, recipe, runner evidence and coverage before accepting support. Host checks do not replace physical-device, UI, native-storage or performance checks.

## Input and output limits

The local loader rejects duplicate JSON members, non-finite constants, input over 1 MiB, depth over 40 and excessive node counts. Objects reject unknown members; hashes, identifiers and public run references use bounded formats. There are no free-text server-error or message-content fields. Rejection output does not echo document values, filenames or untrusted field names.

The dependency-free structural validator supports only the JSON Schema vocabulary used by the bundled schemas. It rejects unsupported keywords and non-local references, and never fetches schemas or dereferences URLs. These metadata checks supplement direct privacy/evidence review; they do not certify all text as safe for publication.

## Release discovery dry runs

[discover.py](../../tools/compatibility/discover.py) discovers candidates and prepares local issue proposals. It does not execute backend tests or post to GitHub. The existing Linux checks exercise the fictional [release pages](../../test/fixtures/compatibility/releases.json):

```sh
python3 tools/compatibility/discover.py --snapshot test/fixtures/compatibility/releases.json
python3 -m unittest discover -s tools -p 'test_backend_release_discovery.py'
```

The default prints bounded counts/error codes and writes no file. Every injected observation and successful fixture poll is labelled `fixture`; it is not live-discovery or monitor-health evidence. Drafts are ignored. Prereleases are skipped unless `--include-prereleases` is explicitly supplied. All unseen eligible stable releases are considered, including older history; the tool neither checks only the latest release nor sorts versions lexically to decide eligibility.

The [committed state seed](../../config/backend-discovery-state.json) contains no observed releases. To inspect durable state and proposal output without modifying it, copy the seed into ignored local output:

```sh
mkdir -p build/compatibility
cp config/backend-discovery-state.json build/compatibility/state.json
python3 tools/compatibility/discover.py --snapshot test/fixtures/compatibility/releases.json --state build/compatibility/state.json --write-state --report build/compatibility/proposals.json
```

Repeating the command reuses the same candidates and distinct observations. Do not present fixture-derived state as a real poll or commit it as live evidence. `--report` requires an existing destination directory and cannot overwrite the selected state, inventory or snapshot input. `--write-state` changes only the explicitly selected local file. Neither option writes an issue, repository branch or remote object.

For an explicit read-only public GitHub poll, use `--github` instead of `--snapshot`, optionally selecting one or more `--backend` values (`mail-archiver`, `open-archiver`, `bichon`):

```sh
python3 tools/compatibility/discover.py --github --backend bichon --report build/compatibility/github-proposals.json
```

Anonymous reads are supported. An already-configured optional `GITHUB_TOKEN` is used only for GET requests to `api.github.com` and is never printed. Use appropriately restricted public-repository read access. The reader constructs allowlisted repository URLs itself, refuses redirects, uses normal TLS verification and does not follow URLs from release metadata. It requires the exact `refs/tags/<tag>` reference through GitHub's [reference API](https://docs.github.com/en/rest/git/refs#get-a-reference), then follows a bounded chain of [annotated tag objects](https://docs.github.com/en/rest/git/tags#get-a-tag) to a full commit SHA. A same-named branch, prefix match, malformed target or tag cycle is refused; a branch-like `target_commitish` never supplies an immutable pin. Unsafe/unresolvable tags remain explicit unknowns. This resolves identity, not signature authenticity or safe execution. Image mapping is not performed by the live reader, so discovered candidates remain untested with unresolved image identities.

## Durable queue and reporting state

The schema and semantic rules for discovery state are defined alongside the engine as `STATE_SCHEMA` and `validate_state()`. The state records a generation, inventory digest, and one source entry per backend. A source records its last successful poll (including `fixture`/`github` origin), last error and candidate queue. Existing observations keep their own inventory digests when the inventory changes.

Candidate identity is backend + reviewed edition + numeric release ID. One candidate has one stable issue key. Distinct observations bind the source commit, observed image digest, metadata hash, inventory context and provenance. Metadata changes, moved tags, known digest changes and reversions update a current-fingerprint pointer while preserving prior distinct observations. Relevant metadata, including release titles and bodies, is hashed for change detection; raw API records and prose are never retained or rendered in issue proposals. Asset identities/names/sizes/digests contribute to that hash, while download counters, response URLs, uploader metadata and asset ordering do not create spurious changes. Proposal titles use fixed backend/edition/release-ID fields.

The live reader does not yet obtain image identities. Injected snapshots can exercise observed digest changes, but those inputs are labelled fixture data. A resolved digest alone does not establish safe execution or compatibility.

Discovery and report delivery are separate. Every newly discovered candidate starts with no issue number and no reported fingerprint. Preparing a proposal never marks it delivered. If a later reviewed reporting integration supplies an issue number and acknowledged observation, unchanged polls need no new proposal; changed observations prepare an update to that same issue. This tool itself contains no remote issue writer or acknowledgement command. It never removes a candidate because a release disappears from a later poll.

Successful polls advance a heartbeat even when no release is found. An incomplete/malformed page, authentication/rate-limit error or exhausted resource budget leaves that source's earlier queue and successful heartbeat unchanged and records a fixed failure code. Other successfully scanned sources can advance independently. The process exits with failure if any selected source failed, rather than reporting “no updates.” Existing pending proposals can still appear in a failed-poll report; inspect its per-source errors and timestamps.

Limits are 20 pages of at most 100 releases per source, 200 total HTTP requests, a 180-second reader deadline, 15-second network timeouts, at most one short `Retry-After` retry (0–2 seconds), 500 candidates per source and 16 distinct observations per candidate. JSON byte/depth/node limits can bind earlier. Exceeding a limit stops visibly; no evidence is silently evicted. A later run retries discovery. Long retry delays and rate-limit resets are deferred rather than blocking indefinitely.

Local state writes use an exclusive cooperative lock, a comparison against the originally loaded content digest, a flushed temporary file and atomic replacement. A stale writer is rejected, not merged over newer work. This is a local filesystem protocol, not a remote branch transaction. A crashed writer may leave a `.lock`: inspect it and confirm no writer remains before removing it manually. Do not remove another active writer's lock. Review and commit accepted real state in repository history when appropriate; Actions caches are not durable queue storage.

There is no scheduled workflow, image provisioning, issue publication, advisory watchdog or compatibility-matrix promotion in this implementation. Manual dry-run results do not prove recurring monitor operation or notification delivery.

## State-health checks

[health.py](../../tools/compatibility/health.py) inspects a validated local state file without network access or writes:

```sh
python3 tools/compatibility/health.py --state config/backend-discovery-state.json
```

The empty seed reports `attention_needed` and exits 1 because nothing has been polled. Recent fixture data, source errors, future timestamps, changed inventory context, a successful GitHub heartbeat at least 48 hours old, or an unacknowledged candidate at least 7 days old also require attention. Queue age uses first observation time, so a fresh poll does not reset an old pending report. A mixed fixture/live queue cannot look healthy merely because the latest heartbeat says GitHub.

Exit 0 means only `observed_sources_ok` within `discovery_state_only` scope, 1 means attention is needed, and 2 means invalid input. `--backend` narrows the assessed sources; `--now` supplies a UTC timestamp for repeatable local checks. Counts, fixed reasons and one stable health-issue key are reported. No health issue is posted, no scheduler or notification delivery is verified, and no backend compatibility is inferred.

## Owner-only manual workflow

The [Backend compatibility discovery (dry run)](../../.github/workflows/backend-compatibility-dry-run.yml) workflow has only a manual trigger. From its reviewed `main` version, the maintainer selects **Actions → Backend compatibility discovery (dry run) → Run workflow → main**, then one backend. The default is Bichon. The assistant does not start or approve this run.

Both the job condition and Python runner require the original public repository/owner IDs, the owner actor and triggering account, `main`, and the first attempt. Private repositories, forks, other branches/accounts and reruns are refused. Retry with a new reviewed dispatch rather than rerunning an old attempt. A refusal names one fixed reason in the log: a discovery error code, one of the validator's fixed diagnostics, or only an error class; input values, paths and tokens are never printed. Checkout uses the run SHA without persisted credentials; the runner checks that the checkout matches that SHA before contacting GitHub. Only the predefined backend choices are accepted, with no input interpolated into shell commands.

The job uses the allowlisted standard `ubuntu-24.04` runner, a five-minute timeout, one serialized concurrency group and a contents-read token. It references no configured environment/repository secrets and has no signing access, write permissions, schedules, caches, uploaded artifacts, state commits or issue publication. Output is a bounded summary of the selected backend, counts, fixed error codes and state-health status. It does not copy upstream titles, tags, prose, raw responses or tokens. Errors and state-health concerns fail the job.

The selected source is assessed in memory for that run. The workflow does not save its next state or prove a continuously operating monitor; use reviewed durable state separately. Standard public-runner eligibility follows [GitHub's current billing rules](https://docs.github.com/en/billing/concepts/product-billing/github-actions); account paid-usage controls and recurring activation remain separate maintainer decisions.

Check the closed workflow policy locally:

```sh
python3 tools/compatibility/workflow.py --check-policy
python3 -m unittest discover -s tools -p 'test_backend_discovery_health.py'
```

The workflow uses JSON syntax, which is valid YAML, so the dependency-free policy checker can validate its complete structure. The existing Linux checks enforce the reviewed workflow shape and reject extra compatibility workflows, paid/self-hosted runners, write permissions, mutable actions, extra commands/inputs, cache/artifact steps or automatic triggers. Policy changes still require source review; this check is not protection against an unreviewed change to the policy itself. Host tests simulate the workflow boundary and do not substitute for the maintainer's first actual hosted run.
