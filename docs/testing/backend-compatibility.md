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

These validation commands read local JSON only. They do not fetch releases, start servers, contact an archive, create issues, enable schedules or change the supported-version matrix. The existing Linux checks also validate the inventory and untested example. No additional dependency is required.

The committed example is **unexecuted and untested**. Complete results constructed inside unit tests are fictional inputs for testing the validator, not backend evidence.

## Inventory fields

See [offline API contract comparison](#offline-api-contract-comparison) for the separate structural projection/comparison tool. It does not resolve this inventory's live execution or complete-contract identity requirements.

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

### Reviewed discovery baseline

The [fixed discovery baseline](../../config/backend-discovery-baseline.json) identifies 137 historical observations from the initial public release scan. It contains 63 Mail-Archiver, 16 Open Archiver and 58 Bichon entries. The discovery reader verifies a pinned digest. Missing or changed baseline data stops evaluation. A new checkout or an old release date never adds an entry automatically.

An observation counts as historical only if its backend, edition, release ID, first-seen timestamp and sole GitHub observation fingerprint match and it has no issue binding. Discovery, health and the independent snapshot show historical counts separately. Historical entries remain in saved state with their original reporting fields. They generate no proposal or overdue alert. An explicit report selection for one stops with `report_historical`. No issue is created or marked delivered. The classification makes no compatibility or security claim.

A changed observation returns to the normal queue, even after a later reversion, because the saved history retains distinct fingerprints. The original first-seen time still applies, so an old release that changes can require immediate attention. Newly discovered releases remain actionable even if they have older version numbers. Heartbeat, source, inventory and advisory checks still apply. To verify a refresh, check the save job and run the [independent snapshot](#independent-compatibility-snapshot) against current main. Earlier failed runs retain their original status.

The live reader does not yet obtain image identities. Injected snapshots can exercise observed digest changes, but those inputs are labelled fixture data. A resolved digest alone does not establish safe execution or compatibility.

Discovery and report delivery are separate. Every newly discovered candidate starts with no issue number and no reported fingerprint. Preparing a proposal never marks it delivered. The separate owner-operated reporting workflow can supply a verified issue number and acknowledged observation; unchanged polls then need no new proposal, while changed observations prepare an update to that same issue. The discovery tool itself contains no remote issue writer or acknowledgement command. It never removes a candidate because a release disappears from a later poll.

Successful polls advance a heartbeat even when no release is found. An incomplete/malformed page, authentication/rate-limit error or exhausted resource budget leaves that source's earlier queue and successful heartbeat unchanged and records a fixed failure code. Other successfully scanned sources can advance independently. The process exits with failure if any selected source failed, rather than reporting “no updates.” Existing pending proposals can still appear in a failed-poll report; inspect its per-source errors and timestamps.

Limits are 20 pages of at most 100 releases per source, 200 total HTTP requests, a 180-second reader deadline, 15-second network timeouts, at most one short `Retry-After` retry (0–2 seconds), 500 candidates per source and 16 distinct observations per candidate. JSON byte/depth/node limits can bind earlier. Exceeding a limit stops visibly; no evidence is silently evicted. A later run retries discovery. Long retry delays and rate-limit resets are deferred rather than blocking indefinitely.

Local state writes use an exclusive cooperative lock, a comparison against the originally loaded content digest, a flushed temporary file and atomic replacement. A stale writer is rejected, not merged over newer work. This is a local filesystem protocol, not a remote branch transaction. A crashed writer may leave a `.lock`: inspect it and confirm no writer remains before removing it manually. Do not remove another active writer's lock. Review and commit accepted real state in repository history when appropriate; Actions caches are not durable queue storage.

The manual tool does not schedule runs. The separate [compatibility cycle](#guarded-compatibility-cycle) can refresh history, report one release and compare a reviewed candidate. Running a local check does not establish notification delivery.

## Choosing a workflow

On reviewed `main`, the owner can use either of two Actions menus. For a routine check, run **[Backend Compatibility Monitor](../../.github/workflows/backend-compatibility-cycle.yml)** with its defaults. Read the summary. Jobs for other operations are skipped.

| Monitor operation | Backend | Optional action |
| --- | --- | --- |
| `preview` | all | Read the overall status without saving or publishing |
| `discovery` | one or all | **save** updates release history |
| `health` | one or all | **save** updates advisory history |
| `release` | one, with numeric `release_id` | **publish** delivers one release issue and verifies it |
| `incidents` | all | **publish** delivers or recovers the health issue |

Leave unused fields at their defaults. The workflow rejects unrelated options. Only Monitor has scheduled events. After any merge, review the new main commit and refresh the approved SHA before expecting scheduled jobs to run.

For a live adapter comparison, choose **[Backend Compatibility Test](../../.github/workflows/backend-compatibility-test.yml)**, select one backend and leave **mode** at **latest-reviewed** for its newest reviewed pin. This never fetches an arbitrary latest image. Use **baseline-control** to repeat the baseline. The version list is shared across backends. An incompatible selection fails before backend startup. Leave **publish** and **draft_matrix** off for a summary only.

For CLI dispatches, use the linked filenames with the same input names. Retired workflow filenames no longer accept dispatches.

## Guarded compatibility cycle

The [cycle workflow](../../.github/workflows/backend-compatibility-cycle.yml) registers two UTC cron events. **Scheduled jobs skip before runner allocation by default.** From the public repository's default branch, the owner can select **Actions → Backend Compatibility Monitor → Run workflow → preview** for a read-only preview. It checks all three release and advisory sources, prior runner usage and workflow availability. A manual preview never saves state, posts an issue or runs a backend. Check the summary even on failure.

To enable recurring work, verify repository visibility, standard hosted runner pricing, effective paid-usage blocking and notification settings first. Keep the controls unset if any are uncertain. The two non-secret repository variables below gate the original public repository, owner actor, first attempt and main branch. Only set them after reviewing the exact main commit.

| Variable | Effect |
| --- | --- |
| `MAILBURROW_FREE_ACTIONS_SHA` | Full approved main commit SHA. A new main commit pauses scheduled jobs until reviewed again. |
| `MAILBURROW_MONITOR` | `observe` saves both histories. `report` also delivers one pending release. `compare` also tests that release if it matches a reviewed pin and capacity permits. |

Remove either variable to stop future scheduled jobs. In-flight jobs may finish. A change to the scheduled actor can also cause skipped jobs. Confirm actual completed runs and use the [independent snapshot](#independent-compatibility-snapshot) outside Actions to detect missed schedules.

- Daily at 13:17 UTC the [runner](../../tools/compatibility/cycle.py) checks the seven-day usage estimate, polls all three backends and prepares bounded public metadata. A separate writer validates both proposals and saves them to their existing data branches. The two commits are independent. If one fails, check both branch heads before retrying.
- Reporting selects the oldest still-listed pending release from healthy sources. An issues-only writer creates or updates the managed discovery issue. A separate state writer verifies delivery before acknowledgment. Existing issue conflicts stop publication. Delivery acknowledges a release observation only.
- Comparison requires a stable GitHub observation with an exact reviewed release ID, tag and source commit. Only the pinned recipe determines images. One read-only comparison job runs after acknowledgment with independent cleanup. Unreviewed releases receive discovery reports only. After adding a pin for a previously reported release, or after a failed comparison, use the individual manual comparison. The cycle never drafts a matrix change or promotes support.
- Monday at 16:43 UTC a read-only check compares fresh feeds with saved heartbeats and queues. Previous unsuccessful runs appear as a warning and still count toward usage. Current health signals, incomplete checks and insufficient capacity still fail the weekly run. The cycle uses GitHub Actions failure notifications for scan, health, publication and comparison failures. Enable workflow failure notifications and verify arrival in the owner's account. A GitHub issue or failed run alone cannot prove receipt. Use the Monitor incidents operation for a durable health issue.
- Incomplete activity, disabled workflows and lack of headroom stop automation. The 120-minute rolling estimate reserves 13 minutes for the cycle and 25 more for a comparison. A reviewed candidate without that extra room remains pending. Estimates exclude the running cycle, unrelated CI and prior-window starts. They cannot enforce a billing limit.

The separate Open Archiver comparison emits fixed phase and stage diagnostics for recognized failures. Unrecognized child output stays private. The expiry probe allows two seconds after the database deadline for timestamp rounding and still requires the first expired read to return HTTP 401.

## State-health checks

[health.py](../../tools/compatibility/health.py) inspects a validated local state file without network access or writes:

```sh
python3 tools/compatibility/health.py --state config/backend-discovery-state.json
```

The empty seed reports `attention_needed` and exits 1 because nothing has been polled. Recent fixture data, source errors, future timestamps, changed inventory context, a successful GitHub heartbeat at least 48 hours old, or a pending report at least 7 days old also require attention. Queue age uses first observation time, so a fresh poll does not reset an old pending report. A mixed fixture/live queue cannot look healthy merely because the latest heartbeat says GitHub.

Exit 0 means only `observed_sources_ok` within `discovery_state_only` scope, 1 means attention is needed, and 2 means invalid input. `--backend` narrows the assessed sources; `--now` supplies a UTC timestamp for repeatable local checks. Counts, fixed reasons and one stable health-issue key are reported. No health issue is posted, no scheduler or notification delivery is verified, and no backend compatibility is inferred.

## Owner-only manual workflow

The [Backend Compatibility Monitor → discovery](../../.github/workflows/backend-compatibility-cycle.yml) operation runs manually. From its reviewed `main` version, the maintainer selects **Actions → Backend Compatibility Monitor → Run workflow → discovery → main**, then a backend or **all** (the default). **save** defaults to off. The assistant does not start or approve this run.

Both the job condition and Python runner require the original public repository/owner IDs, the owner actor and triggering account, `main`, and the first attempt. Private repositories, forks, other branches/accounts and reruns are refused. Retry with a new reviewed dispatch rather than rerunning an old attempt. The runner's refusal diagnostic contains one fixed reason: a discovery error code, one of the validator's fixed diagnostics, or only an error class. It does not echo input values, paths or tokens. GitHub separately logs step commands and environment values as described below. Checkout uses the run SHA without persisted credentials; the runner checks that the checkout matches that SHA before contacting GitHub. Only the predefined backend choices are accepted, with no input interpolated into shell commands.

The discovery job uses the allowlisted standard `ubuntu-24.04` runner, a five-minute timeout, one serialized concurrency group and a contents-read token. It references no configured environment/repository secrets and has no signing or write access. Output is a bounded summary for each selected backend, counts, fixed error codes and state-health status. It does not copy upstream titles, tags, prose, raw responses or tokens. Errors and state-health concerns fail the discovery job.

All three backend choices refer to public **GitHub release repositories**: Mail-Archiver, Open Archiver and Bichon Community. This discovers versions and metadata; actual mail API/adapter compatibility still requires separate disposable integration tests. No customer endpoint or archive credential is used. Standard public-runner eligibility follows [GitHub's current billing rules](https://docs.github.com/en/billing/concepts/product-billing/github-actions); account paid-usage controls and recurring activation remain separate maintainer decisions.

## Durable public discovery history

[state.py](../../tools/compatibility/state.py) reads reviewed history from the fixed `compatibility-state` branch in this public repository. Its root contains exactly one non-executable `backend-discovery-state.json` file. A missing branch starts a fresh, empty inventory-based state. Existing unexpected files, symlinks, malformed state, wrong blob identities or a nonpublic/wrong repository stop processing; the tool never replaces them with a guessed baseline. The ordinary application branch and its committed example seed are unchanged.

By default, each manual discovery run reads that history and prepares an in-memory update without saving it. To save, the owner explicitly selects the boolean **save** input. A separate, guarded `persist` job then receives contents-write permission for up to two minutes. The discovery job remains contents-read. This is a repository-scoped token grant; the fixed state branch/path constraints are enforced by reviewed code, not branch-scoped credentials. No new PAT, configured secret, signing environment, issue writer, schedule, cache or uploaded artifact is introduced.

The writer repeats the owner/public-repository/main/first-attempt/event-input and checkout checks. It requires the remote `main` SHA to still equal the reviewed run source. Only that run's selected backend set, inventory digest, original state head/content digest and next generation are accepted. A state transition must retain prior candidates, observation history, first-seen times and reporting acknowledgements; unselected sources cannot change. New candidates are unacknowledged, and fixture data cannot be published as live history.

A bounded compressed/base64 proposal passes through GitHub job outputs and a fixed environment variable. GitHub includes that proposal in the writer step's environment log, while masking `GITHUB_TOKEN`; neither program deliberately prints the proposal and no artifact is uploaded. Treat the proposal, logs and state branch as public. This is transport encoding, not encryption: the schema admits only public discovery metadata. Never add credentials, customer mail or private endpoints to the proposal. Encoded transfer is limited to 96 KiB, decoded proposal to 1 MiB and the persisted JSON file to 512 KiB, with existing depth/node limits also enforced. Invalid, replayed, wrong-run/source/inventory, future, truncated or over-15-minute-old proposals stop visibly. Missing output from a successful save-requesting reader fails publication rather than silently claiming a save.

New history is an orphan state-only commit, then a dedicated branch reference; subsequent commits parent the expected prior state head. A final head comparison plus a non-forced reference update rejects concurrent forward updates. Branch creation conflicts also fail. The code never force-updates or targets `main`, other branches, application files or workflows. GitHub supplies the automation commit identity. No application build, compatibility promotion or release is performed.

Valid source failures can also be saved when explicitly requested: their previous queues/successful heartbeats remain intact with a new fixed error record. The reader still fails the overall workflow, and a successful writer does not turn that failed poll green. Preparing or saving history never marks a proposed issue delivered. Discovery performs no issue publication. A separate reporting workflow is described below; neither workflow has a recurring schedule.

Mutation requests are not retried automatically. A failure can leave unreferenced Git objects, or an uncertain response after a reference update may mean the save completed. Inspect the state branch before starting a new reviewed dispatch; no token rotation, force update, history deletion or paid fallback is attempted. Local Git API tests simulate writes and concurrency; actual hosted read/save acceptance remains a separate owner-run check.

```sh
python3 -m unittest discover -s tools -p 'test_backend_durable_state.py'
```

Check the closed workflow policy locally:

```sh
python3 tools/compatibility/workflow.py --check-policy
python3 -m unittest discover -s tools -p 'test_backend_discovery_health.py'
```

The two compatibility workflows use JSON syntax, which is valid YAML, so the dependency-free policy checker can validate their complete structures. Existing Linux checks enforce both reviewed workflows and reject extra compatibility workflows, paid/self-hosted runners, permissions outside the explicitly gated writer stages, mutable actions, extra commands/inputs, cache/artifact steps or unreviewed triggers. Policy changes still require source review; this check is not protection against an unreviewed change to the policy itself. Host tests simulate the workflow boundary and do not substitute for a hosted run of the current source and selected mode.


## One-candidate manual reporting

[Backend Compatibility Monitor → release](../../.github/workflows/backend-compatibility-cycle.yml), implemented by [report_workflow.py](../../tools/compatibility/report_workflow.py) and [report.py](../../tools/compatibility/report.py), is separate from discovery. It supports Mail-Archiver, Open Archiver and Bichon, one selected backend and **one exact numeric upstream release ID** per dispatch. The ID comes from that backend's candidates in the [saved public state](https://github.com/Kuncarlos91/MailBurrow/blob/compatibility-state/backend-discovery-state.json); it is different from a version tag or issue number. It never drains the historical backlog in one run.

From reviewed main, choose **Actions → Backend Compatibility Monitor → Run workflow → release → main**, select the backend, enter its saved release ID, and leave **publish** off. This default preview reads saved state and renders the exact proposed public issue without posting or acknowledging anything. It requires a live-origin successful source poll less than 48 hours old, no source error, and the selected release seen in that latest poll. Refresh discovery first if this check fails. Fixture data, missing releases, stale/future polls and arbitrary URLs/identifiers are refused. The assistant does not dispatch or approve the workflow.

After reviewing the preview, the owner may start a **new** first-attempt dispatch on reviewed main with the same backend/ID and explicitly enable publication. Reruns, other actors/branches/repos and private repositories are refused by the same ID/event/checkout guards as discovery. No input is interpolated into shell commands. Both workflows share one non-cancelling repository concurrency group.

| Stage | Repository token permissions | Maximum time | Role |
| --- | --- | --- | --- |
| Preview | contents read | 2 minutes | Validate the saved candidate; render one issue and a bounded plan |
| Report, explicit opt-in | contents read, issues write | 3 minutes | Create, update or recover one managed issue; read it back and produce a receipt |
| Acknowledge, after a successful opted-in report | contents write, issues read | 2 minutes | Independently verify that issue and persist only the selected reporting binding plus state generation |

These are repository-scoped grants. Reviewed route/payload checks restrict issue writes to this repository's issue title/body and state writes to the existing fixed data branch/path. No job combines issue-write and contents-write permission. Checkout never persists credentials; actions remain pinned, runners standard public Linux, and no secret, signing environment, cache, artifact upload, upstream execution or schedule is introduced.

Issue identity is the backend/edition/release ID marker, with a fixed normalized title. The body includes validated tag/pin/digest fields, public upstream and run references, and an explicit **untested** status. Raw upstream titles, prose and response URLs never become issue content. The issue describes only the discovery check. Independent sampled tests can exist for the same release. The previously acknowledged report retains its original wording only when the exact pinned body digest, delivery binding and original template match. New reports use the current template. No assignee, comment, label, close or reopen operation is performed.

Before any issue mutation, the reporter completely enumerates open and closed repository issues, including potential marker/title collisions. It allows at most 20 pages of 100 records and refuses incomplete, malformed or repeated pages. More than one match, a non-automation author, a PR, a wrong repository, a closed/locked issue, a missing previously bound issue, or an edited managed title/body stops visibly. It verifies the canonical body against known observation history before updating the same issue. Put human context in issue comments; the automation manages the title/body only.

A successful report is read back before emitting a receipt. The separate acknowledgement job re-reads the issue with issues-read permission and checks identity, automation author, canonical body, selected observation and body digest. It binds the same run/attempt, source, inventory, selected candidate, original state head/content digest and 15-minute plan lifetime. Missing, tampered, stale or wrong-run output fails rather than claiming delivery. Public base64 plans/receipts are capped at 16 KiB each and can appear in GitHub environment logs; they contain no credentials, customer mail or private endpoints.

Only after that proof can the acknowledgement advance the state generation and selected candidate's issue number/reported fingerprint. Candidate data, observations, other reporting entries and poll timestamps are preserved. It reuses the fixed one-file state tree and non-forced head/content comparison. The discovery job still cannot acknowledge reports. Repeating an unchanged, already acknowledged report is a no-op. If a prior publication succeeded but acknowledgement failed, a fresh owner dispatch can find and verify that issue before acknowledging it, without posting another one. Changed metadata updates the existing managed issue and acknowledges only the verified current observation.

GitHub issue writes and Git state writes are separate API transactions. There is no atomic issue uniqueness or title/body compare-and-swap API: serialization, full scans and pre-write checks prevent duplicates from this normal workflow, but cannot guarantee uniqueness or preserve simultaneous external edits against other writers. Mutation requests are never retried automatically. On a timeout, cancellation, rejected response or acknowledgement failure, inspect the managed issue and state before another dispatch; an issue/reference update may already have completed. Do not blindly repeat a create, remove markers or force state. The unacknowledged queue stays visible until verified acknowledgement. Hosted creation, update, recovery and notification delivery remain owner-run acceptance checks; local simulated API tests do not establish them.

```sh
python3 -m unittest discover -s tools -p 'test_backend_release_reporting.py'
python3 tools/compatibility/workflow.py --check-policy
```


## Read-only advisory and monitor-health snapshot

[Backend Compatibility Monitor → health](../../.github/workflows/backend-compatibility-cycle.yml) runs [monitor.py](../../tools/compatibility/monitor.py) manually on reviewed main. Choose one backend or **all** (default) using **Actions → Backend Compatibility Monitor → Run workflow → health**. The same owner/public-repository/main/first-attempt/checkout guards apply. Its default read job uses standard Ubuntu 24.04, a five-minute timeout, contents-read/actions-read permissions and the same concurrency group as discovery/reporting. Saving advisory history defaults off and enables only the separate writer described below. This operation rejects publication and uses no configured secret, signing access, schedule, artifact upload or cache. The assistant does not dispatch or approve it.

The report combines saved [discovery-state health](#state-health-checks), the availability of the two compatibility workflows, and a fresh published-advisory snapshot from each selected backend's fixed public repository. Actions-read permits only the workflow-metadata reads used here; no dispatch, enable/disable, rerun, logs or artifact API is called. A disabled/missing/malformed/unavailable workflow becomes a visible health concern; this manual health check does not assess cycle activation.

[advisories.py](../../tools/compatibility/advisories.py) uses GitHub's [published repository advisory API](https://docs.github.com/en/rest/security-advisories/repository-advisories#list-repository-security-advisories), with `state=published`. It first verifies the allowlisted upstream repository is public and matches its expected name. Draft/closed/unpublished records, wrong-repository URLs, malformed identities and future timestamps are refused before their content can reach the report. A 404, authentication/rate-limit error, exhausted budget or malformed/incomplete feed is a failure, never an empty successful result. Other selected sources still report independently.

Pagination uses documented `after` cursors from bounded Link headers, not release-style page numbers. A next-link must identify `api.github.com`, the expected owner/repository route or its verified numeric repository alias, and the exact published/per-page/sort/direction controls. Only the opaque cursor is extracted; requests are reconstructed on the allowlisted route and never follow the returned URL. Repeated IDs/cursors, empty continuation pages, a full page without a next cursor, more than five pages or more than 200 records per backend fail closed. Headers are capped at 8 KiB/16 Link fields. The existing byte/request/deadline/TLS/no-redirect transport bounds apply; only short bounded GET rate-limit retries are allowed.

Normalized observations expose GHSA/CVE identity, severity, publication/update/withdrawal times, affected-entry count, metadata completeness and a metadata hash. Package/range/patch fields are treated as opaque, bounded metadata for hashing; no version-range matching or edition applicability is inferred. Raw titles, descriptions, package/range text, authors and response URLs are not retained in the normalized result or rendered. Public advisory links are constructed from the allowlisted repository and validated GHSA ID. Missing ranges or unknown severity require review, and withdrawal is recorded without automatically resolving an alert. Every observed advisory remains `review_required`.

The summary displays at most ten advisory IDs per source, with total counts and a visible truncation notice; every normalized observation still contributes to the signal. An empty published feed means only that the inspected repository endpoint returned no advisories. Unpublished advisories, disclosures elsewhere, global/package databases and other editions are outside this coverage. Neither `observed_checks_ok` nor successful HTTP reads establish vulnerability absence, affected-version safety or mail API compatibility.

Stale/future/fixture/error discovery state, overdue reports, non-live advisory data, advisory-source failures, advisory review or unavailable workflows produce `attention_needed` and a failed job. Otherwise it reports `observed_checks_ok` within its limited snapshot scope. A stable proposal key, `backend-compatibility-monitor-health`, and fingerprint summarize meaningful observed signals; check time and ordinary heartbeat age do not churn that fingerprint before a health threshold changes. The proposed action is `create_or_update` or `none`, always with `published=false`. Fixed diagnostics and bounded public summaries avoid raw response/error output.

The read job compares published observations with saved advisory history and prepares an in-memory update; only an explicit save choice persists it. It does **not** create/update a health issue, acknowledge alerts, verify notification arrival or run a scheduled watchdog. Deterministic proposal identity is groundwork for later incident deduplication, not proof of delivery. Existing release-discovery state, candidate issue acknowledgements and supported-server claims remain unchanged. Before recurring activation, complete the remaining advisory-history/alert/delivery acceptance and effective paid-usage controls.

```sh
python3 -m unittest discover -s tools -p 'test_backend_monitor.py'
python3 tools/compatibility/workflow.py --check-policy
```


## Durable advisory history and change comparison

[advisory_history.py](../../tools/compatibility/advisory_history.py) reads the fixed public `compatibility-advisories` branch, containing exactly one non-executable `backend-advisory-state.json`. This is separate from the existing release-discovery branch/file. There is no caller-supplied target branch or path. Each client/store has one reviewed fixed target; original discovery clients cannot use advisory routes/paths, or vice versa. Both retain the public repository/owner identity, blob/hash/schema and one-file-tree checks.

A missing advisory branch starts an empty generation-0 history for all three known sources. Unexpected files, symlinks, invalid state or wrong identities stop processing rather than replacing history with an empty baseline. Observations retain validated public advisory identifiers, severity/timestamps, metadata hashes/completeness, source/inventory context and the explicit `review_required` assessment. Raw prose and opaque package/range text are not stored.

The read job reports new IDs, changed current observations, withdrawal transitions, reappearances and advisories no longer listed by a complete poll. First-seen times and previous distinct observations are preserved; unchanged polls reuse the same observation. Presence history records disappearance/reappearance separately from metadata, so a missing row is never silently deleted or interpreted as resolved. Withdrawal also keeps the advisory review-required. Failed/incomplete polls retain the previous successful heartbeat, observations and presence records, adding a fixed error instead of treating the feed as empty. Unselected sources remain identical.

The health signal includes retained advisory IDs/current fingerprints and presence. A previously observed advisory still needs review when a later complete feed is empty. Ordinary last-seen/poll times and state generations do not change the stable incident fingerprint by themselves. Inventory/provenance, metadata or presence changes remain visible. This is observed history/change detection; it does not determine which installed version/edition is affected or acknowledge human review.

To persist, the owner starts a new first-attempt **Backend Compatibility Monitor → health** run on reviewed main, selects the sources, and explicitly enables **save**. The reader remains contents-read/actions-read. A separate guarded two-minute `persist` job receives contents-write only, with no issues/actions write, configured secret, signing access or artifact/cache path. The token is repository-scoped; target limits are enforced by reviewed code, not branch-scoped credentials. Saving defaults off. The assistant does not start or approve the run.

The same-run compressed public proposal contains bounded normalized polls, selected backend set, source/run/attempt, inventory, creation time and original advisory head/content digest. It is not an arbitrary replacement state. The writer independently reads and validates that original history and recomputes the deterministic append-preserving update. Wrong-run/source/inventory/selection, stale/future/over-15-minute proposals and fixture-origin publication are refused. Transfers use job outputs and a fixed environment variable, capped at 96 KiB encoded/1 MiB decoded, and can appear in public environment logs. No credentials, private endpoints or customer data belong in them.

Persisted advisory state is capped at 512 KiB, 200 retained IDs per backend, 16 distinct metadata observations and 16 presence transitions per ID, plus JSON depth/node bounds. Exhaustion fails visibly without pruning history. A new branch receives an orphan data-only commit; later commits parent the expected previous advisory head. Source/head/content comparisons and non-forced updates reject stale/concurrent forward writes. Main, application files, release-discovery history and issue acknowledgements are never advisory write targets. GitHub supplies the automation commit identity.

A valid failed-source snapshot may be saved when explicitly requested, retaining its previous observations with the new error; the failed monitor still leaves the overall workflow red. Missing output from a successful save-requesting reader fails the writer rather than claiming a save. Mutation requests are never retried automatically. If publication stops after a network/rejection/cancellation, inspect the advisory branch before a fresh dispatch: orphan Git objects or a completed but uncertain ref update may exist. No forced overwrite or automatic rollback is attempted.

Logs also expose a bounded JSON record of validated backend selectors, per-feed counts/completeness/error codes, prior/proposed generations, save choice and overall status. This permits checking coverage through job logs without raw advisory text. Hosted persistence/comparison acceptance remains an owner-run check of the new source. Schedules remain off; incident publication requires the separate explicit choice below.

```sh
python3 -m unittest discover -s tools -p 'test_backend_advisory_history.py'
python3 tools/compatibility/workflow.py --check-policy
```

## All-backend health incident delivery

[Backend Compatibility Monitor → incidents](../../.github/workflows/backend-compatibility-cycle.yml), implemented by [incident_workflow.py](../../tools/compatibility/incident_workflow.py) and [incidents.py](../../tools/compatibility/incidents.py), is a separate manual operation. It always assesses Mail-Archiver, Open Archiver and Bichon together so a partial check cannot close an all-backend incident. Discovery and advisory data are read only in this workflow; use their separate saving controls to advance those histories.

From reviewed main, choose **Actions → Backend Compatibility Monitor → Run workflow → incidents → main** and leave **publish** off. The default preview reads all three public advisory feeds, discovery/advisory/health history and the Monitor and Test workflow metadata. It emits only normalized counts, fixed reasons/errors, public source/run context and a stable signal fingerprint. No issue or state write occurs. The assistant does not dispatch, rerun or approve this workflow.

After reviewing it, the owner can start a **new** first-attempt dispatch on reviewed main with publication explicitly enabled. The same exact public repository, owner/sender/triggering-account, main, source-checkout and closed-policy guards apply. Publication is off by default. The four monitoring workflows share the non-cancelling concurrency group; no event input is interpolated into shell commands.

| Stage | Repository token permissions | Maximum time | Role |
| --- | --- | --- | --- |
| Preview | contents read, actions read | 5 minutes | Recompute all-source health and produce a bounded same-run plan |
| Publish, explicit opt-in | contents read, issues write | 3 minutes | Create/update/close/reopen one managed health issue and independently read it back |
| Acknowledge, after successful publication | contents write, issues read | 2 minutes | Independently verify the issue again and append its delivery on the fixed health data branch |

No job combines contents-write and issues-write. Grants are repository scoped; fixed code routes/payloads narrow their use. Standard Ubuntu 24.04, pinned credential-free checkout, public metadata only, and no configured secrets, signing environment, caches, artifacts, backend execution, external integrations or schedule are used.

The fixed issue title is **Backend compatibility monitor health**, with a dedicated versioned marker and canonical bounded JSON summary. Full enumeration of open/closed issues is limited to 20 pages of 100 records. Incomplete/duplicate/malformed scans, collisions, PRs, wrong repository/automation author, locked issues, noncanonical bodies, mismatched state and a missing/replaced previously bound issue stop visibly. Keep human context in comments; automation owns the title/body/state. A manually closed active incident or manually reopened recovered incident is refused rather than silently overriding that action. Bot authorship/canonical formatting are identity checks, not cryptographic signatures; repository writers and simultaneous external issue edits remain outside the concurrency guarantee.

A new attention signal creates one issue. Changed signals update that issue; an unchanged signal posts nothing and creates no acknowledgement commit. When every observed check recovers, the existing issue closes; later attention reopens the same issue. A healthy first check creates neither an issue nor a data branch. Recovery concerns only this limited health scope. Published/retained advisory attention remains review-required, including a count retained by a prior verified incident before advisory history was separately saved. It cannot be automatically cleared by an empty feed or withdrawal. If an unacknowledged issue is the only surviving advisory observation and a later poll would erase that review attention, publication refuses and leaves the issue intact for inspection. Human advisory-review acknowledgement is not implemented.

GitHub delivery is recorded only after a separate issue read verifies identity, canonical content, signal and body digest. The fixed target is `compatibility-health/backend-health-state.json`, a regular `100644` file alone in its tree; first creation is an orphan data-only commit. The ledger retains up to 64 distinct verified deliveries, issue identity and a generation. It refuses capacity exhaustion without pruning. Its schema/size bounds and the shared one-file non-forced commit protocol reject invalid/stale writes; discovery, advisory history, candidate issue acknowledgements, main and application files are not write targets.

Plans/receipts bind source, inventory, run/first attempt, all three saved heads/content digests and a 15-minute lifetime. The writer recomputes health from normalized polls and the re-read snapshots, rather than accepting arbitrary replacement state or issue prose. Compressed public outputs are bounded to 96 KiB encoded/1 MiB decoded, with room checked for the receipt before publication; they may appear in environment logs. Issue bodies are capped at 12 KiB and job summaries at 16 KiB. Upstream prose, opaque ranges and credentials are not rendered. Ledger storage is capped at 512 KiB; JSON complexity limits can bind earlier.

An attention result leaves preview and the overall workflow failed even when issue delivery succeeds. The guarded publish/acknowledge jobs can still execute after a valid attention plan; missing preview output cannot claim success. A fresh owner dispatch can recover an interrupted create/update/acknowledgement by verifying the existing issue. GitHub issue writes and Git ref writes are separate, lack an atomic cross-service transaction and cannot preserve simultaneous external edits by CAS. Mutations are never retried automatically. After a timeout/cancellation/refusal, inspect the issue and health branch before a fresh dispatch; a completed issue/ref write or orphan Git objects may exist. Do not force refs, delete markers or blindly repeat creation.

**Verified delivery to GitHub does not prove an owner received a notification.** GitHub subscriptions/issue participation and workflow-failure notifications remain user-controlled; no assignee, mention, subscription, comment or external email/chat action is added. Confirm actual arrival separately. Failures before a valid preview plan cannot report themselves through this publisher; this manual workflow supplies no independent watchdog or recurring heartbeat. Schedules remain off and no mail API/adapter compatibility or supported-version change is established.

```sh
python3 -m unittest discover -s tools -p 'test_backend_health_incidents.py'
python3 tools/compatibility/workflow.py --check-policy
```

## Offline API contract comparison

[contracts.py](../../tools/compatibility/contracts.py) reads local OpenAPI 3.0/3.1 **JSON** and compares only the operations in the inventory. It uses Python's standard library and performs no network access, schema download, upstream code execution, server provisioning, issue/state write or workflow dispatch. YAML input is refused; convert only reviewed public schemas separately. Existing Python test discovery runs the synthetic comparator regressions; no workflow or schedule is added.

[Profiles](../../config/backend-contract-profiles.json) pin reviewed release source commits, source paths/input SHA-256, explicit path mappings and consumed response-field names. The bundled projections contain structural facts and digests, without copying raw exports, upstream implementation, descriptions, examples, enum literals, defaults or pattern strings. Snapshot metadata binds the profile/inventory/input hashes and recomputes its own projection digest. These hashes identify reviewed inputs; they are not signatures or independent proof of provenance for edited metadata. Direct source review remains necessary.

| Backend | Reviewed source | Bundled projection | Current schema coverage gaps |
| --- | --- | --- | --- |
| Mail-Archiver 2611.2 | [`doc/assets/openapi-v1.json` at `d236968`](https://github.com/s1t5/mail-archiver/blob/d236968bcc55818d483064c81d45acd2d91ebf50/doc/assets/openapi-v1.json) | [Mail-Archiver](../../config/backend-contracts/mail-archiver.json) | Recursive folders are bounded rather than expanded indefinitely; the attachment 200 response omits content/schema. The attachments statistics field is documented |
| Open Archiver 0.6.2 | [`docs/api/openapi.json` at `1903f17`](https://github.com/LogicLabs-OU/OpenArchiver/blob/1903f17ef46296d41265ea4769086e32b13d9af9/docs/api/openapi.json) | [Open Archiver](../../config/backend-contracts/open-archiver.json) | Missing consumed preserve-original policy and raw message fields; generic search hits lack consumed field detail |
| Bichon 2.4.2 Community | [Generated export route at `9336676`](https://github.com/rustmailer/bichon/blob/9336676dfde8145e8d78a7a0afd5a95a9093541c/crates/server/src/rest/mod.rs) | [Bichon](../../config/backend-contracts/bichon.json) | All seven operation IDs now have runtime-generated structural facts. Middleware authentication is undocumented; composed account fields remain unsupported |

Open Archiver's reviewed schema uses `/v1/...`, while the app uses `/api/v1/...` through its [frontend proxy](https://github.com/LogicLabs-OU/OpenArchiver/blob/1903f17ef46296d41265ea4769086e32b13d9af9/packages/frontend/src/routes/api/%5B...slug%5D/%2Bserver.ts). Its profile explicitly adds `/api` for comparison. No schema-provided server URL is fetched or treated as a deployment instruction. Path placeholders are matched by position, so renaming `{id}` alone does not imply a changed URL.

From the repository root:

```sh
# Reports all three bundled baselines; exit 1 is expected for the gaps above.
python3 tools/compatibility/contracts.py baselines

# Extract a bounded structural projection from a reviewed public local file.
python3 tools/compatibility/contracts.py extract --backend mail-archiver --input /tmp/reviewed-schema.json

# Compare a local candidate with its bundled baseline.
python3 tools/compatibility/contracts.py compare --backend mail-archiver --input /tmp/candidate-schema.json

# Or explicitly compare two local raw schemas, including synthetic fixtures.
python3 tools/compatibility/contracts.py compare --backend bichon --baseline /tmp/baseline-schema.json --input /tmp/candidate-schema.json
python3 -m unittest discover -s tools -p 'test_backend_contracts.py'
```

`extract` writes normalized JSON to stdout only; it does not overwrite a file. It includes structural field identifiers, so use reviewed public schema files, never customer exports. Candidate bytes matching a pinned baseline or reviewed generated-source digest are labelled `reviewed_source`; different bytes are `local_unverified`, and missing bundled schemas are `unavailable`. These labels do not certify correctness, licensing/privacy review or an installed server's behavior.

The comparator distinguishes request acceptance from response guarantees: newly required inputs, narrowed request types/enums/bounds, removed response fields/guarantees and widened response types/enums/bounds can be potential breaking signals. Changed auth alternatives/headers/scopes are flagged. Optional new query/header/cookie parameters are additive. New response fields, formats/patterns/defaults, documentation, serialization, error envelopes and headers require review rather than implying harmlessness. The tool hashes pattern strings without executing them. Classification is conservative and may require human interpretation; it is not a full JSON Schema inclusion solver.

Every report contains `compatibility: untested` and `requires_live_tests: true`. Outcomes are `potential_breaking`, `review_required`, `additive` or `no_structural_change`; the last two describe observed structure only. Missing schema/operation/consumed fields, unsupported vocabulary, recursive references and unbounded objects keep review visible even when the two inputs are identical. Changes to unrelated admin routes or examples do not churn selected operations. Absence of a committed document or a documentation gap does not prove a server regression.

Inputs are bounded to 1 MiB, depth 40 and 20,000 JSON nodes; duplicate members/nonfinite numbers and malformed roots are refused. Only same-document `#/components/...` references in the supported schema/parameter/body/response/security/header containers are permitted, with bounded dereferencing/expansion. No URL/file reference or external example is fetched. Schemas that cannot be fully expanded remain unknown; invalid/missing references are refused. Limits are 24 expansion levels, a 12,000-node expansion budget and 4,000 facts per operation, 128 findings per comparison and 512 KiB normalized output. Capacity exhaustion fails without silently dropping findings.

Reports use fixed operation IDs/reason codes and hashed change locations, not raw upstream prose or values. CLI exit 0 means extraction or an additive/unchanged structural comparison; exit 1 means review/potential breaking signals; exit 2 means refused input. The baseline command intentionally exits 1 today for documented gaps. Nothing advances a release queue, advisory review, support matrix, execution identity or complete-contract digest. The typed expectations below provide a separate reviewed fallback. The reviewed Bichon captures below add documentary coverage; role/isolation/semantic checks and actual Dart-adapter/live-server tests remain separate requirements.

### Reviewed generated Bichon comparison

The profiles pin the generated JSON from **`/api-docs/spec.json`** on the recipe's five reviewed Community Linux/amd64 images. The [2.4.2 baseline](../../config/backend-contracts/bichon.json), [2.4.6](../../config/backend-contracts/bichon-2.4.6.json), [2.4.8](../../config/backend-contracts/bichon-2.4.8.json) and [2.4.9](../../config/backend-contracts/bichon-2.4.9.json) contain normalized facts only. Raw exports, examples and upstream prose are not bundled. Each source record binds the version, reviewed source commit, immutable image manifest, raw byte count/SHA-256, fixed snapshot filename and expected projection digest. Identities must match the existing [disposable recipe](../../config/bichon-disposable-recipe.json). Source/image correspondence remains reviewed metadata, not independent build attestation.

```sh
# Each comparison uses two bundled projections. Exit 1 preserves review findings.
python3 tools/compatibility/contracts.py reviewed-pair --backend bichon
python3 tools/compatibility/contracts.py reviewed-pair --backend bichon --candidate 2.4.8
python3 tools/compatibility/contracts.py reviewed-pair --backend bichon --candidate 2.4.9

# Re-extract a separately reviewed local export; matching bytes must reproduce
# the pinned projection. Different bytes remain local_unverified.
python3 tools/compatibility/contracts.py extract --backend bichon --input /tmp/reviewed-bichon-schema.json
```

The raw 2.4.2 export is 339,758 bytes with SHA-256 `fb4693cadf791318fa697e64be704980f3945397a9c1af8405c293fd83b38617`; 2.4.6 is 346,690 bytes with SHA-256 `47e3a7a8643a8eb6fa66ee58f196212870ea44b4fec80833d84879e95cb53048`. The 2.4.8 and 2.4.9 exports are 347,865 and 348,774 bytes respectively. The [profiles](../../config/backend-contract-profiles.json) pin each raw hash separately. Those four exports yield the same 962 selected facts across seven operation IDs, projection SHA-256 `5a5eb1fff3a936b6d6424598d43c1eb35de60f67ce991581fa3e73ad177f05c9`. The comparison reports **nine review findings**, zero additive signals and zero potential breaking signals: seven undocumented app-authentication findings and two account-schema composition/type gaps. Identical selected structure does not establish semantic equivalence or compatibility. The schema includes extra account fields even though the app does not consume them; their unsupported compositions remain visible.

The 2.5.0 export is 355,755 bytes. Its comparison against 2.4.2 reports nine review findings, with zero additive signals and zero potential breaking findings in the selected operations. [Normalized 2.5.0 projection](../../config/backend-contracts/bichon-2.5.0.json)

Media selection accepts exact JSON and the observed JSON `charset=utf-8` parameter, including token casing, whitespace and quoted UTF-8 spelling. Request, success and error bodies use the same selection. Original media spellings remain hashed facts, so changes still require review. Competing variants for one media type, malformed bounded syntax and duplicate parameters are refused. Other JSON parameters/charsets remain unsupported with no guessed body projection; wildcard or vendor `+json` types are not treated as JSON, and binary media matching is not broadened.

`reviewed-pair` is offline and reads no arbitrary snapshot path. It refuses mismatched identity/profile/source/projection metadata and rehashed fact edits that disagree with the pinned projection. Matching hashes are checkout integrity checks, not signatures: review changes to pins and facts together rather than refreshing them automatically. The offline command itself does not capture a running server or execute Docker/Dart. The disposable recipe below separately captures and verifies the same fixed export during each fresh server phase. Unknown future exports require source/identity review before adding another pin.

The typed response audit can now inspect documented Bichon fields; its remaining Bichon finding is unexecuted binary transport. That narrower audit does not assess middleware authentication, unused composed fields or complete semantics; the nine structural review signals remain. All results retain `compatibility: untested` and require live tests. No support matrix, durable discovery state, inventory execution identity or complete-contract pin changes.

## Typed consumer expectations and fictional samples

[consumer.py](../../tools/compatibility/consumer.py) checks local fictional request/response pairs against [reviewed typed expectations](../../config/backend-consumer-contracts.json). All 19 inventoried operation IDs are represented: seven Mail-Archiver, five Open Archiver and seven Bichon. Browse and search may share a wire route. The [38 bundled samples](../../test/fixtures/compatibility/consumer-samples.json) include one accepted and one refused example per operation; missing either outcome prevents a passing fixture report. Existing Python test discovery also covers boundary values, fallback rules, isolation checks and source drift.

```sh
python3 tools/compatibility/consumer.py fixtures
python3 tools/compatibility/consumer.py fixtures --backend bichon
python3 tools/compatibility/consumer.py fixtures --input /tmp/fictional-consumer-samples.json
python3 tools/compatibility/consumer.py audit
python3 -m unittest discover -s tools -p 'test_backend_consumer.py'
```

`fixtures` exits 0 only when every selected fictional case matches its expected outcome, 1 for mismatches, and 2 for refused inputs. Reports name their selected backends and always retain `compatibility: untested` and `requires_live_tests: true`. An accepted sample means the Python expectation model accepted that sample. It does not mean Dart ran, a server returned those bytes, authentication worked, or a supported-version result was obtained. The typed model is deliberately conservative; it does not reproduce every tolerated Dart value or decode behavior.

The contracts were manually reviewed against six Dart files at public adapter revision `28be89eb0ab45bc7f1deecbcb4dc4d060f607b3a`. Each file has an LF-normalized SHA-256; CRLF checkout conversion is allowed, but any other change refuses fixture/audit execution until the expectations and pins are reviewed together. Per-backend digests bind the definitions, operations and source references; the inventory digest also must match. These are integrity checks within the checkout, not signatures or independent provenance verification. Do not automatically refresh hashes to silence drift.

Upstream references record immutable commit, path, Git blob and source-byte SHA-256 identities at the same reviewed releases as the OpenAPI profiles. Mail-Archiver's recursive folder DTO and file-response controller, Open Archiver's ingestion/archive/search/email types, and Bichon's account/mailbox/attachment/envelope/content/search/pagination sources supplied additional review context. Only references and hand-reviewed expectations are committed. The tool never fetches or executes those sources. Bichon's expectations remain a separate consumer model; its unavailable upstream schema is preserved unchanged.

Requests describe wire `path`, `query`, optional JSON `body`, and limited local `context`. They accept no server URL, headers or credentials. Queries use wire strings; Bichon search uses its read-only POST body. The checks cover required fields, types/nullability, page/count/date ranges, recursive folder bounds, selected account/mailbox identity, regular-versus-inline attachment handling, Open Archiver Buffer byte types, and known attachment handles. They do not prove request generation, literal-search escaping, MIME parsing, server permissions, complete paging or search semantics. Open Archiver's account expectation requires a known boolean preserve-original policy for the safe-read workflow; the actual account-list adapter can still display a source with unknown policy while refusing to open its mail. Message checks require an explicitly false policy.

Attachment responses use **synthetic transfer metadata**, not purported server JSON: HTTP status, declared content length and a fictional received-byte count. Open Archiver/Bichon expected sizes come from the request's remembered-handle context, so a response cannot choose its own expected size. Mail-Archiver does not supply that expected-size context. This descriptor does not exercise real bytes, streaming, cancellation, redirects, temporary files or transport limits.

`audit` compares typed JSON response expectations with the bundled OpenAPI projections. Missing fields, undocumented required presence, wider declared types, recursive checks, unavailable schemas and unexecuted binary transport stay visible as review signals. It checks neither wire query strings against parsed OpenAPI number types nor conditional behavior against upstream execution. It always exits 1 with `review_required` and `reviewed_source_only`, including when no documentary mismatch is found. These signals are documentation/expectation differences, not proven server failures.

Inputs use only the bounded bundled expectation vocabulary and named local references; arbitrary schemas, URLs and executable patterns are refused. Limits are 1 MiB, 20,000 JSON nodes and depth 96 (to represent the app's bounded recursive folder trees), with 128 cases per backend, 256 audit findings and 96 KiB output. Duplicate members/nonfinite numbers are refused. Errors and mismatches use fixed codes and hashed locations/case IDs, never sample values or filenames. Use fictional data only. No network access, server execution, remote writes, workflow dispatch, schedule, execution-pin promotion or supported-version change occurs.

## Open Archiver isolated bootstrap preflight

[open_archiver_preflight.py](../../tools/compatibility/open_archiver_preflight.py) explicitly starts a fresh empty **Open Archiver 0.6.2** stack, then repeats it as an identical-image bootstrap control. Its [closed configuration](../../config/open-archiver-disposable-preflight.json) pins five Linux/amd64 manifests/config identities: app, PostgreSQL **17.12**, Valkey **8.1.12**, Meilisearch **1.38.2** and curl **8.23.0**. Python and a Linux/amd64-capable Docker daemon are required; no host Node/Flutter installation or existing archive credentials are needed.

```sh
# Offline preview by default. Only --run pulls images and starts containers.
python3 tools/compatibility/open_archiver_preflight.py
python3 tools/compatibility/open_archiver_preflight.py --run
python3 -m unittest discover -s tools -p 'test_open_archiver_preflight.py'
```

The app manifest `sha256:deb0b5c8b19a075b8f148443317fa3b8e99fa4e8f6892091a3574e59e3de6332` was resolved from the published short-source tag for reviewed [source `1903f17`](https://github.com/LogicLabs-OU/OpenArchiver/tree/1903f17ef46296d41265ea4769086e32b13d9af9). The image has no revision label. Startup therefore also checks exact packaged `package.json`, entrypoint and migration-journal hashes, release 0.6.2 and Node **22.23.4**. These sampled content/metadata checks establish the reviewed association, not independent source-to-binary build attestation. Other images' platform/config/version metadata and actual database/cache/search/curl binary versions are checked. Dependency pins describe this disposable environment and are not retrospectively assigned to the released app's earlier test.

The database has network none and loopback-only listening. The other four containers join exactly that owned namespace, with no outside network, published ports, host/socket mounts or persistent volumes. All use explicit nonroot users, read-only roots, dropped capabilities, no-new-privileges, disabled healthchecks/logs/core dumps and bounded CPU/memory/process resources. Scratch/data paths are private bounded tmpfs; the curl helper has no mounts. Runtime inspection verifies isolation and resource limits. Docker proxy defaults are explicitly emptied. Only newly generated database/cache/search/encryption/JWT material enters the app and dependency processes; customer/server/signing credentials are not forwarded.

The vendor's normal entrypoint and startup command run its migrations and services. The preflight checks nine groups per fresh phase: PostgreSQL readiness/version, authenticated Valkey AUTH/PING readiness, Meilisearch health/version, app asset identity, all **47 migrations**, unauthenticated refusal directly on backend `/v1/ingestion-sources`, the same refusal through frontend `/api/v1/ingestion-sources`, invalid-key refusal through that proxy, and zero ingestion sources/messages/API-key rows. Valkey's piped AUTH/PING/QUIT exchange expects two acknowledgements; QUIT produces no extra reply. HTTP is bounded, fixed to owned loopback and refuses redirects; the invalid fixture header is stdin data rather than a command argument.

This empty preflight has **no populated mail, application reader key, Dart execution or candidate comparison**. The [separate populated recipe](#disposable-open-archiver-adapter-checks) adds sampled application reads. Tika/extraction, ingestion/indexing/worker operation, storage round trips, role isolation, native transport/TLS, full contracts/faults, migrations of existing data and released-adapter/device behavior are not established by empty startup. Reports retain `reader_key_tested: false`, `dart_executed: false`, `mail_fixtures: 0`, `candidate_version_tested: false` and **`compatibility: untested`**.

Configuration, reviewed source association and runner/validator/bounded-command code are fingerprinted before and after both phases. Exact nine-check receipts are required; a missing/skipped/type-changed receipt, failed baseline, input drift, process exit or cleanup failure cannot pass. Normal and catchable-interruption finalizers remove only nonce/name/image/config/ID-matched resources, with database namespace removal last and no broad prune. Uncatchable termination or daemon loss can prevent finalization. Errors expose fixed infrastructure diagnostics, never generated secrets, raw response bodies or exception prose. Investigate the failed environment/source check without widening pins or publishing raw container diagnostics. The preflight adds no hosted workflow, schedule, state writer, main inventory resolution or supported-version promotion. Application setup is unaffected.

## Open Archiver 0.7.0 image inspection

[open_archiver_image.py](../../tools/compatibility/open_archiver_image.py) checks a separate [closed image identity](../../config/open-archiver-image-candidate.json) without starting the application. Default preview is offline; `--inspect` pulls only the pinned Linux/amd64 manifest, checks its config/platform/Node metadata and vendor startup command, then copies three bounded regular files from a newly created, unstarted container. Packaged version, entrypoint and 48-entry migration journal must match exact reviewed source hashes. The container has network none, explicit nonroot user, read-only root, dropped capabilities, bounded resources, empty proxies, no mounts/ports/logs and ownership-verified removal. No entrypoint, migration, Node executable or application service is run.

```sh
python3 tools/compatibility/open_archiver_image.py
python3 tools/compatibility/open_archiver_image.py --inspect
```

The candidate is source `545813b558d03690ee242e72cf594fe63b723c56`, manifest `sha256:5d48dacd775e62e6b2afd3d7036db35f8c503bf37c206c3b42cf0b4cb6eca00e`, config `sha256:8522ff8344ef0235bb05aee6e312fcd93e97170bcb00e66b9a90e0c3b53cbf3f`. Its image metadata reports Node **22.23.5**. The normal entrypoint is unchanged; the new migration `0047_keen_shotgun` adds nullable JSONB `ingestion_sources.selection_rules`. This is source review, not database-upgrade evidence. The image has no revision label: sampled assets and metadata provide an association, not independent build attestation. Tags are used only during review, never by this CLI. The baseline recipe and its runnable image allowlist remain unchanged.

Missing/changed identities, platform/config/startup/assets, unsafe tar entries and cleanup errors refuse inspection with fixed diagnostics. Catchable interrupts invoke owned cleanup; daemon loss, late creation after a timed-out request and uncatchable termination remain separate cleanup limits. Run inspections sequentially on a shared daemon. Output keeps `container_started: false`, compatibility untested and candidate testing false. This adds no live candidate, app/setup/support-matrix or hosted workflow/schedule change.

## Open Archiver 0.7.0 published-schema review

[open_archiver_contracts.py](../../tools/compatibility/open_archiver_contracts.py) compares the five consumed operations in the pinned 0.6.2 reference with a [0.7.0 projection](../../config/backend-contracts/open-archiver-0.7.0.json). The [closed identity](../../config/open-archiver-contract-candidate.json) records stable release 467937238, source `545813b558d03690ee242e72cf594fe63b723c56`, the exact published `docs/api/openapi.json` byte count/hash, and projection/snapshot hashes. It performs no network or Docker operations.

```sh
python3 tools/compatibility/open_archiver_contracts.py
# Optional: independently rebuild from a local copy of the exact pinned published JSON.
python3 tools/compatibility/open_archiver_contracts.py --input /path/to/openapi.json
```

The selected structure has **ten additive changes, nine review findings and zero potentially breaking findings**. Optional search `cc`/`bcc` parameters account for the additive changes; source `selectionRules` and existing undocumented/unsupported schema details require review. Missing input, changed identity/snapshot/source bytes, malformed input or projection drift refuse execution. Exit 1 retains review-required results; exit 2 means input refusal. Output does not include raw schemas or exception prose.

The generic comparator deliberately retains candidate provenance `local_unverified`: its main 0.6.2 profile is unchanged. This separate wrapper pins the reviewed candidate projection; `raw_source_rechecked` is true only when the optional exact local JSON is hashed and regenerated successfully. Neither provenance field establishes an image/binary, middleware authorization or runtime result. Compatibility stays **untested**, `candidate_version_tested` false, and live tests required. Main inventory, image execution allowlists, support claims, app setup and schedules are unchanged. This check adds no runnable 0.7.0 image or hosted workflow.

## Disposable Open Archiver adapter checks

[open_archiver_recipe.py](../../tools/compatibility/open_archiver_recipe.py) starts the same pinned five-container **0.6.2** stack, completes its empty preflight, then direct-seeds two fictional sources, **60 messages** (40/20), **nine attachments** and 60 explicit search documents. It repeats on a completely fresh identical-image control. This requires Python 3, local Linux/amd64 Docker, OpenSSL, Flutter and already resolved app dependencies.

```sh
# Offline preview; only --run pulls images and executes both fresh phases.
python3 tools/compatibility/open_archiver_recipe.py
python3 tools/compatibility/open_archiver_recipe.py --run --flutter flutter
python3 -m unittest discover -s tools -p 'test_open_archiver_recipe.py'
```

The [fixture builder](../../tools/compatibility/open_archiver_fixtures.py) derives deterministic UUIDs and records from the first two demo accounts. MIME bodies omit attachment parts; separate attachment bytes match the demo. The demo's one absent date is explicitly represented by the epoch in database/search fixtures. The fixed [sandbox seeder](../../tools/compatibility/open_archiver_seed.cjs) uses parameterized SQL, the packaged CryptoService for encrypted source/key records and StorageService for encrypted temporary files. It observes the upstream search settings and awaits the document task and exact index count. Sources are completed file imports, with Preserve Original File false; workers receive no import/sync jobs. This bypasses ingestion, indexing and extraction, and does not test Tika or attachment-text search.

Each generated reader has read access to one source, plus read/search access to that source's archive records. No administrator or mutation policy is granted. Before Dart starts, each reader must positively list its source/mail/search, open a sampled message and retrieve byte-exact storage content. The other source's `wholesale` search must also succeed with its own reader. A third key must work before its database row is deleted and must return 401 afterward. A fourth key gets a 15-second future deadline. It must list only the first source before expiration and return 401 after the database clock crosses that deadline. A changed or missing record, missed positive control or failed active reader invalidates the phase. The second reader, database/cache/search/JWT and encryption material stay outside the closed Dart context.

The [live harness](../../test/integration/backends/open_archiver_live_test.dart) uses the actual OpenArchiverApi over verified loopback HTTPS and eleven required groups: sources, browse, paging, search, date/sort, message, attachment, authentication, source isolation, TLS verification and unsupported-capability refusal. It checks all 40 own message IDs across pages, exact versus estimated totals, known keyword/body/date results, exact attachment bytes, invalid, deleted and expired key refusal and empty foreign browse/search plus 404 for known foreign message/storage paths. An untrusted client must fail TLS; the approved certificate is scoped to the test client. Folders and server-wide statistics remain unsupported. Host execution does not establish native Android/iOS TLS behavior.

The bridge accepts only bounded reviewed GET paths/queries and four test credentials, refuses bodies/duplicate headers/redirects, and forwards through pinned curl to the isolated frontend proxy. Keys are stdin data, never command arguments. A temporary one-day certificate, mode-0600 context/key, downloads and all five ownership-checked containers are removed on normal exit or catchable interruption. The Dart child receives filtered tool settings without host GitHub/signing/archive credentials. Missing/skipped/wrong receipts, failed baseline, source/input drift, timeout or cleanup failure cannot pass; diagnostics expose fixed errors. Fingerprints bind the bootstrap inputs, demo-derived bytes, fixture/seeder/recipe/harness code, all Dart library sources and package inputs. Run one recipe at a time on a shared daemon. Docker command timeouts can leave an incompletely created resource requiring manual cleanup after exact name/nonce/image/config/ID verification; parallel-run cleanup is unverified. Daemon loss or uncatchable termination can prevent finalization.

Default mode is sampled **development-adapter** behavior on two fresh identical 0.6.2 images, with exact schema-3 receipts including required fault coverage and `expired_reader_refused: true`. The explicit different-version mode is described below. Reports retain **`compatibility: untested`** and `candidate_version_tested: false`. No different-version comparison, full contracts, existing-data upgrade, MIME import/worker/Tika extraction, released-adapter/device result or independent binary attestation is credited. It adds no hosted workflow, schedule, state writer, support-matrix change or customer setup change.

### Reviewed Open Archiver 0.7.0 live comparison

The populated recipe also accepts exactly `--candidate 0.7.0`. This explicitly selects a fresh pinned 0.6.2 baseline and fresh pinned 0.7.0 candidate; default mode remains the identical-image baseline control. No arbitrary version/image/URL/credential input is accepted. Candidate configuration derives only from the closed reviewed image/source profile and retains the same dependency pins, isolation and fictional fixtures. The standalone empty preflight CLI stays baseline-only; its internal sandbox accepts the exact candidate only when explicitly opted in.

```sh
# Offline preview of the selected pair.
python3 tools/compatibility/open_archiver_recipe.py --candidate 0.7.0
# Execute the two fresh servers and the actual Dart adapter checks.
python3 tools/compatibility/open_archiver_recipe.py --run --candidate 0.7.0 --flutter flutter
```

Each phase verifies its own packaged assets, actual Node executable version (22.23.4/22.23.5), package version (0.6.2/0.7.0), 47/48 completed migrations, empty startup and authentication refusals before seeding. Both then require the same eleven populated groups, positive foreign controls, verified loopback TLS and byte-exact sampled attachment checks. Closed Dart contexts and receipts carry the selected server version; a baseline receipt cannot satisfy a candidate phase. Input fingerprints include the selected profile, candidate image/schema configurations, structural snapshot and checker code along with the existing fixture/adapter/package inputs. Baseline failure stops the candidate. Cleanup and infrastructure/input/receipt failures cannot pass.

Reports identify `baseline_and_reviewed_candidate_adapter_comparison`, both versioned phase receipts and `candidate_version_tested: true` only after completed execution. The separate structural comparison remains review required (ten additive/nine review/zero potentially breaking selected facts), and **compatibility stays untested**. This is sampled development-adapter behavior on fresh databases, not an existing-data upgrade or full schema/runtime compatibility certification. Hosted acceptance, native transport, released-device, ingestion/Tika and independent failure/cancel cleanup scopes remain separate. Run sequentially; existing shared-daemon/late-creation cleanup limits still apply. No schedule, hosted entry point, main inventory/support claim, user setup or app runtime change is added.

### Owner-operated Open Archiver comparison workflow

[Open Archiver adapter comparison](../../.github/workflows/backend-compatibility-test.yml), constrained by [open_archiver_workflow.py](../../tools/compatibility/open_archiver_workflow.py), exposes the reviewed recipe on standard public Ubuntu 24.04. After the source is reviewed and merged, the owner chooses **Actions → Backend Compatibility Test → Run workflow → main → open-archiver**, leaving **latest-reviewed** (currently **0.7.0**) for the fresh pair or selecting **baseline-control**. The assistant does not dispatch, rerun or approve it.

Manual-event, exact public repository/owner/actor, triggering actor, main and first-attempt guards run before allocation and again in Python. Checkout is the exact run SHA with credentials disabled; tracked inputs must remain clean. All compatibility workflow JSON is checked against exact policies, rejecting extra commands/triggers/permissions, secrets/environments, mutable action references, caches/artifacts and runner changes. Flutter 3.47.8 setup actions are commit-pinned with cache false; locked dependency resolution precedes the recipe. Contents-read is the only grant, concurrency queues runs, and the job timeout is 25 minutes. No schedule or state/support writer is added.

A mode-0600 record and mode-0700 scratch directory bind run ID/source/mode and a random scope. Every created recipe container receives that run-scope label in addition to its stack nonce. The child gets filtered tool settings and a private empty Docker configuration, with no host GitHub/signing/archive credentials or Docker credential helper. Child stdout/stderr are discarded from logs; exact aggregate/versioned receipts and before/after source/input checks determine success. The bounded step summary includes only reviewed counts/source/mode and keeps compatibility untested. Neither source-level schema review nor hosted acceptance is inferred from preparing the workflow.

Parent `finally` cleanup and an `always()` step independently inventory up to ten run-scoped containers. All IDs/nonces/names/roles/requested manifests/config digests are validated before any removal; foreign or ambiguous resources stop cleanup and preserve the record. Namespace users are removed before the database. A bounded **30-second drain** keeps rescanning for late-created resources after a killed/timed-out child; no broad prune runs. Scratch and the record are removed only after verified cleanup. This catches creations within the drain; indefinitely delayed daemon requests, daemon loss, uncatchable parent/runner termination and loss of the always-step remain limits, not guaranteed cleanup. Run sequentially on a shared daemon; hosted failure/cancel acceptance remains separate from local drills. No private customer/server/signing data or persistent mail/archive artifacts are used.

### Open Archiver injected transport faults

Both populated phases also require fourteen cases from the fixed [fault catalog](../../tools/compatibility/open_archiver_faults.py), exercised by the [real Dart fault harness](../../test/integration/backends/open_archiver_fault_checks.dart): malformed JSON/shape/UTF-8, declared/chunked generic-response overflow, truncated response, response timeout, search/message cancellation, attachment truncation, declared/streamed attachment overflow, attachment timeout and attachment cancellation.

Only `fixture-fault-` scenario credentials select injection. The normal GET/query allowlist runs first; each scenario matches the selected own source/message/attachment storage path only. Other permitted reads go through the actual restricted reader; foreign denials and bootstrap/admin routes cannot be replaced. Message/attachment probes first establish source policy and a remembered message through real list reads. Attachment faults use actual owned attachment bytes as a positive control. Every case requires an unrelated real read to remain usable; failed/cancelled downloads must leave no destination. Timeout/cancellation probes observe the live response chunk and require EOF/reset on the bridge connection, not only a completed Future.

The emitter requires exactly one issuance per case and all five stalled connections stopped. Missing/repeated/incomplete coverage refuses success. Schema-2 child/phase/aggregate receipts include the fourteen ordered `fault_checks`; the parent workflow independently requires exact receipts, with code/catalog/harness included in input fingerprints. Normal source/version/isolation/cleanup checks remain unchanged. First hosted eleven-group acceptance does not establish this newer fault receipt scope; the owner must start a new reviewed-main dispatch after merge to validate it on a hosted runner.

These are synthetic client-transport faults, not native server HTTP/TLS failure observations. Open Archiver's separate 40 MiB message-wire, 10 MiB raw and 4 MiB other-detail budgets are not credited by the generic accounts-response overflow probes. Complete schema semantics, native/released-device, non-null selection rules, ingestion/Tika, existing-data migration and hosted failure/cancellation remain separate. Compatibility stays untested and schedules stay off.

## Mail-Archiver isolated bootstrap preflight

[mail_archiver_preflight.py](../../tools/compatibility/mail_archiver_preflight.py) verifies a fresh Mail-Archiver **2611.2** and PostgreSQL **17.12** deployment, then repeats it as an identical bootstrap control. Its scope is an **empty archive**, with zero mail fixtures and no Dart execution. It checks database readiness, completed migrations/initial administrator, unauthenticated API refusal, a non-administrator reader's empty account list/zero statistics, and refusal after its key's database record is revoked. This establishes the isolated bootstrap path. The [separate populated adapter recipe](#disposable-mail-archiver-adapter-checks) adds fictional mail and actual Dart reads; upgrades and supported-version acceptance remain separate.

```sh
# Offline preview; no Docker contact or image pull.
python3 tools/compatibility/mail_archiver_preflight.py
# Explicitly execute the two fresh empty-archive phases.
python3 tools/compatibility/mail_archiver_preflight.py --run
python3 -m unittest discover -s tools -p 'test_mail_archiver_preflight.py'
```

Use a Linux host with Python 3, Docker at the local Unix socket and access to the public pinned images. The CLI accepts only `--run`; it takes no customer endpoint, credentials, image/tag, database URL or source override. The [configuration](../../config/mail-archiver-disposable-preflight.json) binds platform manifest and image-config digests, source, nonroot users and readiness limits. Both images must match their Linux/amd64 identities before any container starts.

| Component | Reviewed immutable input |
| --- | --- |
| Mail-Archiver 2611.2 | [Source `d236968`](https://github.com/s1t5/mail-archiver/tree/d236968bcc55818d483064c81d45acd2d91ebf50), matching the image's revision label; Linux/amd64 manifest `sha256:b9fbd3ecaa16ec3fba08a73098421f950b9d8018a9336808ae7fcbbcf47d9b3b` |
| PostgreSQL 17.12 | Official `postgres` Linux/amd64 manifest `sha256:e80acae3f1109e8e4533618b594918936f2858c63afc7204c4773148a673add8`; image and runtime version are checked |

Tags were resolved only during input review. Execution uses digests, never `latest` or a mutable version tag. The app image's version label says `latest`; its source revision/config identity provide the reviewed association with 2611.2. These metadata checks are not independent build attestations. This PostgreSQL pin describes the preflight dependency, not the database identity of an earlier released-app test.

The database has **no network**; the app shares only that container's isolated network namespace and connects through its loopback. Neither has an outside network connection, published port, host bind, socket mount or persistent volume. Both use nonroot IDs, a read-only root, dropped capabilities, no new privileges, disabled Docker logs/core dumps and bounded CPU/memory/process/tmpfs resources. Database data/socket/tmp paths are tmpfs. The app needs writable `uploads` and `exports` during startup even without mail; those and its temporary/key path get bounded private tmpfs mounts. The root filesystem stays read-only.

Only generated database/admin/encryption/key material enters the owned containers. A reviewed SQL fixture creates an active, passwordless, non-administrator user with no account assignments and stores only the generated API key's SHA-256 and display prefix. It follows the pinned [user model](https://github.com/s1t5/mail-archiver/blob/d236968bcc55818d483064c81d45acd2d91ebf50/Models/User.cs) and [key service](https://github.com/s1t5/mail-archiver/blob/d236968bcc55818d483064c81d45acd2d91ebf50/Services/ApiKeyService.cs). This is a database fixture, not user/key-creation API or revocation-UI coverage. No mailbox account or mail is created. Calls are fixed GETs to `accounts` and `stats` on the owned app's loopback. A bounded BusyBox transport keeps request input open for the reply, cleans its scoped FIFO/writer, parses HTTP without following redirects and refuses truncated/oversized responses. Tokens travel as request bytes on stdin and never enter shell source or the report.

Every phase must return the exact six-check receipt. Input fingerprints bind configuration and the preflight/runner/validator/command-helper code across both phases. Baseline, drift, skipped/type-changed receipt, API or cleanup failures stop visibly; a failed baseline never runs the control. Owned labels, names, approved images and Docker IDs gate cleanup; no broad prune runs. A successful report contains counts, fixed reasons/digests, `mail_fixtures: 0`, `dart_executed: false`, cleanup completion and **`compatibility: untested`**. Errors expose fixed diagnostics without response bodies, tokens or exception prose.

Exit 0 is preview or completed bootstrap evidence; exit 1 is infrastructure failure. This tool adds no hosted workflow, schedule, state writer or support promotion, and leaves the main execution inventory unresolved. Existing Python CI uses fictional Docker/HTTP objects; running those unit tests does not execute an upstream image. Application setup and customer archive behavior are unaffected.

## Disposable Mail-Archiver adapter checks

[mail_archiver_recipe.py](../../tools/compatibility/mail_archiver_recipe.py) runs the real development `ArchiveApi` against fresh Mail-Archiver deployments. By default it repeats **2611.2** as a baseline and **identical-image control**. Explicit `--candidate 2611.3` instead compares fresh **2611.2/2611.3** servers. Both modes reuse the reviewed app/PostgreSQL isolation above and a [pinned curl transport container](../../config/mail-archiver-adapter-transport.json), with no customer data. A completed candidate pair sets `candidate_version_tested: true` for these sampled checks only; **`compatibility: untested`** remains in every result.

```sh
# Offline preview; only --run starts containers.
python3 tools/compatibility/mail_archiver_recipe.py
python3 tools/compatibility/mail_archiver_recipe.py --run
# Explicit reviewed candidate; omitting --run is still an offline preview.
python3 tools/compatibility/mail_archiver_recipe.py --candidate 2611.3
python3 tools/compatibility/mail_archiver_recipe.py --run --candidate 2611.3
# Flutter 3.47.8 and locked dependencies must already be installed.
python3 tools/compatibility/mail_archiver_recipe.py --run --flutter /path/to/flutter/bin/flutter
python3 -m unittest discover -s tools -p 'test_mail_archiver_recipe.py'
```

The [closed candidate snapshot](../../config/mail-archiver-adapter-candidates.json) associates stable [2611.3](https://github.com/s1t5/mail-archiver/releases/tag/2611.3) with source [`c9c3a96`](https://github.com/s1t5/mail-archiver/tree/c9c3a9604810949f587472316476a2f38d9da5ee), Linux/amd64 manifest `sha256:642fb37f25ef87778a3e69364993c0c8d639079c481560c4398df2fc04641211` and config `sha256:e108449f0c09443912ba1394e276e711157cc7cb98c41b16bc4f9e313064e505`. The image revision/source/config/platform must match; its version label says `latest`, so it is not treated as version or build-attestation proof. PostgreSQL stays on the reviewed 17.12 pin. Unknown candidates, mutable images, changed profiles and implicit prerelease selection are refused. The empty bootstrap preflight remains baseline-only.

The [SQL fixture builder](../../tools/compatibility/mail_archiver_fixtures.py) loads the existing demo's 40 Alex and 20 bakery messages, nine attachments and two disabled IMPORT accounts. It uses reviewed database fields and deduplicated attachment bytes; no IMAP server or mailbox credentials are supplied. A transaction refuses existing account/mail/attachment/key/membership data. JSON is transferred as bounded base64 data rather than SQL syntax, and the final counts must match exactly. The server model requires dates, so the demo's one absent date is explicitly normalized to the epoch in this fixture. 2611.3 requires a `SecurityStamp` without a database default; its reviewed fixture supplies a fresh 32-character UUID value per user. The baseline fixture omits that column. Schema mismatches fail instead of guessing columns or falling back to the other version. This is database seeding, not MIME import, synchronization, cookie-session or user/key-management API coverage.

Two active, passwordless, non-administrator readers each receive one account. A separate key for the first reader is positively tested and then its database record is revoked. The other reader positively reads its folders, all 20 message IDs, a message and its attachment before foreign-access refusals are interpreted. A separate short-lived key must read the first account while valid. The recipe waits for the database clock to cross its 15-second lifetime, then requires HTTP 401, the same unrevoked record and a working active key. A missing record or missed positive control fails the phase. Only the first reader and its revoked and expired probes, fictional expectations and selected version reach the closed Dart context; the second reader's credential and bootstrap administrator/database credentials stay outside it. The active reader must continue working after revocation.

The [live Dart test](../../test/integration/backends/mail_archiver_live_test.dart) requires eleven groups: accounts, folders, browse, paging, search, message, attachment, scoped statistics, authentication, account isolation and TLS verification. It checks both 25/15 pages and the exact 40-ID set, a positive keyword/body, folder/date/sort samples, attachment size **and exact bytes**, invalid, revoked and expired key 401s, foreign/unscoped search behavior and foreign folder/message/attachment refusal. Foreign attachment failure must leave no output file. A schema-4 receipt with `expired_reader_refused: true` is written only after every assertion and includes the selected server version and the complete fourteen-case fault list. A baseline receipt cannot satisfy the candidate phase; skip, failure, changed receipt or changed shared inputs cannot satisfy either phase. Ordinary Flutter CI skips the live test without the disposable context.

The fixed [Mail-Archiver fault layer](../../tools/compatibility/mail_archiver_faults.py) and [Dart checks](../../test/integration/backends/mail_archiver_fault_checks.dart) additionally require fourteen injected cases per phase: malformed JSON/shape/UTF-8, declared and chunked API overflow, response truncation/timeout, search/message cancellation, and attachment truncation, declared-size limit, unknown-length streamed overflow, idle timeout and cancellation. Attachment faults first fetch the real reader's own control bytes; injection targets only its sampled message/attachment and scoped search. Other reads still use the real restricted reader, and foreign IDs are forwarded for real server denial. No fault credential reaches the upstream server.

The tests observe real response bytes before cancellation, require partial attachment files to disappear and require unrelated reads to remain usable. A server-side ledger requires each fault exactly once plus EOF/reset for all stalled connections; a completed Future or a forged list alone cannot pass. API overflow crosses the actual eight-MiB limit; attachment streaming uses the real small fixture and a deliberately smaller injected byte limit. This is controlled loopback fault coverage, not native server streaming, a full-size production attachment, or exhaustive transport coverage. Catalog/Python/Dart changes invalidate fingerprints, and missing fault receipts or disconnect proof prevent aggregate success.

All three containers share only the database's isolated loopback namespace, with no outside network, published ports, host/socket mounts or persistent data. The recipe explicitly clears Docker proxy defaults for every container and disables optional metrics refresh/filesystem orphan cleanup. Docker healthchecks stay disabled, so no administrator health-check key is needed. The small nonroot curl helper has a read-only root, no mounts, dropped capabilities and bounded resources; its manifest/config/platform/source/version identities are checked. Fixed GETs use only owned loopback, refuse redirects and bound response bytes/time. Credentials enter curl as validated header data on stdin, never command arguments or shell source. Execution never resolves a mutable image tag.

A temporary host-loopback HTTPS bridge exposes only the inventoried read routes, bounded query fields, active/revoked/expired/fixed-invalid credentials and the closed synthetic fault-token catalog. It forwards foreign IDs to the actual server for permission checks. Duplicate query keys, malformed escapes, unsafe URLs, raw EML/export routes, bodies and mutation methods are refused. Both `q=` and Dart's bare `q` form mean an empty search; unrelated bare/duplicate parameters remain refused. The bridge buffers bounded fictional responses and emits fixed headers, so it does not establish the backend's native streaming/TLS behavior or full transport-limit/cancellation coverage. The real adapter rejects the generated certificate without per-archive trust and accepts it with verification enabled.

Contexts, keys, downloads and owned containers are removed on exit; cleanup failure cannot yield success. The curl resource is removed before app/database cleanup, with ownership/name/image/ID checks and no broad prune. The child receives filtered tool settings, not host GitHub/signing/archive credentials. Reports contain fixed checks/counts/digests only. Baseline failures stop the control; execution/input/receipt/cleanup failures remain infrastructure failures. Input hashes bind the selected profile/candidate snapshot, fixture bytes, reviewed adapter sources, bootstrap/transport configuration, recipe code and Dart harness. Both servers are created fresh: this is not an in-place database upgrade. Native/device, released-adapter and complete contract/fault claims remain separate. The CLI changes no schedule, remote state, main inventory pin or supported-version claim. A separate guarded hosted entry point is described below. App setup is unaffected.

## Owner-operated Mail-Archiver workflow

The [Mail-Archiver adapter comparison workflow](../../.github/workflows/backend-compatibility-test.yml), constrained by [mail_archiver_workflow.py](../../tools/compatibility/mail_archiver_workflow.py), runs the fixed populated recipe on a standard public `ubuntu-24.04` runner. After reviewing and merging its source, the owner selects **Actions → Backend Compatibility Test → Run workflow → main → mail-archiver**. The default **latest-reviewed** (currently **2611.3**) compares fresh pinned 2611.2/2611.3 servers; **baseline-control** repeats 2611.2. The input is a fixed choice, never an arbitrary image, URL, credential or shell command. The assistant does not dispatch, rerun or approve it.

Before runner allocation, the job requires the original public repository and owner IDs, owner actor/triggering account, main and first attempt. Python repeats event/identity/input checks and requires clean tracked source matching the run SHA before setup and around execution. A retry requires a new reviewed dispatch; reruns are refused. The job has contents-read permission only, a 25-minute deadline and non-cancelling concurrency. Checkout and Flutter setup use reviewed commit pins; checkout persists no credentials, Flutter 3.47.8 caching is disabled, and dependencies resolve with `--enforce-lockfile`. There are no automatic triggers, signing environments, uploaded artifacts, persistent Actions caches or remote state writes.

Preparation creates a private record bound to source/run/mode and a random run scope. The child gets filtered tool settings, an empty private Docker configuration for anonymous pulls, private temporary paths and a validated ownership scope. GitHub/signing/archive credentials stay outside it. All three containers receive both nonce and run labels; the scope and runner tracking marker are not container environment variables. The real Dart child retains only the existing closed fictional context.

Both exact schema-4 phase receipts, version/count/check identities, all fourteen fault cases and current fingerprints must match before a passing result. Raw subprocess output and failure prose are discarded. Logs and the bounded job summary expose only the validated source/mode, fixed sampled/fault outcome and cleanup status; success remains **compatibility: untested**. Hosted failure does not automatically establish a confirmed adapter regression or update support.

Normal finalization and an independent `always()` step remove only owned containers and the run's private tree. Cleanup validates the entire bounded inventory against exact run/nonce labels, names, IDs, roles and reviewed image/config identities before removal. Curl and app are removed before the database namespace. Fixed cleanup identities remain usable after config drift; no broad prune runs. A missing record is a no-op, a prepared-only run removes temporary data without contacting Docker, and cleanup failure retains the record for a final retry and prevents a passing summary. Runner loss or an uncatchable termination can prevent finalizers; a cancelled job alone does not establish cleanup.

```sh
python3 tools/compatibility/workflow.py --check-policy
python3 -m unittest discover -s tools -p 'test_mail_archiver_workflow.py'
```

Boundary tests simulate authorization, source drift, receipts, subprocess failures and independent cleanup. Local recipe/container checks are separate evidence from a successful GitHub-hosted dispatch. Complete native transport, contracts/faults, released-adapter/device, migration and broader expiry coverage remain outside this sampled workflow. Setup and interactive lab credentials are unaffected.

## Disposable Bichon adapter checks

[bichon_recipe.py](../../tools/compatibility/bichon_recipe.py) provisions two fresh Bichon Community containers sequentially. By default it runs the 2.4.2 baseline and an **identical-image control**. Select `2.4.6`, `2.4.8`, `2.4.9` or `2.5.0` to compare a fresh candidate against a fresh 2.4.2 server. The [recipe configuration](../../config/bichon-disposable-recipe.json) pins each Linux/amd64 platform manifest, rather than a mutable tag or multi-platform index; architecture, Bichon version label and image identity are checked before execution. Source references and labels are reviewed metadata, not independent build attestation.

| Version | Reviewed public source | Linux/amd64 manifest |
| --- | --- | --- |
| Baseline 2.4.2 | [`9336676`](https://github.com/rustmailer/bichon/tree/9336676dfde8145e8d78a7a0afd5a95a9093541c) | `sha256:599ed8b5cf67188c0ac33cb10f4280cc1aa2fd3dd4e2fef3ed2ba94ebb5ba2be` |
| Candidate 2.4.6 | [`98b3af6`](https://github.com/rustmailer/bichon/tree/98b3af6b5730cbf816e5e265deb0c97db048e4af), [release](https://github.com/rustmailer/bichon/releases/tag/2.4.6) | `sha256:72d2d3b3927bc014492467d8afbb4d357215371e99ba07b2db8c452b81b84ec9` |
| Candidate 2.4.8 | [`953d9e8`](https://github.com/rustmailer/bichon/tree/953d9e8ce537f38fb3256cda0cce99fc6286f392), [release](https://github.com/rustmailer/bichon/releases/tag/2.4.8) | `sha256:de01b2b23785923bb2f3f8b97c8fcedfb378420f5ea77d4f64f995d90bf4eca2` |
| Candidate 2.4.9 | [`8474440`](https://github.com/rustmailer/bichon/tree/8474440662702d1766627a73ad7ae579957764b9), [release](https://github.com/rustmailer/bichon/releases/tag/2.4.9) | `sha256:a0e49412b7921094888360623a4680e3f1e4291bf9f2044c0147351fe7f1a735` |
| Candidate 2.5.0 | [`f931b8e`](https://github.com/rustmailer/bichon/tree/f931b8e14da0b077b068fca5e254528d309c51bc), [release](https://github.com/rustmailer/bichon/releases/tag/2.5.0) | `sha256:31a9bf169fe90236058978da1e06ed7168a2986f3d26dbd51e57d7755c093b28` |

Bichon lists 2.5.0 as the fix for advisories affecting 2.4.10 and earlier. This candidate runs the development adapter against a fresh fictional database. Published compatibility claims require separate evidence. [Upstream advisories](https://github.com/rustmailer/bichon/security/advisories)

Requirements: a Linux host with Python 3, OpenSSL, Docker at the local Unix socket, Flutter 3.47.8 and the app's locked dependencies already installed. Registry access is needed to pull the public pinned image. The default command is a read-only preview; **only `--run` executes containers**:

```sh
python3 tools/compatibility/bichon_recipe.py
python3 tools/compatibility/bichon_recipe.py --run
# Preview or explicitly execute the reviewed different-version comparison:
python3 tools/compatibility/bichon_recipe.py --candidate 2.4.6
python3 tools/compatibility/bichon_recipe.py --run --candidate 2.4.6
# If Flutter is outside PATH, add --flutter to either run mode:
python3 tools/compatibility/bichon_recipe.py --run --candidate 2.4.6 --flutter /path/to/flutter/bin/flutter
python3 -m unittest discover -s tools -p 'test_bichon_disposable_recipe.py'
python3 -m unittest discover -s tools -p 'test_bichon_runtime_contracts.py'
```

No customer URL, existing server credentials, arbitrary image or unreviewed candidate is accepted. Adding a candidate requires reviewed source/release/image pins in both configuration and code. Each fresh server imports the existing demo generator's 40 Alex Rivera and 20 Maple Street Bakery messages into separate NoSync accounts. The image's initial administrator password is rotated before import; encryption, administrator and reader credentials are disposable. The reader receives only the reviewed `member` and own-account `account_viewer` permissions. Its active token and a separate revocation probe token are created with one-hour lifetimes; the probe token is positively read-tested and then revoked before the Dart checks. Bootstrap/admin operations never use the app adapter or enter its context file. Readiness polls require both complete account counts and expected page lengths; a running process alone is insufficient.

Password setup is bound to the reviewed image: 2.4.2 uses its initial session to rotate the fictional administrator password; each reviewed candidate requires a one-time password-change ticket and grants no initial session. The wrapper completes `/api/auth/password/change`, validates the returned session, then verifies a fresh login with the new disposable password. Unexpected session issuance, a missing ticket, MFA or an incomplete password change refuses setup. This setup endpoint is never exposed through the adapter's read-only bridge, and no security gate is disabled to import fixtures.

Containers run as UID/GID 1000 with a read-only root, dropped capabilities, no new privileges, two CPUs, 1.5 GiB memory and a 256-process limit. Data uses a disposable 2 GiB tmpfs, leaving Bichon's 1 GiB free-space floor intact; temporary files use a separate 64 MiB tmpfs. There are **no host mounts, published container ports or container network connections**. The wrapper communicates with the server's own loopback HTTP API through bounded `docker exec`/curl calls. A host loopback HTTPS bridge exposes only the inventoried read operations, including search POST. It generates a one-day fictional certificate/key in a private temporary directory; the key is mode 0600. The real Dart adapter uses its normal per-archive certificate trust, with certificate verification enabled. Tests also prove the certificate is rejected without that trust.

The recipe uses the [schema evidence helper](../../tools/compatibility/bichon_contracts.py) to verify the fixed `/api-docs/spec.json` captured from each owned server after fictional setup, before starting Dart. This separate unauthenticated Docker-exec request stays outside the app's read bridge; no server/customer URL or schema-provided location is accepted. Curl configuration/proxies and redirects are disabled for this fixed loopback request, with a 10-second deadline and 1 MiB body limit. The bounded parser refuses malformed/duplicate/nonfinite input and unsafe references. Observed bytes and the re-extracted projection must match the reviewed image's raw digest/size and complete normalized snapshot; there is no fallback to a bundled schema when capture fails or drifts. Raw response bytes never enter logs, receipts or uploaded artifacts.

Each phase receipt includes the observed input/projection digests, source byte count, seven-operation count, reviewed provenance and structural coverage status/counts. Successful aggregate receipts use schema version **2** and include the baseline/control-or-candidate comparison. The comparison uses the pinned facts only after both captures reproduce their respective snapshots exactly. Its existing nine authentication/composition findings stay **review_required**, with live tests required and **compatibility: untested**. The Dart-only schema-3 assertion receipt stays separate. Sampled execution can exit 0 while the explicitly reported structural assessment needs review; this is evidence collection, not a compatibility acceptance gate.

Candidate-only valid schema drift is a review signal at stage `contract`. Baseline drift stops candidate execution and invalidates the baseline evidence; missing/failed/redirected/oversized capture, invalid schema, inconsistent projection or missing/changed schema receipts are infrastructure failures in either phase. No new pin is accepted automatically. Profile/inventory/snapshot data and capture/projector/validator code are included in the shared execution-input fingerprint; drift between phases refuses the run. Owned cleanup still runs after capture or validation failure. These checks add neither a supported-version claim nor genuine-expiry/semantic/migration evidence.

The [live adapter test](../../test/integration/backends/bichon_live_test.dart) verifies the reader's account list and folders, two-page 25/15 browsing, a known positive search and message body, a sampled attachment's stated/downloaded length, invalid-token refusal, sampled forbidden-account access, and TLS rejection/trust. An explicit receipt is written only after every assertion passes. Ordinary Flutter CI skips this live test when the wrapper's disposable context is absent; a skipped or failed test cannot satisfy the wrapper's receipt requirement. The adapter child inherits selected tool settings and its disposable reader context, without host GitHub/signing/archive credential variables.

The [authorization controls](../../tools/compatibility/bichon_authorization.py) also run against each real owned server. Revocation is bound to the reviewed bootstrap policy: 2.4.2 identifies the fresh token by its exact value, while each reviewed candidate requires the matching public 24-hex token ID, name, owner and prefix without a plaintext token field. The probe must read its own account before removal, fail afterward, and leave the separate active reader working. The actual Dart adapter then independently rejects that genuinely revoked reader token. This is revocation evidence, not genuine-expiry or token-migration evidence.

The established [write-denial checker](../../tools/bichon_write_denial.py) runs through a new scoped Docker-exec transport. Only a uniquely identified fictional probe in the owned Alex account can be mutated. A pre-existing probe refuses import; exact envelope markers bind its ID before any mutation. Administrator add/restore and repair controls prove request shapes; reader tag/repair/delete attempts must each return **403** with the probe unchanged, and any accepted/uncertain attempt stops further reader writes. Administrator deletion proves the delete shape and cleanup requires direct 404 plus a successful empty probe search. Account readiness returns to 40 messages before the adapter workload. Token, user and probe IDs, role-specific payloads and origin are validated; bulk/foreign/unknown mutations are refused. Administrator credentials and all mutation routes remain outside the Dart context/read bridge. Only generated active/revoked reader tokens, account/message identifiers and local test paths enter its closed context.

The separate [fault checks](../../test/integration/backends/bichon_fault_checks.dart) exercise the actual adapter over the same loopback HTTPS connection, using the bridge's [fixed injected cases](../../tools/compatibility/bichon_faults.py). Both phases require all 13 cases: malformed JSON, wrong response shape, invalid UTF-8, oversized declared and chunked bodies, truncated response, response-body timeout, search and message cancellation, and attachment truncation/size limit/idle timeout/cancellation. Attachment cases first establish their handles and sizes through real restricted-reader message reads. Failed or cancelled transfers must leave no destination file; unrelated real reads must still work. A test-only observer waits for the first actual body chunk before cancelling search/message reads. For stalled cases the bridge also requires EOF/reset from that connection, so a completed cancellation Future alone is insufficient. Short 500 ms body/idle deadlines and an attachment byte cap set to the sampled attachment size are test overrides; production defaults are unchanged. The attachment case exercises the real limit/refusal path without a 50 MiB payload or peak-memory claim.

These are injected client-transport faults, not observations of Bichon's native HTTP/TLS behavior. Fixed `fixture-fault-` credentials select only the reviewed loopback scenarios; non-target read controls use the actual restricted reader. The existing method/path/query allowlist still runs first, and no bootstrap/admin endpoint is added. A version-3 receipt records the nine live groups, 13 `fault_checks` and successful revoked-reader rejection separately, only after all assertions; the Python wrapper independently requires every scenario exactly once and all stalled connections stopped. Missing, repeated or incomplete coverage fails and triggers owned cleanup. Phase results also require five separate `authorization_checks`: revocation, tag/repair/delete denial and probe cleanup. Fingerprints include the fault catalog, probe fixture, authorization/scoped transport and reused checker code, emitter source and both Dart harness files.

Both phases use fresh data/credentials and the same deterministic mail, adapter and test harness. Their input fingerprints are checked before and after execution; changed inputs refuse comparison. A successful report identifies each phase's version, source reference, image/config digest, check groups and workload removal. Default control mode retains `candidate_version_tested: false`; completed reviewed-candidate mode sets it to true within `baseline_and_reviewed_candidate` scope. Every report still has `compatibility: untested`: these sampled development-adapter checks are separate from the complete compatibility-result format and do not resolve inventory execution pins or expand supported versions.

Baseline failure stops before candidate execution. Candidate pull/identity/input failures are infrastructure failures; candidate-only execution failures after a passing baseline are `review_required`, including readiness/import or adapter failures that might reflect an upstream change. They are not automatically labelled server regressions. Interruption and cleanup failures remain infrastructure failures. Error reports contain fixed phase/stage/error fields and whether the baseline passed, without raw server or test output.

The bridge requires TLS 1.2 or newer. Ordinary upstream responses remain buffered with explicit content lengths; the fixed injected faults exercise chunked, truncated and stalled client streams. Native server TLS, original streaming/header/compression behavior, full limit/performance coverage, genuine token expiry, untested write operations, full isolation coverage, other backends and complete version compatibility remain unverified. Fresh installations do not test in-place database or legacy-token migrations; 2.4.6 changes token storage, so migration safety must be assessed separately. The source guard requires review after adapter changes.

The wrapper removes only its nonce-labelled container after independently checking its Docker identity, including failed runs and catchable termination. Container data and generated context/certificates are temporary; image layers can remain in Docker's normal cache. Errors use fixed codes, without raw Docker/server/Flutter output. Daemon failure or uncatchable process termination can prevent cleanup; inspect containers bearing `org.mailburrow.disposable-recipe`, verify ownership and remove only the confirmed disposable container. Never use a broad prune against a shared daemon. Exit 0 means preview or a completed baseline/control check; exit 1 means refused/incomplete infrastructure evidence. The local CLI adds no schedule, signing or issue writer. Hosted execution uses the separate manual workflow below.


## Local database upgrade rehearsals

Use the same Linux Docker and Flutter setup as the fresh comparisons. Run one command at a time on a dedicated daemon. Omit `--run` to preview the pinned pair without starting Docker.

```sh
python3 tools/compatibility/mail_archiver_upgrade.py --run
python3 tools/compatibility/open_archiver_upgrade.py --run
```

Both tools seed the baseline once, run the actual Dart checks and fault probes, stop the original application and start the candidate against the populated services. The original reader, revoked and expired keys must still produce the expected results. A new reader or a reseeded candidate cannot satisfy the checks.

- [Mail-Archiver 2611.2 → 2611.3](../../tools/compatibility/mail_archiver_upgrade.py) retains PostgreSQL and the transport helper. It checks both readers' security stamps and compares digests of selected fields for 60 messages, nine attachments, content bytes, memberships and API keys across migration.
- [Open Archiver 0.6.2 → 0.7.0](../../tools/compatibility/open_archiver_upgrade.py) retains PostgreSQL, Valkey, Meilisearch and the same local Docker tmpfs volume. The transport container holds the mount read-only while the app is stopped. The candidate must verify its assets and migrations and preserve all 69 encrypted fixture files byte for byte. The packaged supervisor can exit 1 on Docker stop. The receipt records this as `shutdown: interrupted`, which demonstrates recovery only. Forced kills and out-of-memory exits fail the rehearsal.

These local tools have a 24-minute alarm and reuse bounded service lifetimes. They verify ownership during cleanup. Host loss or forced termination can leave resources requiring manual inspection. Neither command accepts an existing archive or publishes results. The fresh comparison workflows remain independent. These samples leave compatibility untested and do not establish rollback, production migration safety or released-device behavior.

## Local Bichon upgrade rehearsal

The [upgrade tool](../../tools/compatibility/bichon_upgrade.py) uses the same Docker and Flutter prerequisites as the fresh comparison. It also needs a Linux Docker daemon with local tmpfs volume support.

```sh
python3 tools/compatibility/bichon_upgrade.py
python3 tools/compatibility/bichon_upgrade.py --run
```

The first command previews the fixed 2.4.2 → 2.4.9 pair without Docker access. The second seeds fictional mail once, stops the baseline and starts the candidate on the same labelled 2 GiB tmpfs volume. A read-only holder keeps the mount alive between servers. Both phases must match their pinned schemas and pass the adapter and fault checks. The candidate must preserve the original reader, all 40 visible message IDs and refusal of the revoked token without reseeding.

A final 2.4.9 restart enables Bichon's native HTTPS listener. In-container curl must reject its untrusted certificate and repeat the inventory and authorization probes with explicit certificate trust. Dart still uses the loopback bridge. This local sample does not cover mobile TLS, every message byte, rollback or production migration safety. The result stays `compatibility: untested` and cannot publish a report or matrix entry.

Allow up to 24 minutes for the run. Cleanup checks ownership before removing resources. After host loss or a forced kill, inspect leftover containers and volumes and verify ownership before manual removal. The normal comparison workflow continues to use fresh servers.

## Manual Bichon adapter comparison

The [Bichon adapter comparison workflow](../../.github/workflows/backend-compatibility-test.yml), constrained by [bichon_workflow.py](../../tools/compatibility/bichon_workflow.py), executes the fictional recipe on a standard public `ubuntu-24.04` runner. After reviewing and merging its source, the owner selects **Actions → Backend Compatibility Test → Run workflow → main → bichon**. The default **latest-reviewed** selects **2.5.0**. Select **2.4.6**, **2.4.8** or **2.4.9** explicitly for earlier pairs. **baseline-control** repeats the baseline image. There is no arbitrary image, endpoint, credential or shell input. The assistant does not dispatch, rerun or approve it.

The job condition checks the original public repository and owner IDs, owner actor/triggering account, `main` and first attempt before runner allocation. Python repeats the event/identity/input checks and requires the checkout to match the run SHA with clean tracked inputs, before setup and again around execution. Start a new reviewed dispatch to retry; reruns are refused. The pinned checkout persists no credentials; Flutter 3.47.8 setup disables Actions caching and dependencies resolve with the enforced lockfile. The job grants only contents-read, references no configured secrets or signing environment, and uploads no artifacts or images. Its separate serial concurrency group does not cancel an active comparison. The job is capped at 25 minutes and recipe child at 15 minutes. No scheduled or automatic backend execution is enabled.

The recipe child receives an allowlist of tool variables, a fresh empty Docker configuration and its private temporary-directory/run scope. GitHub/Actions, signing and archive credential variables are excluded. The non-secret runner tracking marker is retained for host process cleanup; only the three explicit Bichon runtime variables reach the isolated container. Upstream images have no container network or host mounts. This uses Docker isolation on a disposable runner, not a guarantee against a container-runtime exploit. Standard public-runner eligibility does not verify account billing controls or authorize a paid fallback.

Preparation records a random run scope bound to that run ID, source and mode, with a mode-0600 record and mode-0700 directory. Every created container also carries `org.mailburrow.disposable-run`. Both the execution finalizer and an `always()` cleanup step query only that exact scope, verify Docker ID, approved image, nonce label and exact name, remove by ID and verify absence. Foreign/malformed ownership is refused; no broad prune runs. Generated recipe contexts, keys and receipts are removed with the owned directory. SDK/dependency files and pulled image layers can remain until the ephemeral runner is disposed. Missing records are a cleanup no-op; failed cleanup keeps the record for the final step to retry and cannot produce a passing result. Daemon failure, runner loss or an uncatchable termination can prevent finalizers; inspect the run outcome rather than assuming cancellation proves cleanup.

Only an exact successful receipt matching both fixed phase identities, all nine live check groups, all 13 separate injected fault cases, all five authorization controls, both captured schema receipts, the exact structural comparison and current input fingerprints can pass. Preparation and completion log the validated mode, with source at preparation, so the fixed candidate/control choice can be verified from job logs. The public summary contains the validated source/mode, fixed sampled outcome, injected-fault and authorization counts, reviewed schema-pin confirmation, explicit structural-review status and cleanup status; raw child output and failure reports are discarded. A failed recipe or receipt fails the job with a fixed diagnostic; reproduce with the local CLI for its bounded phase/stage diagnosis. Success remains **compatibility: untested** and does not promote the support matrix, complete-contract inventory, device scope or migration safety. A failed cleanup or interrupted execution cannot publish a passing summary.

```sh
python3 tools/compatibility/workflow.py --check-policy
python3 -m unittest discover -s tools -p 'test_bichon_workflow.py'
```

These unit tests simulate hosted authorization, receipts, subprocess failures and scoped cleanup. They do not establish that a hosted dispatch ran successfully. Application setup and interactive lab credentials are unaffected.

## Shared sampled-result reports and review proposals

[results.py](../../tools/compatibility/results.py) now supplies a common bounded summary for the Bichon, Mail-Archiver and Open Archiver comparison workflows. It validates the entire aggregate against the selected recipe's exact current expectation before crediting any live/fault/authorization counts. The table identifies both versions and each phase's covered groups, separate injected-fault counts and explicit authorization probes. It preserves structural review and **compatibility: untested**. A failed/missing result receives evidence_incomplete and zero passing coverage credit; no regression-versus-infrastructure diagnosis is invented without supporting evidence. Invalid/partial/old/type-changed receipts refuse rendering.

```sh
# Local, offline receipt validation. Omitting --input yields incomplete evidence.
python3 tools/compatibility/results.py --backend open-archiver --mode 0.7.0 --source-sha <40-lowercase-hex-commit> --input /path/to/aggregate.json --markdown
```

Local receipts have receipt_validation_only provenance. A matching JSON document is not independent proof of a GitHub run or its source; workflow helpers retain their owner/event/source/cleanup guards before using this renderer. Raw receipt text, error prose and arbitrary report fields never enter the summary. The existing full compatibility result schema/validator is separate and is not bypassed or populated with fabricated immutable evidence.

Each report includes a stable issue-proposal key scoped to backend/mode/platform/development adapter, plus an evidence fingerprint sensitive to receipt outcome, recipe inputs, coverage and structural review. Run time/URL and source-only changes do not churn the fingerprint when execution inputs are unchanged. This supports deduplicated create-or-update proposals; no issue is actually created here. Matrix proposals retain review_required or evidence_incomplete, support_change false and explicit remaining gates for complete contracts, native transport, released-adapter/device, upgrades, genuine expiry and support review. Neither report nor proposal changes inventory/support or publishes a PR.

This integrates the report foundation into manual summaries for all three backends. The optional managed-issue publisher below reconciles sampled reports; the independent optional draft writer below records sampled matrix evidence. The offline report layer executes no backend, requests no workflow grants and changes no app/setup/signing behavior.


## Optional sampled comparison issues

Backend Compatibility Test offers **publish**, default **false**. Leave it off for summary-only execution. The owner may enable it on a new main-branch run to create or update one sampled-result issue per backend/mode/development/Linux comparison. This is separate from release-discovery candidate issues; it never acknowledges discovery queue items or changes support.

The upstream execution job retains only contents-read permission and receives no write token. A separate short reporting job checks out the same source without persisted credentials and receives contents-read, Actions-read and issues-write permission. It runs no server, Docker or Flutter command. The closed workflow policy retains owner/repository/main/first-attempt checks, pinned actions, non-cancelling per-backend concurrency, skipped caches and no artifacts. There are no schedules or historical backfill.

Before any issue mutation, [sampled_publication.py](../../tools/compatibility/sampled_publication.py) independently checks current main, exact run/source/workflow/actor/attempt identities and the completed `comparison (<backend>)` job through bounded GitHub API requests. Passing coverage requires every named execution step plus independent cleanup to have succeeded. A failed comparison with successful cleanup may publish evidence_incomplete; missing, cancelled, ambiguous, stale or cleanup-failed evidence refuses publication. No raw logs or uploaded receipt files are accepted. A completed comparison must be no more than fifteen minutes old.

Publication scans all issue states with bounded pagination, matches a deterministic marker/title, and requires one open, unlocked GitHub Actions bot issue with the exact managed template. Recognizable modified, foreign, locked, closed or duplicate matches refuse instead of overwriting or recreating them. Before updating, the publisher rereads the issue and execution; after creating/updating it reads the issue back and verifies identity and result. An identical fingerprint/status is GET-only, retaining the original evidence link. A changed fingerprint or outcome updates the same issue. This also recovers an issue created before a reporting interruption; no write request is automatically retried.

The issue links the original run's detailed coverage summary instead of reinterpreting historical counts with today's recipe. Both sampled success and incomplete evidence keep compatibility untested. No support matrix, app version, source branch, customer server or release changes. The issue publisher creates no PR; matrix drafts use the independent option below.

GitHub issue edits have no compare-and-swap operation, so human edits can still race the final check. The marker/title scan is the binding; there is no separate durable sampled-issue ledger. Removing both identifiers or deleting an issue destroys that binding. Inspect a failed/uncertain publication before a new owner dispatch, and preserve managed identifiers. Closed/locked/edited issues require maintainer reconciliation; do not enable repeated runs to bypass a refusal. Hosted mutation, interruption/recovery and notification-delivery acceptance remain distinct from the fictional regression tests.


## Optional sampled matrix drafts

Each manual comparison also offers **draft_matrix**, default **false**, independently of issue publication. Only a successful comparison may reach the separate draft writer; it verifies the same exact owner/main/source/attempt, successful named steps, fresh completion and independent cleanup as sampled issue publication. Failure, cancellation, incomplete evidence and cleanup failure cannot produce a matrix draft.

The writer supports nine distinct backend and mode combinations and can record one entry per comparison in [backend-sampled-matrix.json](../../config/backend-sampled-matrix.json). This is a **sampled development evidence matrix**, separate from the released-support inventory. Every entry stays review_required with compatibility untested and explicit remaining contract/native/released-device/upgrade/expiry/support-review gates. Both candidate and identical-image-control modes are labelled. No support inventory, app version, source workflow or release file is changed.

A separate job receives contents-write, Actions-read and pull-requests-write, without issues-write or persisted checkout credentials. It runs no upstream code, server, Docker or Flutter. [matrix_drafts.py](../../tools/compatibility/matrix_drafts.py) validates the matrix, scans up to forty pages of twenty PRs (800 records), checks proposed public text through the privacy guard, and creates a deterministic proposal branch with one child commit of the verified source. Git objects are based on that source tree; only the matrix path is writable. Before opening a draft it verifies the remote diff, parent, file bytes and main/run evidence. Creation uses draft=true and disables maintainer edits; it reads the PR back and verifies repository, author, draft state, base/head and the single-file branch diff.

Existing equivalent open bot drafts are read-only no-ops retaining the original evidence link. An already recorded fingerprint in main produces no new branch or PR. A closed different-fingerprint proposal is history; an active different-fingerprint proposal requires manual reconciliation. Same-evidence ready/closed/merged/auto-merge-enabled, foreign, edited, duplicate or wrong-diff matches refuse. Only canonical bot-owned closed proposals with a different fingerprint are treated as history. Branches are immutable: the writer never PATCHes a ref/PR, force-pushes, marks ready, enables auto-merge or merges. An intact branch created before an interrupted PR request can be recovered when its exact evidence still matches; stale or edited orphan branches require owner reconciliation. Unreferenced Git objects may remain after a partial failure. No write request is automatically retried.

The PR marker/title and branch name are the bindings, without a separate durable proposal ledger. Removing identifiers or deleting proposals loses that binding; GitHub ref/PR APIs do not provide a single transaction. Human changes may race a final check. Inspect partial/uncertain writes before another owner dispatch. Existing records with changed recipe/schema vocabulary refuse instead of reinterpreting old counts; reconcile them manually. Generated draft PRs contain public sampled facts only, without private planning records.

Repository policy must allow GitHub Actions to create PRs. The workflow does not change that setting or introduce a PAT/App credential. PRs created with GITHUB_TOKEN do not ordinarily trigger further PR workflows; an automatic draft is not evidence that normal PR checks ran. The owner must arrange required checks and review before any merge. Hosted draft creation/recovery, notification delivery and operational acceptance remain distinct from local fictional tests. Schedules and historical backfill stay off.

Matrix PR pages stay at twenty records because full GitHub PR objects are much larger than issue-list objects. The shared one-megabyte response and JSON-complexity limits remain unchanged. An incomplete/over-capacity scan refuses publication; fixed diagnostic codes identify failures without echoing API bodies or exception values.

## Independent compatibility snapshot

From a trusted, up-to-date checkout of main, run `python3 tools/compatibility/watchdog.py` outside Actions. This GET-only command checks the local workflow policy, reads both dedicated public state branches and compares a fresh scan of stable releases and published GitHub advisories against the saved observations. It runs independently of the Actions scheduler. Public API rate limits apply. A read-only `GITHUB_TOKEN` with public contents and Actions access is optional. No workflow runs, notifications or state updates are started.

- Check `discovery_at` and `advisory_at` for each backend. Missing, future, fixture or stale (48 hours or more) observations need attention. Live results never reset these saved timestamps.
- Review new, changed and no-longer-listed numeric release IDs. A changed fingerprint can reflect inventory or resolution changes. Absence from a stable feed does not prove deletion. An incomplete scan omits its counts or IDs. Published and retained advisories require review.
- Inspect pending and overdue (seven days) counts and the oldest pending time. The ten most recently observed pending IDs use first-seen time, with larger IDs first for ties. Review individual queued releases before reporting. A fresh poll does not acknowledge older items. Discovery and health can exit with attention while the separate save job succeeds. Verify both the job and saved state before repeating anything.
- `pending_source_matches` lists recent pending IDs whose saved and freshly scanned observations agree with a reviewed candidate release ID, stable tag and source commit. A missing match calls for manual review. A match alone cannot verify image provenance, authorize a run, confirm issue delivery or establish support.
- For each of the two workflows, check availability and unsuccessful runs. The estimate covers runs **created** in the preceding seven days and rounds each non-skipped job up to whole minutes (minimum one). To include retired workflows during migration, Monitor also checks up to 200 repository-wide manual dispatches in that window and counts only retired compatibility paths. Prior-window starts, deleted runs, unrelated CI and actual billing are outside its scope. A rerun, unfinished run, missing jobs, unexpected runner, more than 20 runs per workflow or 20 jobs per run, or incomplete API data makes the aggregate unavailable. Check Actions directly in that case.

The per-workflow `unsuccessful` counts describe recent history and do not change the exit code by themselves. Exit 1 indicates attention, including incomplete evidence, an inactive workflow or reaching the 120-minute workload target. Exit 2 indicates a refused snapshot. Exit 0 only covers the observed snapshot. Active manual workflows do not establish scheduled operation. Verify usage and paid-usage controls separately. This command neither enforces a spending limit nor confirms notification delivery.
