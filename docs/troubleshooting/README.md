# MailBurrow troubleshooting

[Main index](../../README.md) · [Setup guide](../setup-guide.md) · [Playbook](../PLAYBOOK.md)

For first-time setup problems (API not enabled, key, HTTPS address, Tailscale), start with the [setup guide's checks](../setup-guide.md#if-something-goes-wrong).

## Identify the installed build

Settings shows the app version and build. Include it, with your device and OS version, in any report. On Android, the release app (`com.kuncarlos91.mailburrow`) and debug builds (**MailBurrow Preview**) are separate apps with separate saved settings.

If Android says **App not installed** when updating, the new APK was signed with a different key from the installed app (for example a debug build over a release build). Uninstall the old app first; you will need to enter your server and key again.

From 0.4.0, saved archives use format v3. An unreadable or newer-format archive index is preserved. Ordinary Connect and Forget do not reset that index. Retry with a compatible build and report only the app version and sanitized error; do not share secure-storage contents or uninstall/clear app data as a first recovery step. If no compatible build helps, setup offers **Remove all saved archives…** only in this situation; after confirmation it removes every saved archive and key on this device (never server mail), and you add your archives again with their keys. If removal fails, retry the confirmed reset: it retains the unreadable index until credentials have been removed successfully. An unreadable legacy connection also offers this reset.

With several saved archives, a failed switch shows the archive's name and returns to setup: use **Retry saved connection** for that archive, or pick another from **Saved archives**. The previously open archive stays saved. Check that archive's server and private network as for a single connection. If its key was revoked or expired, use **Enter a new key for <name>** and paste a new key for that archive; the saved key is not sent again.

## Connection and request failures

From 0.4.0, setup asks for the server type (Mail-Archiver or Open Archiver; Bichon from 0.5.0); select it before entering the key. Changing type, reopening setup or cancelling setup clears the unsaved key; the saved active connection stays intact. If a connection fails after a type change, check the chosen type and re-enter that server’s key. Builds before 0.4.0 support Mail-Archiver only. Open Archiver setup, including the read-only role, is in the [setup guide](../setup-guide.md#open-archiver-step-1-create-a-read-only-role). From 0.5.0, setup also offers Bichon, which uses an **access token** for a read-only user (Member with Account viewer access); see [Bichon steps 1 and 2](../setup-guide.md#bichon-step-1-create-a-read-only-user). For a Bichon archive, credential messages say "access token" and recovery offers **Enter a new access token**.

| Symptom | Checks/recovery | Relevant component |
| --- | --- | --- |
| Unable to connect/timeout | Check the HTTPS host/base path and that any private network (such as Tailscale) is connected on the phone. Reconnect and Retry. Do not expose the home server to fix a phone issue. With no network but a VPN such as Tailscale still on, the error can take about 10 seconds; **Cancel** on the Connecting and Opening screens and in the account list stops waiting. | archive_api.dart, state/archive_session.dart |
| Certificate could not be verified | Operator checks name/certificate/chain and device time. For a private CA or self-signed server, add the archive's own certificate (setup → Advanced, or Archives → ⋮ → Certificate). Review the [CA trust limits](../setup-guide.md#your-own-certificate) before trusting it: an imported root or intermediate CA's own path-length limit may not be applied (Android doesn't apply it). Never disable certificate validation. | validateServer, platform TLS, `ArchiveTrust` |
| Archive's own certificate can't be used | Saved certificate record missing, damaged, bound to another address or from a newer version. Replace or remove it under Archives → ⋮ → Certificate; the archive never connects without it. | `ConnectionStore`, `SavedCertificateUnavailable` |
| Key not accepted (401) | Confirm the key belongs to this archive; the server operator can replace or revoke keys. Never paste a key into a report. | ArchiveFailure/readableError |
| Permission denied (403) | Endpoint authorization differs: working stats do not prove mail/download access. Operator checks scope. | archive_api.dart |
| API/message unavailable (404) | Check API compatibility and message/account existence; do not guess new paths. | archive_api.dart |
| Unexpected response | The response didn't match the server type's tested contract: a different service at that address, the wrong server type selected, or an unsupported server version. Check type, address and version; do not loosen parsing. | readableError, backend adapters |
| Too many requests (429) | Wait before retrying. Mail-Archiver allows 120 requests a minute by default, Open Archiver about 100 per client IP address. Multiple devices or keys behind one address may share its budget. | readableError |
| This source keeps full original messages… (Open Archiver) | The source has Preserve Original File turned on, so its messages include every attachment. MailBurrow refuses them before downloading anything. Use Open Archiver's website for that source. | open_archiver_api.dart |
| Open Archiver did not say whether this source keeps full original messages… | The source's settings didn't state Preserve Original File, so the app treats it as unsafe to open. Check the Open Archiver version (0.6.2 is tested). | open_archiver_api.dart |
| Open this message from its mail list / Open the message again to save this attachment (Open Archiver) | The app opens only messages it listed in this session, and saves attachments only from a message it opened. Go back to the list, open the message, then save. | open_archiver_api.dart |
| The archive is still loading its folders / could not load its folders (Bichon) | Bichon reported its folder list as still being fetched or failed. Wait and retry; check the server if it persists. This is not a version problem. | bichon_api.dart |
| Bichon returned a response MailBurrow doesn't recognize… | The response didn't match the contract tested with Bichon 2.4.2: the wrong server type or address, or another Bichon version. Check type, address and version. | bichon_api.dart |
| Bichon folders show no message counts | Expected: Bichon reports the mail server's count, not the archived one, so counts are hidden. Opening a folder shows its exact total. | archive_capabilities.dart |
| Only some Open Archiver sources appear | The key's user role decides which sources it can read. An administrator adds the source IDs to the role's policy (**Admin → Roles**). | Open Archiver role policy |
| Response too large | Ordinary API responses are capped at 8 MiB; Open Archiver message detail has a 40 MiB response cap and a 10 MiB decoded-message cap. Use the archive website for that response; review memory/performance before increasing limits. | decodeArchiveJson |
| Folders unavailable | Retry after network recovery. Check account permissions/returned folders. Missing Inbox may be a server sync issue; do not invent it locally. | loadFolders, flattenFolders |

## Mail, search and layout

| Symptom | Interpretation/next step |
| --- | --- |
| Slow search | The server runs queries. Watch the progress/elapsed feedback; old results are not a completed new search. Report approximate duration, query type and archive size without private query contents. |
| Empty results | Check folder/query/date/direction/sort filters; clear/reset deliberately. Empty differs from failed. |
| Need a distant page | Tap the page counter and use Go to page. |
| Large-text filter clipping | Report device, orientation and text size. Reducing accessibility scaling is not the fix. |
| Missing message date | Malformed or missing dates show as unavailable; dates without a zone are labelled time zone unspecified. |
| Simplified layout/text | Expected safety/performance fallback for complex HTML. Remote resources stay blocked. Report unreadability with a synthetic reproduction. |
| One message freezes | Record build/device, approximate size and formatting type. Do not paste private bodies. |
| No unread emphasis | Not implemented; opening a message does not change its server unread state. |

## Attachments

Attachment downloads are capped at 50 MiB and two minutes in total, with a 30-second idle timeout. For larger files use the Mail-Archiver website. During a download choose Cancel download or Back; after the destination picker opens, use its Cancel. Partial temporary files are cleaned up; files you saved are never deleted by the app.

Save and Open have separate confirmations. There is no malware scanning; do not open suspicious files to diagnose the app.

| Symptom | Next step |
| --- | --- |
| Cancelled save | Expected; no Open action appears for a cancelled save. |
| Could not save | Check the destination/provider/storage and retry. An incomplete provider file may remain. A new download needs network access. |
| Unavailable after leaving/reopening the reader | Open handles last only for the reader session. Use Files or save again. Moving/deleting a file or provider permission changes also end access. |
| Cloud provider (for example Nextcloud) fails to open | Try saving to local storage to compare, and report the provider, file type and whether it failed on the first or a later Open. |
| Wrong viewers offered for a PDF after repeated Open | Current Android source retains the saved PDF type during the reader session. If it still happens, report build, storage provider, first versus later Open and offered app categories; omit filenames, paths and contents. A PDF extension is not proof of safe content. |
| No viewer | Use Files or a trusted viewer for the expected format; do not execute an attachment to diagnose it. |

## Demo mode

| Symptom | Interpretation/next step |
| --- | --- |
| A "Demo · sample mail" bar is showing | You're in the built-in demo: all mail is fictional. Tap **Exit** on the bar, or **Settings → Exit demo**. From 0.6.0, the app reopens the archive you had open before the demo; otherwise it returns to setup. |
| Try the demo button is missing | It's hidden while the demo is already open, for example on Connection settings opened from the demo. Exit the demo first. |
| Could not open the demo | The bundled sample data could not be read. Try again; if it keeps failing, report the app version and device. |
| My saved server is gone after the demo | The demo never changes a saved connection. On setup, use **Retry saved connection**, or reopen the app to restore it. |
| A demo link doesn't load or shows an unrelated page | Demo links use reserved documentation domains, not real customer addresses, so they may not load or may show a general informational page instead of a working service. That's expected; the demo itself made no network request, and the browser opened only because you confirmed the link. |

## Settings and persistence

Totals cover all accounts accessible to the key, not only the selected account. Failed information refresh hides stale details until recovery.

Updates installed over the existing app keep your saved connection. Disconnect and forget removes saved settings without revoking the server key. If startup restore fails, it can be retried.

### App lock

| Symptom | Checks/recovery |
| --- | --- |
| The App lock switch explains that a screen lock is needed | The phone has no PIN, pattern, password, fingerprint or face set up. Set one up in the phone's settings, then try again. |
| Turning app lock on or off, or changing its timing, did nothing | The phone's prompt was cancelled or failed; the setting changes only after a successful unlock and a successful save. A message says when saving failed. |
| "Too many attempts" on the lock screen | The phone is temporarily locking out biometrics. Wait, then unlock with the device PIN, pattern or password. |
| "This device has no screen lock" on the lock screen | The screen lock was removed after app lock was turned on. Set a screen lock up again, then unlock. MailBurrow can't bypass it. |
| "App lock settings could not be read" | Secure storage couldn't be read or the setting is damaged. **Try again**; if it persists, **Unlock and keep app lock on** saves a fresh setting (lock on, 1 minute) after unlocking. The lock is never turned off by an error. |
| It asks to unlock every time I come back | The timing is **Immediately**, or more time passed than the chosen timing. Change it in **Settings → Lock after leaving**. Fully closing the app always locks it. Time spent in the system save screen counts as time away. |
| The recent-apps preview still shows content (Android 12 or older) | Hiding the preview without blocking screenshots needs Android 13 or later. Older Android versions get a best-effort cover only. |

## Account selector

- Use Switch account in the app bar, tap the current account, or select an accessible account in Settings. Only accounts the server returns for the current key are offered; missing accounts need permission/sync checks on the server.
- Switching progress stays visible while the selection is saved and the new account's mail and folders load.
- Selecting another account returns to Mail, resets query/filters/folder/page and loads that account's data. A failed load never shows the previous account's mail.
- Previously selected account unavailable means the server no longer returned the remembered account; the app falls back to an accessible account with a notice.
- Could not save the account selection securely leaves the old account selected. Check device secure storage and retry.
- Cancelling the picker or selecting the active account does not reload mail.

## Safe bug report

Open a [GitHub issue](https://github.com/Kuncarlos91/MailBurrow/issues) with device/OS, app version/build, steps, expected and actual behavior, and whether a private network was connected. Approximate timing, synthetic file/message characteristics, orientation and text scaling help.

Exclude keys, passwords, private hosts, real message contents, raw logs and unredacted screenshots. Security concerns follow [SECURITY.md](../../SECURITY.md).

## Developer verification

Use the playbook source map and synthetic regression tests. Privacy scans are bounded patterns, not independent audits. Native permissions require real providers/devices; host mocks alone do not prove a fix. See [setup and CI](../development/setup-and-ci.md).

## Build or release privacy failure

Start with the [artifact privacy investigation guide](artifact-privacy.md) for a blocked release scan. Do not diagnose it as an app crash.

## Windows Android build environment

If Flutter uses Android Studio's bundled Java and cannot initialize the Windows-ROOT trust store, select a compatible Windows JDK with a process-only Gradle Java-home override. Do not disable TLS or change global SDK settings to work around it.

A direct Gradle release after tests can fail on missing IntegrationTestPlugin because generated registration is still for development. Run Flutter's release build command so it regenerates production registration. Do not hand-edit the generated file, remove integration tests, or add dev plugins to production.

### Opt-in local Android file diagnostics

A local diagnostic build can add `--dart-define=MAILSHELF_FILE_DIAGNOSTICS=true`. Default builds do not enable this tracing. Native events use only fixed MailShelfFiles categories for grant retention, saved-reference registration, release and the Open outcome; never add URIs, file names, provider exception messages, attachment bytes, server settings or keys. This is local logcat output, not an analytics upload. Read only the MailShelfFiles tag and do not share broad device logs.

While an archive is opening, Cancel is unavailable during the secure-storage commit and once the archive is open. Before that commit, cancelling never activates the abandoned attempt. From 0.6.0, cancelling a switch reopens the archive you had open before it; cancelling at startup, or again while that archive reopens, returns to setup, where Retry starts another attempt.

Reader cancellation fix: Back during a message load cancels that reader’s network calls rather than only hiding the result. Build 26 predates this fix; its successful navigation checks do not establish that its transport stopped. Validate a newer fixed APK separately, with its own source/hash and cancellation evidence.

### Attachment finished downloading while app lock was covering the reader

No new save dialog opens over the lock screen. Unlock and choose Save again; the unexported temporary download is removed. If a system picker was already open, use that picker's own save/cancel controls. App lock does not revoke files already saved or opened in another app.

## Manual iOS signing feasibility

The fictional-material workflow can pass its unsigned device build and safe extraction, then fail while signing nested code. Its [failure classifier](../../tools/ios_failure_summary.py) emits only fixed categories: `signing-certificate-untrusted` suggests an incomplete trust chain, while `keychain-access-denied` also covers identity/key access failures. `unclassified-native-failure` preserves the failure without exposing log text. A category is a diagnostic clue; inspect the reviewed configuration before choosing a fix.

The workflow applies code-signing trust to its throwaway certificate only on a fresh disposable hosted runner and saves the fingerprint first, so cleanup can target that exact certificate after partial setup failure. Identity creation refuses a missing or non-`github-hosted` `RUNNER_ENVIRONMENT`; the job also pins the standard `macos-15` label. Cleanup omits admin trust removal because that operation can block in a non-interactive session. A timeout does not identify the underlying cause: an authorization prompt is a hypothesis, not an established diagnostic. Deleting the certificate is distinct from [removing its trust settings](https://github.com/apple-oss-distributions/Security/blob/main/SecurityTool/macOS/security.1); residual fictional trust is left for [hosted VM disposal](https://docs.github.com/en/actions/reference/runners/github-hosted-runners). A successful cleanup step covers temporary keychain, certificate and file removal, not a verified reset of the trust database. Do not reuse this fixture on a persistent or self-hosted machine. Valid Apple-issued signing identities should use their normal chain without this fictional trust override; this fixture does not establish valid Apple export or installation. See [Apple TN3161](https://developer.apple.com/documentation/technotes/tn3161-inside-code-signing-certificates).

If the signed result's privacy scan fails, the [category reporter](../../tools/privacy_failure_summary.py) emits only a reviewed finite set of scanner labels; unknown strings, values and filenames stay withheld. `none recognized` does not mean a privacy pass: the scanner may have failed before inspection. The signing checkout must include `artifact_structure.py` and `signature_origin.py`, which `privacy_check.py` imports. A host regression test runs the real scanner using exactly that sparse helper set. Copying and packaging have separate fixed failure messages; never print the raw scan log to diagnose them or relax the classifier to pass an uninspected artifact.

Cleanup supervises each keychain, certificate and temporary-file removal command with a 20-second deadline and a short termination grace period. The timer stays in a separate process, so a child cannot cancel it by resetting its alarm. Privileged commands use non-interactive `sudo` with a privileged inner supervisor and a 26-second outer deadline. Timed-out process groups are terminated, all removal commands are attempted, and any failure makes cleanup fail with a fixed label. The cleanup step has 3 minutes; the job's 30-minute budget exceeds the sum of its step limits to reserve cleanup time. Cancellation can still interrupt cleanup, and archived logs may be unavailable; no timeout setting guarantees log retention. The fixture runs only on disposable hosted runners.

The encrypted-transfer prototype stops at preflight while the recipient fingerprint is unconfigured. A configured pin with a missing certificate is an incomplete commit: check Git tracking and use the public `.crt` certificate path. Do not remove the general PEM ignore rule. The intentional disabled state is tested separately and cannot start macOS jobs. `Transfer recipient certificate mismatch.` also covers an absent or unreadable certificate; compare the reviewed public certificate's DER fingerprint, never a pasted private key. `Transfer envelope format refused.` means the [bounded format check](../../tools/ios_transfer.py) rejected the container, algorithms or limits; it is separate from OpenSSL's authentication check. Early failures, tag/key/digest failures and output-removal errors must leave no reusable plaintext. Before starting the encrypted-transfer check, review the public recipient and keep its dummy key only in the protected environment; verify approval waiting and a clean round trip in that deployment. Secret-handling scripts explicitly turn off tracing and export-all before expanding a key; do not rely on log masking to hide transformed values. Local tests do not certify actual environment protection.

After a fix is reviewed and merged, the repository owner starts a **new** manual run on `main`; reruns intentionally fail the first-attempt guards. Ordinary macOS tests or an unsigned simulator build do not establish that this separate signing experiment passed.

### Disabled TestFlight signing

The distribution workflow refuses preflight with `Signing is switched off by SIGNING_ENABLED.` while that lock is `'false'`, even if a recipient certificate is configured. Its profile helper now verifies the CMS signature before using the plist fields; fictional-chain tests do not prove Apple accepts the resulting IPA. Apple-tool checks run before secrets and require the selected Xcode version, valid Apple signatures and the exact app bundle boundary. `altool is not inside the expected Xcode` means its resolved path is outside that bundle or lookup failed; shared-framework tools inside the bundle are allowed even when outside `Contents/Developer`. Do not replace the boundary or signature checks with a broad path exception. Homebrew OpenSSL 3 is trusted as part of the hosted image and its version is logged; `OpenSSL version unreadable.` means the image changed shape and needs review. A stale or unavailable remote `main` stops signing before import/upload. Account identifiers belong in protected environment secrets because workflow variables appear in public step metadata. Do not enable shell tracing or automatic exports around signing values. See [CI configuration](../development/setup-and-ci.md).
