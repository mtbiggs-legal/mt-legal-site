# Client documents in Google Drive, and one full-service assistant

Decided with Madison on 2026-12-20, after reviewing Codex's "Alley" sandbox
(branch `staging/alley-fictional`, a zip of ~14k lines).

## Decisions (Madison's)

- Client documents live in a Workspace **Shared Drive** ("MT Legal Clients"),
  synced to the Mac by Google Drive for Desktop. No hand-built Mac sync.
- **All existing portal documents move** into Drive (one-time, dry run first;
  the encrypted copies stay as a backup until deleted).
- Files in Drive are **readable** (Google's encryption and the Workspace
  account protect them), so they open directly from Finder.
- **Drive first**, then the assistant work, so the assistant is built on the
  final storage.

## Phase 1: Drive as the master copy of every document

The portal keeps its existing encrypted document folders as a **local cache**,
so the ~20 modules that read and write documents keep working unchanged. Drive
is the single master:

- **Portal to Drive (write-through).** `client_files.write/write_path/delete`
  queue the change; a background worker uploads it (or moves it to Drive's
  trash). A Google outage delays uploads, never a portal request. Queued work
  survives restarts.
- **Drive to portal (change feed).** Every ~60 s the worker reads Drive's
  change list for the Shared Drive and applies new, edited, renamed, moved and
  trashed files to the cache. Google Docs/Sheets made in Drive are exported as
  Word/Excel copies for the portal and the assistant.
- **No loops, no silent overwrites.** An index (`firm-settings/drive-index.json`)
  records each file's Drive id and checksum. Unchanged content is never sent
  back. If a file was edited in Drive since the portal last saw it, the portal's
  version is uploaded beside it as "name (portal copy)" rather than replacing
  it: the one case where a copy appears, and only on a true same-minute clash.
- **Layout.** `MT Legal Clients / <Client Name> (<username>) / <Category> / files`.
  Folder ids are stored, so renaming a client folder on the Mac is fine.
  Unknown subfolders are reported, not imported.
- **Visibility is unchanged:** the folder decides. A file put into a
  client-visible folder on the Mac (e.g. "Other") becomes visible to that client,
  exactly like uploading it there in the portal. Drafts stays attorney-only.
  *(My call; each file arriving from Drive is logged on the client's activity.)*
- **Settings:** `DRIVE_STORAGE=1`, `DRIVE_SHARED_DRIVE_ID`,
  `DRIVE_SERVICE_ACCOUNT_JSON`. Drive access is a service account that is a
  member of only the client Shared Drive (least privilege; a security review
  flagged giving the attorney's own sign-in full Drive access). The attorney's
  sign-in keeps `drive.file`. Off by default; tests use a fake Drive.
- **Migration:** `scripts/drive_migrate.py` (dry run, then `--apply`) uploads
  every cached document and records the index.
- **Status:** Insights shows connected / last sync / queued uploads / problems.

## Later phases (the review's recommendations)

2. **One assistant.** Fold the desk's abilities into the existing Claude
   tool-use assistant as tools (read a document by page with OCR, search case
   files, compare, build a packet, save a draft, add a task, draft an email,
   start an assignment). Keep approve-before-change, stale checks and receipts
   from Codex; drop the keyword router. Bring code over as reviewed commits,
   not the zip.
3. **Documents processed at upload** (text, OCR, search index) so answers can
   draw on whole files with page citations.
4. **Persistent memory:** saved conversations, per-matter facts (people, dates,
   positions), firm preferences.
5. **Background jobs that survive restarts:** overnight discovery review,
   morning briefing by email.
6. **Actions after approval:** send email, message the client, calendar entries.
7. **Tennessee deadline engine:** response periods and the weekend/holiday
   rule, proposing calendar entries to confirm.
8. **Quality test set:** 30–50 realistic fictional matters with expected
   answers, re-run on every change.
