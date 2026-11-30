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
