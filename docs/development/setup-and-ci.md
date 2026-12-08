# Setup and automated checks

[Main documentation index](../../README.md) · [Contributing](../../CONTRIBUTING.md) · [Documentation rules](documentation.md)

## Flutter checks

The `Flutter checks` workflow runs on pushes and pull requests, and can be started from the Actions tab with **Run workflow**. The tracked-file privacy job has a ten-minute total limit for the complete Python tooling suite followed by privacy, documentation and backend metadata checks. The full suite can exceed five minutes on hosted runners; all checks remain required.

It uses Ubuntu 24.04 and Flutter 3.47.8 stable. It installs the committed lockfile, runs analysis with info-level findings treated as failures, and runs all Flutter tests. A lockfile mismatch fails rather than silently resolving different dependency versions. Update the SDK pin deliberately when upgrading Flutter.

Only read access to repository contents is granted. No API keys, signing files, private server access or secrets are needed. This workflow does not build or sign APKs, publish releases or test iOS; see [iOS builds](#ios-builds).

Actions are pinned to verified commit revisions. New pushes to the same branch or pull request cancel obsolete runs. The Flutter analysis/test job has a 20-minute limit.

Local equivalents, from the repository root:

```powershell
flutter pub get --enforce-lockfile
flutter analyze --no-pub --fatal-infos
flutter test --no-pub
```

## Privacy guard

A separate dependency-free Python job scans tracked/non-ignored files and runs the Python helper and privacy regression tests. It does not print matched values or filenames. This is a pattern guard, not a security certification. Run it locally with `python tools/privacy_check.py` and `python -m unittest discover -s tools -p 'test_*.py'`. See [artifact privacy rules](../security/artifact-privacy-rules.md).

## Documentation checks

The same job validates local documentation links with `python tools/check_docs.py`. It has no network dependency. See [documentation rules](documentation.md).

## Backend compatibility metadata

The same Linux job validates the offline [backend compatibility inventory, example result, fictional discovery/state tests and manual-workflow policy](../testing/backend-compatibility.md). These commands use Python's standard library without network or remote state writes. The separate owner-only manual workflow defaults to discovering releases for all three backends with a contents-read job; an explicit save choice enables a separately guarded contents-write job for the dedicated data branch. It posts no issues and has no schedule, artifact/cache upload or signing access. See [manual discovery](../testing/backend-compatibility.md#owner-only-manual-workflow) and [durable history](../testing/backend-compatibility.md#durable-public-discovery-history).

The separate owner-operated **Backend compatibility report** workflow defaults to preview for one saved backend/release ID. Explicit publication grants issues-write only to its reporter; a separate contents-write/issues-read job independently verifies delivery before acknowledging the data branch. The four monitoring workflows share concurrency; all five compatibility workflows use the closed policy check. It uses standard public Linux runners and adds no signing, artifact/cache or scheduled path; see the [reporting procedure and failure limits](../testing/backend-compatibility.md#one-candidate-manual-reporting).

The owner-only **Backend compatibility health** workflow reads published advisories, retained advisory history, discovery health and workflow availability. Its reader grants contents-read/actions-read; saving defaults off and explicitly enables a separate contents-write job confined by code to a fixed advisory-only branch/file. It creates no issues and has no schedule. See [coverage, pagination and health-proposal limits](../testing/backend-compatibility.md#read-only-advisory-and-monitor-health-snapshot).

The separate **Bichon adapter comparison** workflow runs only by the owner on reviewed `main`, first attempt, with a fixed candidate/control choice. It uses standard public Ubuntu, contents-read only, pinned Flutter setup without Actions caching, a bounded secret-filtered recipe child and scope-verified cleanup. Each phase requires nine live groups, 13 separately identified injected transport faults and five real-server authorization controls; validated mode appears in job logs. It uploads no artifacts, changes no support claims and enables no schedule. See [manual execution and failure recovery](../testing/backend-compatibility.md#manual-bichon-adapter-comparison). Its hosted outcome must be verified separately from unit tests.

## Public PR text

Before creating or editing a PR, check the proposed title and body locally:

```sh
python tools/check_pr_text.py --title "Describe the change" --body-file path/to/pr-body.md
```

The separate `PR text privacy` workflow checks titles and descriptions on opening, editing, reopening, new commits and ready-for-review events. It reads the event JSON from a file, never interpolates PR text into shell commands, uses a read-only token and runs no signed or native builds. It reuses the strict privacy classifier and adds known private-repository/run references, internal conversation/session/task links, distribution approvals and internal build-status patterns. It reports fixed labels rather than matched text. Legacy product names, public CI links, generic tool attribution and explicit public-share/artifact links remain allowed.

This is a bounded pattern check, not a guarantee that all private planning prose is detected. CI runs after text is posted; it cannot prevent or retract initial publication. The local preflight and direct review are required for that boundary. Commit messages and published history are outside this text check; keep session links out of commit trailers too. A failed check reports a problem; repository branch rules determine whether it blocks merging.

## iOS builds

The `iOS checks` workflow (`.github/workflows/ios-checks.yml`) runs on pushes to `main`, on pull requests and from the Actions tab with **Run workflow**. On a standard `macos-15` runner, which is free in public repositories, it runs the privacy check and its tests, `flutter analyze` and the full Flutter test suite under macOS, then builds an unsigned iPhone simulator app. The macOS test run matters because Apple's trust evaluation differs from Linux and Android for imported CA path-length limits. A manual run can also boot a disposable simulator for the synthetic smoke tests.

It grants read-only access, keeps no Git credentials, uses no secrets, signs nothing and uploads no artifacts; logs show only public tool versions and the bundle ID. Never move it to a larger macOS runner, which is billed even in public repositories. It does not cover a real iPhone, file dialogs, signing or distribution. To build locally, use Xcode on macOS (`flutter run` or `flutter build ios`). Signed iOS distribution is handled privately by the maintainer and is not part of this repository.

The `iOS TestFlight` workflow (`.github/workflows/ios-testflight.yml`) is the owner-only distribution route built on the feasibility pattern. `SIGNING_ENABLED: 'true'` switches it on; setting it to `'false'` stops every run at preflight. The maintainer-generated recipient certificate `tools/ios_transfer/testflight-recipient.crt` and its pin are committed. Before using the profile, `tools/ios_profile.py verify-cms` checks its CMS signature with OpenSSL 3 against Apple Root CA only, picked from the runner's system roots by its pinned SHA-256 fingerprint with every default trust store disabled. The single signer must be Apple iPhone OS Provisioning Profile Signing, issued by Apple iPhone Certification Authority. A chain to Apple Root CA alone is not enough, because developer certificates also chain to it. Before any secret is read, `tools/ios_tools_check.py` requires the pinned Xcode 26.2 developer directory and version, system tools resolving to `/usr/bin` with valid Apple signatures, and an Apple-signed `altool` whose resolved path stays inside that exact Xcode app bundle. `altool` can live in `Contents/SharedFrameworks`, outside `Contents/Developer`; another Xcode installation, a similarly named sibling directory or an escaping symlink is refused. This checks the hosted image's Apple binaries. The separately selected Homebrew OpenSSL 3 binary is trusted as part of the hosted image rather than by Apple signature, and the job logs its version. Apple acceptance of the directly signed IPA is shown only by a real upload.

1. **Preflight.** The owner starts it from **Actions → Run workflow** on `main` with the version (must equal `pubspec.yaml`), an unused build number, the full SHA of the reviewed commit (must equal the run's commit) and an upload choice (off by default). A Linux preflight checks the owner, branch, first attempt and these inputs.
2. **Build.** A secret-free macOS job builds and scans the unsigned device app for that version and build, then encrypts it to the pinned recipient.
3. **Sign.** The signing job runs only after the owner approves the `ios-testflight` environment in the GitHub interface, on a fresh hosted runner that checks out only the reviewed helpers at the run SHA. It refuses a checkout or remote `main` tip that no longer equals the reviewed commit, including a second check before identity import and upload. It:
   - decrypts the bundle;
   - authenticates the App Store profile's Apple signature, then checks its fields with [ios_profile.py](../../tools/ios_profile.py): this app and team, no devices, no debugging, unexpired, exactly one certificate;
   - imports the distribution identity into a temporary keychain and checks it matches the profile;
   - embeds the profile and signs nested code, then the app, with entitlements derived from the profile;
   - verifies that the embedded profile bytes are unchanged, rechecks all its fields and requires exactly the derived, typed entitlements, then scans the IPA;
   - independently checks the received bundle version and build before importing any identity.
4. **Upload.** Only when selected, the job uploads with the App Store Connect key.

Secrets and their use:
- the environment secrets `TESTFLIGHT_TRANSFER_KEY`, `IOS_DISTRIBUTION_P12_BASE64`, `IOS_DISTRIBUTION_P12_PASSWORD`, `IOS_APPSTORE_PROFILE_BASE64`, `ASC_API_PRIVATE_KEY_BASE64`, `APPLE_TEAM_ID`, `ASC_API_KEY_ID` and `ASC_API_ISSUER_ID`;
- each one appears only in the step that needs it.

Account identifiers use environment secrets so GitHub masks step metadata. Secret-bearing scripts disable tracing and automatic export before expanding values, move them to unexported locals and remove exported originals before launching child tools. Certificate fingerprints stay in local files, not job environment exports. Output uses fixed messages; cleanup removes the keychain, keys and work files. Host regressions cover invalid profile fields, embedded-profile mismatch, stale source and secret fragments under tracing/export-all; they do not prove native signing or Apple acceptance.

The `iOS signing feasibility` workflow (`.github/workflows/ios-signing-feasibility.yml`) is a manual check that uses fictional material only. Every job independently accepts only the repository owner's account, `main` and a first attempt; partial reruns cannot reuse a successful Linux preflight to bypass those checks. One `macos-15` job builds an unsigned device `Runner.app` with no secrets and scans it. A second, fresh `macos-15` job checks out only the reviewed extraction, scan, reporting and cleanup helpers, including the scanner's `artifact_structure.py` and `signature_origin.py` imports. It verifies the bundle's digest and extracts it with fixed path, type and size limits. The helper refuses control characters, NUL-truncated names, case/Unicode aliases and malformed or oversized metadata; it validates public version/build values before printing them. It signs nested frameworks and then the app with a throwaway self-signed identity in a temporary keychain, trusted only for the code-signing policy on that disposable runner, with its fingerprint saved before the trust change so cleanup targets that exact certificate even after partial setup failure, verifies the signatures and scans the result.

The encrypted transfer path uploads only CMS ciphertext, kept for one day. It remains a dummy-material prototype: a reviewed public recipient certificate at `tools/ios_transfer/dummy-recipient.crt` and its **DER certificate SHA-256 fingerprint** must be configured first. An unset placeholder stops the Linux preflight before macOS allocation; an absent, invalid or mismatched certificate fails with a fixed message. Obtain the public fingerprint with `openssl x509 -in tools/ios_transfer/dummy-recipient.crt -noout -fingerprint -sha256`, remove colons and use lower-case hex in the workflow. This fingerprints the certificate's DER encoding, not the PEM file bytes. Commit only fictional public certificate material. The [recipient guide](../../tools/ios_transfer/README.md) separates local key generation, environment-secret storage and committing the public `.crt` certificate. All PEM files remain ignored; an active pin requires a tracked matching public certificate.

The build uses OpenSSL 3 CMS AuthEnvelopedData, AES-256-GCM and RSA-OAEP with SHA-256/MGF1-SHA-256. The bounded [envelope checker](../../tools/ios_transfer.py) accepts only the reviewed DER layout, one RSA recipient, a 12-byte GCM nonce and a 16-byte tag. OpenSSL performs all cryptography. The signing runner checks ciphertext format and digest before using its key; unauthenticated CMS, weaker settings, malformed/oversized input and trailing data are refused. The runner is checked before the secret-bearing step. That step disables shell tracing and automatic export before handling the key, removes it from the exported environment, writes it with restrictive permissions, and removes the key file. A synthetic regression starts the script with tracing/export-all enabled and checks both output and child-process inheritance. Its exit trap discards plaintext on every failure, including early digest/key errors; extraction follows only authenticated decryption and the plaintext digest check.

The signing job names the `ios-transfer-dummy` environment. Configure the dummy key **only as that environment's** `DUMMY_TRANSFER_KEY`, with owner review and `main` deployment restrictions. The workflow references it in one step; YAML alone does not prove that the environment protections or secret scope are configured. A fresh owner-started run must demonstrate the approval wait and full encrypted round trip. The prototype selects OpenSSL 3 from the hosted image's standard Homebrew paths; exact tool version/provenance review remains separate before production credentials. This certificate and key are fictional transfer material and sign nothing.

Native failures use the bounded [failure classifier](../../tools/ios_failure_summary.py); signed-scan failures use a separate [finite category reporter](../../tools/privacy_failure_summary.py). Both emit fixed labels and withhold raw output. Cleanup uses a [process supervisor](../../tools/bounded_command.py) for all removal commands, with non-interactive privileged supervision for certificate deletion, fixed failure messages and a reserved step/job time budget. Admin trust removal is omitted: certificate deletion does not prove its trust settings are removed, so this fictional fixture relies on hosted VM disposal for residual trust. Identity creation rejects unknown or self-hosted runner environments before changing trust. A cleanup pass covers temporary material removal, not a verified trust-database reset. Host tests exercise the exact sparse helper set and cleanup wiring; a fresh manual macOS run is still needed to validate native behavior. No dependency resolution or project build step runs in the signing job. It uses no Apple certificate, profile or key, produces nothing installable and uploads nothing to Apple; only the encrypted handover is uploaded, for one day.

## Manual Android test APK

`.github/workflows/android-test-apk.yml` runs only on request: push a commit whose message contains `[build apk]`, or start it from Actions, Android test APK, Run workflow. On other pushes the job is skipped and uses no minutes. It builds a debug APK for 64-bit phones on Linux and uploads it with a SHA-256 checksum as the `mailburrow-test-apk` artifact, kept for 3 days. The run's **Summary** page (on the website) shows a download link and the same link as plain text to copy, plus the checksum, and the link is also posted as a notice annotation on the run and as the only output of the **Download link** step (for the GitHub mobile app, which doesn't show the Summary); downloading still needs a GitHub sign-in. It uses no signing secrets and creates no tag or release.

The APK is debug-signed and installs as MailBurrow Preview (`com.kuncarlos91.mailburrow.debug`). Every run signs with a fresh throwaway debug key, so remove any earlier debug install first; otherwise Android reports "App not installed".

## Build information

Release builds supply version/build values to Settings through the `MAILSHELF_BUILD_VERSION` and `MAILSHELF_BUILD_NUMBER` Dart defines. Unstamped local builds say build information is unavailable.

## Signed Android releases

Signed release APKs are built locally by the maintainer; see [Android signing](../releasing/android.md). The keystore and its passwords never go in Git or CI logs.

## Android saved-file MIME regression tests

After Flutter has prepared the Android project, run `android/gradlew.bat -p android :app:testDebugUnitTest` on Windows, or `android/gradlew -p android :app:testDebugUnitTest` on a POSIX host. The JVM-only `SavedAttachmentTypesTest` covers stable PDF viewer types, provider changes, independent documents and cleanup. JUnit is a test-only dependency and is not included in release runtime dependencies. Native compilation and Downloads/cloud-provider device checks remain necessary; these policy tests do not prove system chooser behavior.
