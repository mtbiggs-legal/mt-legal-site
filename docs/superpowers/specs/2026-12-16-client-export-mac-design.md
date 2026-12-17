# Client files on the MacBook: nightly one-way export

Approved by Madison 2026-12-16.

## Why

Madison wants every client's file (documents, drafts, notes, time, messages,
case details) on the firm MacBook, one folder per client, so he can work from
Finder and still have the file if the portal is unreachable. The hosted portal
stays the source of truth; the Mac copy is read-only and refreshed nightly or
on demand. No two-way sync.

## Goals / non-goals

- Goal: `~/MT Legal Clients/<Client name> (<username>)/` with `Documents/<category>/`
  (all of `DOCS_CATEGORIES`, Drafts included), `Notes.md`, `Time and billing.csv`,
  `Messages.txt`, `Case info.txt`.
- Goal: unattended nightly run plus "run now", without weakening the attorney
  login (password + authenticator + trusted device).
- Non-goal: edits on the Mac flowing back; incremental sync; Windows support.
- Anti-goal: anything that leaves a readable export on the server or lets a
  copy of the server's settings pull client files.

## Approaches considered

1. **Signed pull with a Mac-held key pair (chosen).** The Mac signs a request
   (ECDSA P-384); the server keeps only public keys; the response is encrypted
   to the Mac's P-384 ECDH key. Unattended, revocable by clearing one setting.
2. Portal button only (download an encrypted file while signed in). Strongest,
   but no nightly refresh. Rejected by Madison.
3. Shared secret token. Simple, but the secret sits on the server in usable form.

## Design

**Keys.** `python scripts/client_export_mac.py init` makes one key file on the
Mac (`~/Library/Application Support/MT Legal Export/key.json`, mode 600) with a
P-384 signing key and a separate P-384 agreement key, and prints one line for
Render: `CLIENT_EXPORT_PUBLIC_KEY=<signing-pub-b64>.<agreement-pub-b64>`.
(Started as Ed25519/X25519; switched to P-384 per the Dec 2026 CNSA guidance,
since the installed `cryptography` has no ML-KEM/ML-DSA yet.) Empty setting: the
route answers 404.

**Request.** `POST /export/client-files` (portal blueprint, `portal_public`,
CSRF-exempt, no session). Headers `X-Export-Timestamp` (unix seconds) and
`X-Export-Nonce` (random), `X-Export-Signature` = ECDSA-SHA384 over
`"mtl-export-v2\n{ts}\n{nonce}"`. Rejected (404, no detail) when: setting empty,
bad signature, clock skew over 5 minutes, nonce seen in the last 10 minutes,
or another export ran in the last 10 minutes (429). Every accepted and rejected
attempt goes in the audit log (`client_export`, `client_export_refused`).

**Payload.** The server writes a zip, encrypted as it is written (so the temp
file only ever holds ciphertext): for each client,
`<Folder name>/Documents/<category>/<file>` (decrypted via `client_files`),
the four text files, and a top-level `README.txt` (when, how many clients).
Folder names come from `client_name` with characters unsafe on macOS removed,
plus `(<username>)`. Failed clients are listed in `README.txt` and skipped.

**Encryption in transit (on top of TLS).** Ephemeral P-384 ECDH with the Mac's
public key → HKDF-SHA384 → AES-256-GCM key. The stream is a header
(`MTLEXP2` + ephemeral public key + nonce prefix) then chunks of up to 1 MiB, each
`len(4 bytes) + AES-GCM(nonce = 8-byte prefix ‖ 4-byte counter, last-chunk flag in AAD)`.
The Mac refuses a stream without a final chunk (truncation). Streamed, so
memory stays flat; the temp file is deleted after the response.

**Mac side.** `scripts/client_export_mac.py run` fetches, decrypts to a temp
file, unzips into `~/MT Legal Clients.incoming` (refusing unsafe paths), marks
files read-only, then swaps it in (old copy moved aside and deleted only after
the swap). On any failure the previous copy stays. Log at
`~/Library/Logs/mt-legal-export.log`. `scripts/mac/com.mtlegal.client-export.plist`
runs it daily at 2:15, installed by `scripts/mac/install_client_export.sh`. Dependencies: Python 3 + `cryptography` + `requests`
(already in the project's requirements).

**Docs.** `docs/CLIENT_EXPORT_MAC.md`: confirm FileVault, init, Render setting,
first run, install launchd job, revoke.

## Calls made by the builder

- Notes.md gathers `legal_issue_summary`, `legal_issue`, any `notes` /
  `time_logs` entries, and every billing-log note in date order (the portal's
  notes live mainly in time entries today).
- CSV columns: date, hours, category, note, billable (yes/no), status
  (pending review / approved / rejected / ""), auto (yes/no).
- Full replace each run rather than incremental: simplest and removes clients
  deleted from the portal.
