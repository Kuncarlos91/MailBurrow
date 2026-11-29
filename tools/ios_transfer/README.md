# Feasibility transfer certificate

[Main index](../../README.md) · [CI guide](../../docs/development/setup-and-ci.md)

The workflow pins the current dummy public certificate. The maintainer chose to keep this dummy pair for the transfer test, knowing a copy of its private key passed outside GitHub. It decrypts only fictional test bundles and signs nothing, so it must never be reused for real signing or production transfer. To rotate it, generate a fresh pair as below, replace the certificate and the environment secret, and update the pin; set the pin to `PENDING_OWNER_CERTIFICATE` to disable the transfer. The `.crt` file contains a public PEM-encoded X.509 certificate and is tracked normally; every `.pem` file remains ignored. Tests require any present recipient to be tracked and correctly formatted, and an active pin must match its DER SHA-256 fingerprint.

Generate a fresh dummy RSA pair outside the repository, for example in Git Bash:

```bash
umask 077
transfer_dir="$(mktemp -d)"
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 30 \
  -keyout "$transfer_dir/private-key.pem" \
  -out "$transfer_dir/dummy-recipient.crt" \
  -subj '/CN=MailBurrow Dummy Transfer'
cp "$transfer_dir/dummy-recipient.crt" tools/ios_transfer/dummy-recipient.crt
openssl x509 -in tools/ios_transfer/dummy-recipient.crt -noout -fingerprint -sha256
```

The file labeled `BEGIN CERTIFICATE` is public. Commit that file after review and pin its fingerprint as lower-case hex without colons. The file labeled `BEGIN PRIVATE KEY` belongs only in the protected `ios-transfer-dummy` environment's `DUMMY_TRANSFER_KEY`, entered through the GitHub interface. Keep it out of source, PRs and chat. Delete temporary private-key copies after saving the environment secret. Replace a dummy pair if its key is disclosed.

This pair only decrypts fictional test bundles and signs nothing. Real signing or production transfer requires separately reviewed material. The example certificate expires after 30 days. A fresh owner-started run must still prove environment approval and the encrypted round trip after configuration and merge.
