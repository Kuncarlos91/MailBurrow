# Feasibility transfer certificate

[Main index](../../README.md) · [CI guide](../../docs/development/setup-and-ci.md)

This draft is disabled with `PENDING_OWNER_CERTIFICATE` until a reviewed fictional public certificate is committed as `dummy-recipient.pem` and its DER SHA-256 fingerprint is pinned in the workflow. Git permits only that exact public PEM path; other PEM files remain ignored. Tests reject an active pin whose certificate is missing, untracked, invalidly formatted or mismatched.

Generate a fresh dummy RSA pair outside the repository, for example in Git Bash:

```bash
umask 077
transfer_dir="$(mktemp -d)"
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 30 \
  -keyout "$transfer_dir/private-key.pem" \
  -out "$transfer_dir/dummy-recipient.pem" \
  -subj '/CN=MailBurrow Dummy Transfer'
cp "$transfer_dir/dummy-recipient.pem" tools/ios_transfer/dummy-recipient.pem
openssl x509 -in tools/ios_transfer/dummy-recipient.pem -noout -fingerprint -sha256
```

The file labeled `BEGIN CERTIFICATE` is public. Commit that file after review and pin its fingerprint as lower-case hex without colons. The file labeled `BEGIN PRIVATE KEY` belongs only in the protected `ios-transfer-dummy` environment's `DUMMY_TRANSFER_KEY`, entered through the GitHub interface. Keep it out of source, PRs and chat. Delete temporary private-key copies after saving the environment secret. Replace a dummy pair if its key is disclosed.

This pair only decrypts fictional test bundles and signs nothing. Real signing or production transfer requires separately reviewed material. The example certificate expires after 30 days. A fresh owner-started run must still prove environment approval and the encrypted round trip after configuration and merge.
