# Client files on the MacBook

Every night the MacBook pulls a fresh copy of every client's file from the
portal into `~/MT Legal Clients/`, one folder per client:

```
MT Legal Clients/
  README.txt                      when it was exported; anything left out
  Jane Doe (jdoe)/
    Documents/
      Intake/  Generated Documents/  Motions/  Litigation Drafts/
      Court Orders/  Scheduling Orders/  Warrants & Discovery/  Research/
      Signed Documents/  Filing Packages/  Drafts/  Other/
    Notes.md                      summary, notes, every time-entry note
    Time and billing.csv          date, hours, category, note, billable, review status
    Messages.txt                  the portal message thread
    Case info.txt                 case type, charges, court, case no., court settings,
                                  case dates, engagement letter, matters
```

**The portal is the original.** The Mac folder is a read-only copy and is
replaced in full at each run: anything saved into it by hand is lost, and a
client removed from the portal disappears from it at the next run. Make
changes in the portal. If a run fails, the previous copy stays as it was.

## How it stays private

- The Mac holds its own key (`~/Library/Application Support/MT Legal Export/key.json`).
  It signs each request with it, and the server sends the export encrypted so
  that only this key can open it. (P-384 keys; AES-256-GCM.)
- Render holds only the public half (`CLIENT_EXPORT_PUBLIC_KEY`). A copy of
  Render's settings can't request or read an export.
- Requests older than 5 minutes or replayed are refused; one export per 10
  minutes. Every export and refused attempt is in the audit log
  (`client_export`, `client_export_refused`).
- Your attorney login (password, authenticator, trusted device) is unchanged:
  the key can only pull exports.
- On the Mac, the files are decrypted, so the Mac's own disk encryption is
  what protects them. **Turn on FileVault first** (below).

## Setup (once, on the MacBook)

Run these in Terminal from the project folder (where you run `scripts/sync_site.sh`).

1. **Confirm FileVault is on.** System Settings → Privacy & Security →
   FileVault should say it is turned on. Or in Terminal:

   ```bash
   fdesetup status
   ```

   It must print `FileVault is On.` Don't go further until it does.

2. **Make sure Python has the two packages it needs** (skip if the project's
   `.venv` is set up; then use `.venv/bin/python` instead of `python3` below):

   ```bash
   python3 -m pip install --user cryptography requests
   ```

3. **Make this Mac's key:**

   ```bash
   python3 scripts/client_export_mac.py init
   ```

   It prints one line starting `CLIENT_EXPORT_PUBLIC_KEY=`.

4. **Give Render the public key.** Render dashboard → the web service →
   Environment → add `CLIENT_EXPORT_PUBLIC_KEY` with the value after the `=`.
   Save; Render redeploys. (The value is public-key material, not a secret,
   but there's no reason to post it anywhere.)

5. **First run, by hand:**

   ```bash
   python3 scripts/client_export_mac.py run
   ```

   Then open `~/MT Legal Clients` in Finder and check a client or two.

6. **Install the nightly job** (runs at 2:15 a.m.; if the Mac was asleep, it
   runs when it wakes; you need to be logged in):

   ```bash
   bash scripts/mac/install_client_export.sh
   ```

## Day to day

- Refresh now: `launchctl kickstart gui/$(id -u)/com.mtlegal.client-export`,
  or run step 5 again.
- Log: `~/Library/Logs/mt-legal-export.log`.
- A 404 from the portal means the key on Render doesn't match this Mac's key
  (run `init` again to print it) or the Mac's clock is off.

## Revoke or move to another Mac

- **Stop all exports at once:** delete `CLIENT_EXPORT_PUBLIC_KEY` on Render.
  The route then answers 404 to everyone.
- **Lost or replaced Mac:** delete the setting on Render first. On the new Mac,
  do the setup again; `init` makes a new key.
- **Remove the nightly job:** `bash scripts/mac/install_client_export.sh --remove`.
  The folder stays; delete it yourself if you want it gone.

## For developers

Server: `blueprints/client_export.py` (route), `services/client_export.py`
(request checks, the per-client files, the zip). Shared format:
`services/export_crypto.py` (imports only `cryptography`, so the Mac script
needs nothing else from the app). Mac: `scripts/client_export_mac.py`,
`scripts/mac/`. Tests: `tests/test_client_export.py`. Design:
`docs/superpowers/specs/2026-12-16-client-export-mac-design.md`.

The nonce memory and the 10-minute limit live in process memory, which suits
the single gunicorn worker on Render. The zip is encrypted as it is written,
so the server's temporary file only ever holds ciphertext.
