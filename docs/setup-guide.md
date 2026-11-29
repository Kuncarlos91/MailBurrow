# Setting up MailBurrow with your own archive

[Main index](../README.md) · [Troubleshooting](troubleshooting/README.md) · [Privacy notice](../PRIVACY.md)

MailBurrow is a phone app for reading the mail you already archive with [Mail-Archiver](https://github.com/s1t5/mail-archiver), [Open Archiver](https://github.com/LogicLabs-OU/OpenArchiver) or [Bichon](https://github.com/rustmailer/bichon). It talks only to your own archive servers, over HTTPS, with API keys or access tokens you create. This guide covers how the pieces fit together and the exact settings each one needs.

- **Mail-Archiver:** follow steps 1 to 4.
- **Open Archiver:** follow [Open Archiver steps 1 and 2](#open-archiver-step-1-create-a-read-only-role), then steps 3 and 4.
- **Bichon:** follow [Bichon steps 1 and 2](#bichon-step-1-create-a-read-only-user), then steps 3 and 4.
- **More than one:** set up one, then add the others in the app. See [several archives](#several-archives).

**Current release:** this guide covers [Android 0.6.0 (build 33)](releasing/android-0.6.0.md), including app lock and your own certificate per archive. iPhone and iPad builds are available from source; see [platform status](testing/status.md).

**Earlier versions:** Open Archiver, the server-type choice and several saved archives need MailBurrow 0.4.0 or later. Bichon needs MailBurrow 0.5.0 or later. App lock and your own certificate need 0.6.0 or later.

The [website guide](https://mailburrow.pages.dev/setup.html) covers the same steps.

In 0.6.0, the version/build appears at the bottom of setup before connecting, matching Settings. Unstamped local builds say “Build information not supplied”.

To see what the app looks like before setting anything up, tap **Try the demo** on the setup screen: it opens fictional sample mail built into the app, with no server needed.

**Returning to your archive in 0.6.0:** exiting a demo or cancelling an archive switch can reopen the real archive that was open before it. Reopening contacts that server using its saved credential, and shows Opening with Cancel. Startup Cancel or cancelling again during this return stops at setup; a forgotten archive is not reopened. No new archive is added, but normal reopening may update the saved selection. In 0.5.0, demo exit and switch cancellation return to setup instead.

Checked against Mail-Archiver's [REST API guide](https://github.com/s1t5/mail-archiver/blob/main/doc/API.md), Open Archiver 0.6.2, Bichon 2.4.2 Community, the TrueNAS Mail Archiver, Open Archiver and Tailscale apps, and Tailscale's HTTPS and Serve documentation, as of November 2026. Menu names can change between versions.

**iOS source identity:** development source uses `com.kuncarlos91.mailburrow`. Earlier TestFlight builds used `com.kuncarlos91.mailshelf`; the new identity installs separately and does not automatically migrate saved connections/Keychain entries. Keep the earlier app intact and enter credentials again in the new app. This source change does not establish a new TestFlight build or an iOS device pass.

## How it works

```mermaid
flowchart LR
  provider["Your mail providers<br>(IMAP, Microsoft 365)"] -->|"Mail-Archiver syncs"| archiver["Mail-Archiver<br>(TrueNAS app or Docker)"]
  archiver --- db[("PostgreSQL")]
  https["HTTPS front door<br>(Tailscale Serve or reverse proxy)"] -->|"plain HTTP on your server"| archiver
  phone["MailBurrow on your phone"] -->|"HTTPS + API key<br>read-only"| https
```

- **Your archive server does the archiving.** Mail-Archiver, Open Archiver or Bichon copies mail from your providers into its own storage. MailBurrow never connects to Gmail, Outlook or any mail provider, and never sees your mailbox passwords. Open Archiver works the same way as the diagram, with its own database and search service.
- **MailBurrow only reads.** It uses the server's API to list accounts or sources, folders and messages, run searches, and download attachments you ask for. It can't change, delete or send mail.
- **No offline mail cache.** Mail responses are processed in memory. Saved archive names, server types, addresses, API keys or access tokens, selected accounts or sources, imported certificates and app-lock settings are kept in the phone's secure storage. An attachment you save uses temporary storage during the save flow; the saved file stays where you pick. See the [privacy notice](../PRIVACY.md) for cleanup limits.
- **HTTPS is required.** The app checks the server's certificate and refuses plain `http://` addresses, so your key is never sent unencrypted.

## What you need

| Piece | Required? | What it does |
| --- | --- | --- |
| [Mail-Archiver](https://github.com/s1t5/mail-archiver), release **2607.3 or later**, or [Open Archiver](https://github.com/LogicLabs-OU/OpenArchiver) **0.6.2**, or [Bichon](https://github.com/rustmailer/bichon) **2.4.2 Community** | Yes, at least one | Archives your mail and provides the API. Mail-Archiver's API is **off by default**. Other Open Archiver and Bichon versions, and Bichon Pro/Enterprise, are unverified. Bichon needs MailBurrow 0.5.0 or later. |
| An API key or Bichon access token for that server | Yes | Lets the app read the archive with its user's permissions. |
| An HTTPS address with a **trusted certificate** | Yes | For example `https://archive.example.ts.net`. A publicly trusted certificate is easiest. Versions 0.6.0 and later can also use [your own certificate](#your-own-certificate) from a home certificate authority or a self-signed server. |
| [Tailscale](https://tailscale.com/) on the server and the phone | Recommended | Private access from anywhere, plus a free trusted certificate through Tailscale Serve. |
| TrueNAS | Optional | One easy way to run either server, through its community app. A suitable Docker host works too. |
| Your own domain and a reverse proxy | Optional | An alternative to Tailscale for the HTTPS address. |

## Step 1: Turn on Mail-Archiver's API

The API is controlled by the `Api__Enabled` setting. While it's off, every `/api/` address returns "not found", and MailBurrow reports *Archive API or message unavailable*.

**TrueNAS app:**

1. Open **Apps**, select **Mail Archiver** and choose **Edit**.
2. Under **Additional Environment Variables**, add **Name** `Api__Enabled` with **Value** `true`.
3. Save. The app restarts.
4. Check the app version is 2607.3 or later; update the app if it isn't.

**Docker Compose:** add this to the Mail-Archiver service's `environment:` list, then recreate the container:

```yaml
      - Api__Enabled=true
```

Optional settings, from Mail-Archiver's [setup guide](https://github.com/s1t5/mail-archiver/blob/main/doc/Setup.md):

- `Api__AllowAttachmentDownloads` is `true` by default. Leave it on, or attachment downloads in the app will fail.
- `Api__RateLimitPerMinute` is `120` by default. That's plenty for one phone. If you see *Too many requests*, wait a minute.

## Step 2: Create an API key

A key **inherits the permissions of the user who creates it**. A regular user's key sees only the mail accounts assigned to that user; an administrator's key sees every account on the server. For a phone, use a regular user that has only the accounts you want to read on it.

1. Sign in to Mail-Archiver's web interface as that user.
2. Open the **API Keys** page and create a key. Give it a clear name such as "MailBurrow phone", and an expiry date if you like.
3. Copy the key straight away. It starts with `ma_` and is shown only once.

Keep the key private. Never paste it into chats, issue reports or screenshots. If your phone is lost, revoke the key on the same **API Keys** page; an administrator can revoke any user's keys.

## Open Archiver step 1: Create a read-only role

Open Archiver's API needs no setting to turn on. What matters is which user owns the key, because **a key has its user's permissions**. An administrator's key can see and change everything on the server, so give the phone its own user with a role that can only read the sources you want on it.

1. Sign in to Open Archiver as an administrator.
2. Open **Admin → Roles** and create a role, for example "MailBurrow read-only".
3. Find the ID of each source the phone should read: open **Archive → Ingestion**, select the source, choose **View emails**, and copy the value after `ingestionSourceId=` in the resulting mail-list address (up to the next `&`, if present).
4. Enter this policy, replacing `SOURCE_ID` with that ID. To allow several sources, list each ID inside both pairs of brackets.

   ```json
   [
     {
       "action": ["read", "search"],
       "subject": "ingestion",
       "conditions": { "id": { "$in": ["SOURCE_ID"] } }
     },
     {
       "action": ["read", "search"],
       "subject": "archive",
       "conditions": { "ingestionSourceId": { "$in": ["SOURCE_ID"] } }
     }
   ]
   ```

   The first rule lets the user see the source; the second lets them read and search its mail. It allows reading/searching those sources and saving copies of their attachments, but grants no create, update or delete actions.
5. Create a user for the phone and give it this custom role. Do not substitute the built-in **End user** role (which permits changes/deletion) or **Read only** role (which can read every source).

## Open Archiver step 2: Create an API key

1. Sign in to Open Archiver as the phone's user from step 1, not as an administrator.
2. Open **Settings → API Keys** and choose **Generate API Key**. Give it a clear name such as "MailBurrow phone" and choose an expiry.
3. Copy the key straight away. It's shown only once.

Keep the key private, as for Mail-Archiver. If your phone is lost, revoke the key on the same page. When a key expires or is revoked, MailBurrow offers **Enter a new key** for that archive.

**What the app shows from Open Archiver:**

- **Sources appear as accounts.** Switch between them from the account row, as with Mail-Archiver accounts.
- **Search counts are estimates,** shown as "about N matches". Browsing a source shows exact counts.
- **There are no folders or server-wide totals.** Open Archiver's API has no folder browsing, and its totals are for administrators only. The reader shows each message's folder path instead.
- **Sources with Preserve Original File turned on are listed but their messages don't open.** Those sources keep each full original message, attachments included, so opening one would download every attachment without asking. Use Open Archiver's website for those sources, or keep the phone's role to sources without that option.
- **Searches can match text inside attachments.** Results can include full message text and extracted attachment text, not just the matching words. That text is held in memory, never displayed as attachment content, and discarded with the results; it isn't saved on the phone. Attachments themselves download only when you save one.
- **Rate limit:** by default, Open Archiver allows about 100 requests a minute per client IP address. Devices or keys behind the same proxy/address can share that budget. If you see *Too many requests*, wait before retrying; changing keys does not reset an IP-based limit.

## Bichon step 1: Create a read-only user

MailBurrow reads Bichon with an access token, and **a token has its user's permissions**. An administrator's token can change and delete mail, so give the phone its own user that can only view the accounts you want on it. Never enter your mailbox (IMAP) password in MailBurrow; the app only needs the token.

1. Sign in to Bichon as an administrator and add a user for the phone, for example "mailburrow-phone".
2. Give it the global role **Member**, which only lets it sign in.
3. Under the user's account permissions, give it the **Account viewer** role on each mail account the phone should read, and nothing else. Viewers can read and search mail and save attachments; they can't tag, repair or delete mail.
4. Leave the user's IP whitelist and rate quota at their defaults unless you need them.

## Bichon step 2: Create an access token

1. Create an access token for the phone's user from step 1, not for an administrator. Give it a clear name such as "MailBurrow phone" and choose an expiry.
2. Copy the token. Keep it private, as for an API key. Bichon can show the full token again later, so protect access to Bichon's own interface too.

If your phone is lost, delete the token in Bichon. When a token expires or is removed, MailBurrow offers **Enter a new access token** for that archive.

**What the app shows from Bichon:**

- **Bichon accounts appear as accounts** and its mailboxes as folders. Folder lists show no message counts, because Bichon reports the mail server's count rather than what is archived. Opening a folder shows its exact total.
- **Search looks for the words you type**, including punctuation such as `:` or `?`. Bichon's search operators (like `OR` or `-word`) are not used.
- **Messages open with remote content blocked.** The app never downloads a message's raw original; attachments download only when you save one.
- **Your Bichon server may record searches.** Bichon emits a search event with the search text and user name; depending on its edition and settings, the server may keep or forward it. MailBurrow itself keeps no search history.
- MailBurrow is tested with **Bichon 2.4.2 Community**. If another version returns something the app doesn't recognize, it says so instead of guessing.

## Step 3: Give the server an HTTPS address

Mail-Archiver and Open Archiver both serve plain HTTP. On TrueNAS, Mail-Archiver's default web port is `30315`; for Open Archiver or Bichon, use that server's configured web port. Put one of the following HTTPS front doors in front of each server that needs one.

### Option A: Tailscale Serve (recommended)

Tailscale Serve gives your server an address like `https://truenas.your-tailnet.ts.net` with a certificate phones trust, reachable only from devices signed in to your Tailscale network.

1. In the [Tailscale admin console](https://login.tailscale.com/admin/dns), open **DNS**, make sure **MagicDNS** is on, and under **HTTPS Certificates** select **Enable HTTPS**.
2. On the server, point Serve at Mail-Archiver's port:

   ```sh
   tailscale serve --bg 30315
   ```

   Replace `30315` with your port if it differs. The output shows your HTTPS address. `--bg` keeps it running in the background.
3. Check it: `tailscale serve status` should show `https://<machine>.<tailnet>.ts.net` forwarding to your port.

**Two servers on one machine:** each needs its own HTTPS port. Keep the first on the default port, and give the second one another port, such as `8443`:

```sh
tailscale serve --bg --https=8443 <second-server-port>
```

Its address then ends in `:8443`, for example `https://truenas.your-tailnet.ts.net:8443`. Enter it in the app with the port.

**On TrueNAS** with the Tailscale community app:

- Follow [Tailscale's TrueNAS guide](https://tailscale.com/kb/1483/truenas) to install the app with an auth key. Then edit the app: **untick Userspace** and **tick Host Network**, so Tailscale can reach the Mail Archiver app's port on the host.
- The app's form doesn't include a Serve setting, so run the `tailscale serve --bg 30315` command in a **shell inside the Tailscale app**, opened from the app's details on the **Apps** page. After the next restart, run `tailscale serve status` again to check the setting was kept.

The first connection can take a few seconds while Tailscale issues the certificate.

### Option B: Your own domain with a reverse proxy

If you already run a reverse proxy such as Caddy, Nginx Proxy Manager or Traefik with Let's Encrypt certificates, add a host like `mail.example.com` that forwards to Mail-Archiver's port. Some things to watch:

- A publicly trusted certificate, such as Let's Encrypt, works as it is. For a private certificate authority or a self-signed certificate, see [Your own certificate](#your-own-certificate) (0.6.0 and later).
- **No redirects.** MailBurrow doesn't follow redirects, so its key is never sent anywhere unexpected. Use the final address, and don't put a login page or single sign-on in front of `/api/`.
- If Mail-Archiver lives under a path such as `https://example.com/mail`, enter that full address in the app; the path is kept.
- If the address is reachable from the internet, your archive's web interface is too. Consider keeping it private, for example with Tailscale or a VPN, and keep Mail-Archiver updated.

### Addresses that won't work

| Address | Why |
| --- | --- |
| `http://truenas:30315` or `http://100.x.y.z:30315` | Plain HTTP. The app only connects over HTTPS. |
| `https://192.168.1.10` with a self-signed certificate | The phone doesn't trust it. From version 0.6.0, add [your own certificate](#your-own-certificate) to the archive; the certificate must also list that IP address. |
| An address that redirects to another one | The app doesn't follow redirects. Use the final address. |

## Step 4: Connect the app

1. Install [Android 0.6.0 (build 33)](https://github.com/Kuncarlos91/MailBurrow/releases/tag/v0.6.0) on a 64-bit ARM phone, comparing the APK's SHA-256 with the release notes. iPhone and iPad users [build from source](../README.md#building-from-source).
2. If you use Tailscale, install the **Tailscale** app on your phone and sign in to the same Tailscale network. Turn it on.
3. With a publicly trusted certificate, an optional browser check should show your server's sign-in page without a certificate warning. Trusting your own certificate in MailBurrow does not change the browser's trust; use the app's [certificate flow](#your-own-certificate) for that archive.
4. Open MailBurrow and choose the server type: **Mail-Archiver**, **Open Archiver** or **Bichon**. The app never guesses it.
5. Enter:
   - **HTTPS server address:** for example `truenas.your-tailnet.ts.net`, with `:8443` or another port if you used one. `https://` is added if you leave it out. Don't add `/api`.
   - **API key** (Mail-Archiver, Open Archiver) or **Access token** (Bichon): the key or token from step 2.
6. If you use your own CA or a self-signed server certificate, follow [Your own certificate](#your-own-certificate) before connecting. Otherwise tap **Connect to archive**.

If the key can see more than one mail account or source, switch between them from the account row or in Settings. **Disconnect and forget connection** in Settings forgets the open archive's saved connection and any imported certificate on this phone. It doesn't revoke the key on the server or remove attachments you've saved.

Folder responses are limited to 2,000 folders and nesting depth 32 (root depth zero). Excessive or malformed lists are refused; the app keeps mail browsing separate and offers folder Retry. Use your archive website if its folder structure exceeds these limits.

## Several archives

From 0.5.0, the archive and account rows are the same on Mail, Search and Settings, and tapping an archive in **Settings → Archives** opens it. In 0.4.0, open the archive-name picker from Mail or Search; Settings has an older account card.

MailBurrow can keep up to 20 archives, for example a Mail-Archiver and an Open Archiver server, and switch between them without entering keys again.

- **Add one:** tap the archive name above the account on the Mail, Search or Settings tab, then **Add archive**. Choose its type, then enter its address and key.
- **Switch:** tap the archive name and pick another, or tap it in **Settings → Archives**. The previous archive's mail is cleared before the new one loads, and each archive remembers the account or source you last used in it. If one can't be reached, the app says which, and offers **Retry saved connection** and your other archives. **Cancel** stops waiting before secure saving begins; it is disabled during the save commit and once the archive is open.
- **Manage:** **Settings → Archives** lists your archives with the current one selected; tap another to switch to it, or use its menu to rename it, change its address and key (or token), or forget it on this device. Changing an address or key always asks for the key again; the saved key is never sent to a new address. To use another server type, add it as a new archive.

Only one archive is open at a time. There's no combined inbox or search across archives.

## App lock

Available in 0.6.0 and later. Off until you turn it on.

- **Turn it on:** **Settings → App lock**. Your phone asks for your fingerprint, face or screen-lock PIN, pattern or password once; the lock is saved only after that succeeds. The phone must have a screen lock.
- **Lock after leaving:** choose **Immediately**, **After 1 minute** (the default) or **After 5 minutes**. MailBurrow always asks again after it is fully closed and reopened.
- **While locked,** the app shows only a lock screen. Android 13 and later hide its preview in recent apps; older Android uses a best-effort cover. iOS source uses a privacy cover, with device coverage listed in [platform status](testing/status.md). Screenshots are still allowed.
- **Turn it off or change the timing:** use the same settings; each change asks you to unlock first.

App lock only controls opening the app on your phone. It doesn't encrypt anything, protect files you've saved, or stop someone who knows your device's screen lock. If you forget your device's screen lock, MailBurrow can't bypass it; reset it through your phone's own recovery, and remember your mail stays on your server.

If authentication finishes while the app is away, return within a few seconds (as with the PIN/pattern screen or Face ID); otherwise tap **Unlock** again. If an attachment finishes downloading while the reader is covered, unlock and save it again.

## Your own certificate

From version 0.6.0, an archive can trust your own certificate authority (CA), such as step-ca, OPNsense or TrueNAS, or a self-signed server certificate. Tailscale Serve or a publicly trusted certificate is still the easiest path and needs nothing here.

**Which file to choose:** your CA's **root certificate**, as a `.pem`, `.crt` or `.cer` file (PEM or DER), at most 64 KiB (65,536 bytes). For a self-signed server, choose the server's own certificate file. MailBurrow refuses:
- a server certificate issued by your CA, because those renew often (daily with step-ca);
- files containing a private key, bundles with several certificates, `.p12` files;
- certificates signed with SHA-1 or MD5, or with RSA keys under 2048 bits;
- expired certificates or ones whose validity period hasn't started;
- critical name constraints, certificate policies, policy constraints, inhibit-any-policy or extended key usage that the app cannot safely enforce for imported trust. Don't remove security rules to make a certificate import.

**Where to find it:**
- **step-ca:** `step ca root root_ca.crt` from a computer set up for your CA. On the CA host itself, the file is `certs/root_ca.crt` in the folder shown by `step path`.
- **OPNsense:** **System › Trust › Authorities**, then the download button on your CA's row, choosing the certificate (not the key).
- **TrueNAS:** versions with built-in CA management (for example 25.04) have **Credentials › Certificates › Certificate Authorities** and a CA download icon. If your version only manages imported certificates, obtain the root from the CA administrator instead. Export the CA certificate, never its private key or a server certificate issued by that CA.

See the upstream [step-ca root command](https://github.com/smallstep/docs/blob/main/step-cli/reference/ca/root/README.mdx), [OPNsense certificate guide](https://github.com/opnsense/docs/blob/master/source/manual/certificates.rst), and [TrueNAS 25.04 CA screen](https://github.com/truenas/documentation/blob/25.04/content/SCALEUIReference/Credentials/Certificates/CAScreensSCALE.md). Menu availability varies by version.

Copy the file to your phone, for example to Files or Downloads.

**To add it:**
1. In setup, enter the server type, address and API key or access token. Then tap **Use your own certificate** under **Advanced**, or tap that button after **Connect** says the certificate couldn't be verified.
2. Choose the file.
3. Check the name, dates and **SHA-256 fingerprint**. Compare the fingerprint with the one shown by your server, never by the connection itself; for step-ca, `step certificate fingerprint root_ca.crt`. Some tools print it in lowercase or without colons; the characters must match, case and colons aside.
4. Tap **Trust and connect**. For a short-lived self-signed server certificate, review the expiry warning and tap **Trust this one** instead; the other certificate checks still apply.

**What it changes:**
- The certificate is trusted for **that archive only**, in addition to the public authorities. It doesn't change your phone's settings or other archives, even on the same server.
- The server's certificate must still be valid and match the address you entered.
- The imported CA certificate becomes a **trust anchor**, whether it is a root or an intermediate CA. Its **own** path-length limit (how many other CAs it may authorize) may not be applied: Android doesn't apply it, while Apple's checks on iPhone and iPad are expected to. Limits on intermediate certificates **below** that anchor are enforced on both. On Android, importing an intermediate makes its own limit ineffective too; importing the root keeps that intermediate's limit in the chain. Caddy's and step-ca's default intermediates carry their own limit. The confirmation screen explains this before you trust a CA.
- A new key for the same address keeps it; a changed address or server type doesn't.

**Later:** use **Settings → Archives → ⋮ → Certificate** to see it, replace it or remove it.
- A warning appears there 30 days before it expires. At expiry, active requests stop and the archive won't connect until you replace it.
- If you replace your CA, import the new root.
- If MailBurrow suddenly can't verify the server and you changed nothing, don't import anything new. Check the server first.

**Limits:**
- Revocation isn't checked. If your CA's key is exposed, remove the certificate and replace the archive's API key or token on your server.
- MailBurrow checks the file you import for weak algorithms, not the certificates your CA issues later.
- Once an archive has its own certificate, older versions (0.5.0 and earlier) can't read **any** saved archive and offer to remove them all. Don't install an older version.

## If something goes wrong

| Message in the app | Likely cause | What to do |
| --- | --- | --- |
| Enter a valid HTTPS server address… | The address has `http://`, a username and password, a query or a fragment | Enter just the host name, or `https://` plus host name and optional path |
| Unable to connect. Check your HTTPS address and private network. | Tailscale is off on the phone, the address is wrong, or Serve or the proxy isn't running | Turn on Tailscale, open the address in the phone's browser, check `tailscale serve status` |
| MailBurrow couldn't verify the server's certificate and stopped. (0.5.0 and earlier: The server certificate could not be verified.) | Your own CA or a self-signed certificate, a certificate that doesn't match the address, an expired certificate, or a wrong date on the phone | Check the phone's date. Use Tailscale Serve or a Let's Encrypt certificate, or (0.6.0 and later) [your own certificate](#your-own-certificate) |
| This archive's own certificate can't be used… | Its saved certificate record is missing, damaged or from a newer version | **Settings → Archives → ⋮ → Certificate**: replace or remove it, or forget the archive and add it again |
| Your API key was not accepted. | Key mistyped, expired or revoked, or its user is inactive | Create a new key and enter it again; for a saved archive, use **Enter a new key** |
| Your access token was not accepted. (Bichon) | Token mistyped, expired or deleted, or its user can no longer sign in | Create a new token for the phone's read-only user; for a saved archive, use **Enter a new access token** |
| This source keeps full original messages… | The Open Archiver source has Preserve Original File turned on | Read it on Open Archiver's website; MailBurrow doesn't open those messages |
| Archive API or message unavailable. | Mail-Archiver's API isn't enabled or it's older than 2607.3, the wrong server type is chosen, the address points at the wrong service, or the message is outside the key's accounts or sources | Check the server type, `Api__Enabled=true` and the version, then the address |
| Too many requests. Wait and retry. | More than the rate limit (120 a minute by default for Mail-Archiver, about 100 for Open Archiver) | Wait a minute |
| The server took too long to respond. | Slow connection or busy server | Retry; check the server is running |
| The server returned an unexpected response… | The address points at a different service, the wrong server type is chosen, or the server runs a version MailBurrow doesn't support | Check the server type and address, then the server's version against this guide |

More detail is in [troubleshooting](troubleshooting/README.md). When asking for help, never include your API key, server address or messages.

## Privacy and security in short

- Treat the API key as read access to its user's archived mail. Use a regular user, not an administrator, with only the accounts or sources you need. For Open Archiver, use the read-only role from Open Archiver step 1.
- Your server keeps its own access logs. Open Archiver records searches (including the query) and message opens in its audit log. MailBurrow has no analytics or crash reporting. See the [privacy notice](../PRIVACY.md).
- MailBurrow downloads an attachment only when you choose to, and saves it where you pick.
- Turn on [app lock](#app-lock) if others use your phone.
- Report security problems privately, as described in [SECURITY.md](../SECURITY.md).
