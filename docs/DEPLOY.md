# Publishing the MT Legal website (Render)

Launch mode is **public site + intake only**: the marketing pages, case search,
intake form, and chat assistant are live; client and attorney portals, logins,
billing, and the attorney research/drafting tools return 404 until
`PUBLIC_SITE_ONLY` is removed. Cost is about $7/month for the web service plus
about $0.25/month for a 1 GB disk.

## 0. Before anything goes to GitHub

Old commits in this repository contain `.env` with real secrets. Do one of these
before pushing:

- **Fresh history (simplest):** push a single clean snapshot of the current code
  to a new repository, leaving the old history local only.
- **Purge history:** rewrite history with `git filter-repo --path .env --invert-paths`
  (back up `.env` and the repo first).

Either way, **rotate the Anthropic API key and SECRET_KEY**, since the old values
are in local history. Production uses its own generated SECRET_KEY.

## 1. Fill in real firm details

These go into Render's environment settings (step 4), not into code:

| Variable | What to enter |
|---|---|
| `FIRM_PHONE` | Firm phone number |
| `FIRM_EMAIL` | Inbox that receives intake and lead alerts |
| `ATTORNEY_EMAIL` | Email printed in legal documents (defaults to `Mtbiggs@midtennlegal.com`) |
| `FROM_EMAIL` | Address emails are sent from (verify it in SendGrid) |
| `FIRM_WEBSITE` | `https://yourdomain.com` |
| `CAL_BOOKING_URL` | Your real booking link (Calendly, Cal.com, etc.) |

## 2. Create a private GitHub repository

Create a **private** repository (for example `mt-legal-site`) and push the code
to it.

### Updating it later

The deploy repo is checked out at `mt-legal-site/` inside this folder. To bring
it up to date with `master`, preview the changes, then apply them:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\sync_site.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\sync_site.ps1 -Apply
```

The script copies only committed files, so `.env`, credentials and client data
never reach the deploy repo. It doesn't commit or push: review with
`git status` in `mt-legal-site`, then commit and push there. `-Ref <branch>`
syncs a different branch.

## 3. Create the Render service

1. Sign up at render.com and connect your GitHub account.
2. Choose **New > Blueprint**, select the repository. Render reads `render.yaml`
   and creates the web service with its disk at `/var/data`.

## 4. Enter the secrets in Render

In the service's **Environment** tab, fill in each variable marked "sync: false"
in `render.yaml`:

- `DATA_ENCRYPTION_KEY`: generate a **new** key with
  `python scripts/generate_data_key.py`. Store it in your password manager
  and an offline backup. If it is lost, encrypted client records on the server
  cannot be recovered.
- `ANTHROPIC_API_KEY`: a new key (see step 0).
- `SENDGRID_API_KEY`: for intake confirmation emails.
- The firm details from step 1.

The app refuses to start in production if `SECRET_KEY` or
`DATA_ENCRYPTION_KEY` is missing, so a failed deploy usually means a missing
variable.

## 5. Connect the domain (Squarespace Domains)

1. In Render: service **Settings > Custom Domains**, add `yourdomain.com` and
   `www.yourdomain.com`. Render shows the exact DNS values to use.
2. In Squarespace: **Domains > your domain > DNS > Custom records**, add:
   - `CNAME` record, host `www`, pointing to `mt-legal.onrender.com`
     (use the hostname Render shows).
   - `A` record, host `@`, pointing to the IP address Render shows for root
     domains.
   Remove any conflicting default Squarespace records for `@` and `www`.
3. Wait for DNS to propagate (minutes to a few hours). Render issues the HTTPS
   certificate automatically once DNS resolves.

## 6. Check the live site

- `https://yourdomain.com/healthz` returns `{"ok": true}`.
- Pages load over HTTPS; `/client-login` returns 404 (portals off).
- Submit a test intake and confirm the emails arrive without portal logins.

## Blog (weekly AI-drafted posts)

The site drafts one blog post a week, emails it to you for review, and
publishes it on its own unless you pull it. It runs inside the web process, so
Render must stay at one worker (see the comment in `render.yaml`).

Settings, all in the Render **Environment** tab:

- `BLOG_AUTOGEN`: `render.yaml` sets it to `1`. Without it nothing is drafted
  (the default is off). Setting it to `0` stops new drafts only. A draft already
  emailed still publishes when its 48 hours are up, so pull any pending draft
  from its review email.
- `TZ`: `render.yaml` sets it to `America/Chicago`, so the week and the post
  dates follow Nashville time.
- `BLOG_MODEL`: optional. Defaults to `claude-sonnet-5-5`. To change it,
  uncomment the line in `render.yaml` or add the variable in the dashboard.
- `FIRM_WEBSITE`: must be the live `https://` address. The Publish, Pull and
  Edit links in the review email are built from it. If it is not set, no review
  email goes out, and an ERROR is logged.
- `FIRM_EMAIL`: where the review email goes. If it is not set, no review email
  goes out, and an ERROR is logged. There is no fallback to `FROM_EMAIL` here.
- `ANTHROPIC_API_KEY`, `SENDGRID_API_KEY` and `FROM_EMAIL` must also be set: the
  first writes the draft and the others send it to you.

Check before relying on it:

- `FIRM_WEBSITE` and `FIRM_EMAIL` are both set in the Render **Environment** tab,
  and `FIRM_WEBSITE` opens the live site.
- SendGrid click tracking is off (SendGrid: **Settings > Tracking**). With it on,
  SendGrid rewrites the review links to pass through its own servers.

Weekly rhythm:

- The site checks hourly. On the first check of a new ISO week (usually Monday)
  it writes the week's draft and emails you a review message. The first
  automatic draft arrives the week after launch.
  Areas rotate criminal defense, crypto (stablecoins, then tokenization), civil
  rights, estate planning; formats rotate article, Q&A, tips.
- The post goes live 48 hours after the email is sent. Until then you can open
  the links in the email to publish it now, pull it, or edit it.
- If no email goes out, nothing is published; the site retries the email each
  check. Until it goes out, no new draft is written and an ERROR is logged each
  new week.
- A pulled post is not replaced that week. Its topic goes back in the queue.
- Review links expire after 7 days.

Taking down a published post:

- Within 7 days of the review email, open the Review or edit link and use **Take
  down this post**. It leaves the blog, the feed and the sitemap. Its topic stays
  used.
- With no working link (a launch post, or after 7 days), set the status on the
  Render disk. Open the service's **Shell** tab in Render and run this, with the
  post's slug (the last part of its address) in place of `your-post-slug`. This
  is the Render shell, which is Linux, not PowerShell:

  ```bash
  python -c "import json,pathlib; p=pathlib.Path('/var/data/blog/posts/your-post-slug.json'); d=json.loads(p.read_text(encoding='utf-8')); d['status']='pulled'; p.write_text(json.dumps(d,indent=2,ensure_ascii=False),encoding='utf-8'); print(d['slug'],d['status'])"
  ```

  It should print the slug and `pulled`, and the post's address then returns 404.
  Do not delete the file instead: on the next restart, seeding restores a launch
  post whose file is gone.

Topic ideas:

- Add them on the review page opened from a current review email. The link
  works for 7 days and not for a pulled post. Pick the area and type the title;
  the next draft for that area uses the oldest unused topic.
- Or add entries to `blog_seed/topics.json` (`"id"`, `"area"`, `"title"`,
  `"used": false`) and deploy. New ids are merged in at startup and existing
  topics are never overwritten. With no unused topic, Claude picks one itself.

Launch posts: before the first weekly draft, write four starter posts and
publish them with the site. Run these from the project folder, with
`ANTHROPIC_API_KEY` in `.env`. The check run makes no API call and writes
nothing:

```powershell
python scripts\generate_launch_posts.py --dry-run
```

Then the real run, which calls Claude four times:

```powershell
python scripts\generate_launch_posts.py
```

It saves four published posts in `blog_seed\posts\` and marks their topics
used in `blog_seed\topics.json`, then prints each file path. Read and edit the
four files, then commit them with `blog_seed\topics.json` and deploy. Server
copies are created only the first time, so later edits to a seed file do not
overwrite the live version. Commit and deploy the four posts and the updated
`blog_seed\topics.json` together on the first deploy: the server only adds topic ids it
does not have yet, so it will not pick up "used" flags changed later. The
script refuses to run if `blog_seed\posts\` already holds post files.

`scripts\sync_site.ps1` (see above) copies the blog files to `mt-legal-site\`
along with everything else tracked in git. `blog_seed\` must make it across: without
it the site has no starter topics or launch posts, and the writer picks its own topics.

## Later: turning on the portals

Render runs `gunicorn wsgi:application` (see `render.yaml`). `wsgi.py` serves the
public site on every host and the portals only on `PORTAL_URL`'s host, as two
separate apps with separate cookies, from this one service and disk.

1. In Render, add the portal domain (for example `portal.midtennlegal.com`) to
   this service and point its DNS there.
2. Set `PORTAL_URL` to that address (with `https://`), and `SITE_URL` to the
   public site's address. Remove `PUBLIC_SITE_ONLY`.
3. The hosted attorney side answers only trusted devices (everyone else gets
   404; the client side is open as usual). Set `ATTORNEY_DEVICE_SETUP_CODE`
   to a long random value (`python -c "import secrets; print(secrets.token_urlsafe(24))"`),
   then open `https://<portal host>/device/enroll/<that value>` on your main
   computer and name it. The setup code adds only that first device; add the
   others from Insights → Trusted Devices → Add a device (a 30-minute,
   single-use link), then delete the setting. If every device is ever
   removed, setting a new setup code is the way back in. Locked out with a
   device still on the list? Set `ATTORNEY_DEVICE_RESET` to any new value:
   the next start removes every trusted device (once per value), and the
   setup code works again.
   Set `ATTORNEY_ENDOCIDE_HASH`. At the first attorney sign-in the portal asks
   you to set up an authenticator app; do that straight away and store the
   recovery codes. A lost phone is reset with `scripts\reset_attorney_2fa.py`.
4. Point the Stripe, Coinbase and Dropbox Sign webhooks at the portal host
   (`https://<portal host>/webhooks/...`).
5. Google Calendar and Drive: in Google Cloud Console (APIs & Services →
   Credentials), create an OAuth client of type **Web application** with the
   authorized redirect URI `https://<portal host>/calendar/oauth2callback`
   (add `http://127.0.0.1:5000/calendar/oauth2callback` too to use it
   locally). Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in Render, then
   click **Authorize Google Calendar** on the portal Dashboard and sign in with
   the firm's Google account. The token is stored encrypted on the disk.
   While the OAuth consent screen is in "Testing" Google expires the token
   after 7 days, so publish the app (internal, if it is a Workspace account).
   The Inbox tab's **Connect Gmail** uses the same client and redirect URI;
   Gmail's scope requires the consent screen to be **Internal** (Workspace).
6. With the portal on, the Inbox reviewer and the Firm Admin reminder emails
   run on the server (hourly), not only in the local app.

Clients never register themselves: an intake waits under Incoming Leads until
you approve it, which emails the client a single-use link to set a password.

### Data and backups

Client records live in a SQLite database at `DATA_DIR/db/mt-legal.db`. The
first start after this change moves any old `client-accounts/*.json` files into
it by itself, keeping the originals in `DATA_DIR/migration-backup/`. Locally,
run `python scripts\migrate_to_db.py` instead (dry run first).

**Two layers.** Render snapshots the disk about once a day and keeps each one
at least seven days (service > Disk): use that for "undo yesterday". It lives in
the Render account and can't restore single files, so also keep your own copy.

**Your own copy, weekly.** Insights > **Backups** > Download a backup. The file is
encrypted with `BACKUP_ENCRYPTION_KEY` (a key of its own, set in Render), and
what is inside is still encrypted with `DATA_ENCRYPTION_KEY`. Keep both keys in
your password manager: without both, a backup is unreadable. The daily
summary reminds you after seven days. Locally, use
`python scripts\backup_data.py create --out <folder>`.

**Check one now and then** on the office PC. It asks for both keys, so it also
proves the saved keys are the right ones:
`python scripts\backup_data.py check <file>`

**Restore on Render** (tried on made-up data, not yet on Render itself):

1. If the service is new, create it as above with the **same**
   `DATA_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY` and other settings.
2. Copy the backup file to the server. Render's Shell has Magic Wormhole: run
   `wormhole send <file>` on the PC and `wormhole receive <code>` in the Shell,
   inside `/tmp`.
3. In the Shell, from the project folder:
   `python scripts/backup_data.py restore /tmp/<file> --to /var/data/restored-<date>`
4. Set `DATA_DIR` to `/var/data/restored-<date>` and save; Render restarts on the
   restored copy. The old data stays where it was until you remove it.
5. Sign in, open a client and a document. Changes made after the backup are gone.


## Client documents in Google Drive

Drive is the master copy of every client document; the portal keeps an
encrypted cache and syncs about every minute (services/drive_store.py). Files
appear on the Mac through Google Drive for Desktop.

1. In Google Drive, **Shared drives → New** → `MT Legal Clients`. Open it; the
   ID is the last part of the address (`drive.google.com/drive/folders/<ID>`).
2. Google Cloud Console (project MT Legal Portal), **APIs & Services → Library**:
   enable **Google Drive API**, **IAM API**, **Security Token Service API** and
   **IAM Service Account Credentials API**. Then **IAM & Admin → Service accounts →
   Create**: name `mt-legal-drive`, no roles, no key. Copy its email.
3. In the Shared Drive: **Manage members** → add that email as **Content
   manager**. It is a member of nothing else, so it can reach only this drive
   (the attorney's own Google sign-in never gets full Drive access).
4. Keyless sign-in (https://render.com/docs/oidc; needs a Render Pro workspace).
   Google's default policy blocks downloaded keys, so Render proves who it is:
   1. Google Cloud → **IAM & Admin → Workload Identity Federation → Create pool**
      (`render`). Add an **OpenID Connect** provider: issuer
      `https://oidc.render.com/<workspace ID>` (starts `tea-`), default audience,
      mapping `google.subject` = `assertion.sub`, and the condition
      `assertion.sub.endsWith(":service:<service ID>")` (starts `srv-`), so only
      this one Render service is accepted.
   2. Open the service account → **Principals with access → Grant access**: give
      **Workload Identity User** to
      `principal://iam.googleapis.com/projects/<project number>/locations/global/workloadIdentityPools/render/subject/workspace:<workspace ID>:environment:<environment ID, or default>:service:<service ID>`
   3. Render → Environment: `DRIVE_SHARED_DRIVE_ID=<ID>`,
      `GCP_SERVICE_ACCOUNT_EMAIL=<its email>`, and `GCP_WORKLOAD_IDENTITY_PROVIDER=`
      `projects/<project number>/locations/global/workloadIdentityPools/render/providers/<provider ID>`.
      Leave `DRIVE_STORAGE` unset, and don't set `GOOGLE_APPLICATION_CREDENTIALS`:
      Render does that itself.
5. Upload the existing documents **before** turning Drive on (with it on, the
   portal's own sync could upload the same files twice). Add no documents
   meanwhile. In a new Render Shell:
   `DRIVE_STORAGE=1 python scripts/drive_migrate.py` counts the documents and checks
   the connection; the same with `--apply` uploads them. Then set
   `DRIVE_STORAGE=1` in Render → Environment.
6. On the Mac, install Google Drive for Desktop and sign in; `MT Legal Clients`
   appears under Shared drives in Finder.

Layout: `MT Legal Clients / <Client Name> (<username>) / <Category> / files`.
The folder decides who sees a file, exactly as in the portal: anything put in a
client-visible folder (everything except Drafts) is visible to that client.
Files trashed in Drive leave the portal for the client's **Recently removed**
list (Documents tab), where you can restore them. Status and **Sync now**: Insights → Google Drive Documents.


## Reading every document (scanned pages included)

`services/doc_index.py` reads each client document once, in the background
(about every minute, 15 documents a pass), into an encrypted per-client index
the portal assistant searches and reads. Pages with no text layer (scans,
photos of letters) are transcribed by Claude: only those pages are sent, at
most `DOC_OCR_DAILY_PAGES` a day (default 200; roughly 1-2 cents a page).
Existing documents are worked through over the first passes. Settings:
`DOC_INDEX=0` turns it off, `DOC_OCR=0` stops scanned-page reading only,
`DOC_OCR_MODEL` (default claude-opus-5-5). Usage appears in Insights → token
usage as "Scanned page reading".


## Daily jobs: overnight document review and end-of-day summary

`services/jobs.py` runs two jobs once a day, on server time (Nashville via `TZ`).
Each records the day it finished in `firm-settings/jobs.json`, so a job missed
while the server was down runs as soon as it's back; a failing job is retried
up to 3 times that day. Status and "Run now" are on the Insights tab (Daily Jobs).

- Overnight document review (`services/doc_review.py`), from `DOC_REVIEW_HOUR`
  (default 2): Claude writes a short summary (type, key dates, people, things to
  check) of each newly read document, at most `DOC_REVIEW_NIGHTLY_DOCS` a night
  (default 25; roughly 5-15 cents a document). Model `DOC_REVIEW_MODEL`
  (default claude-opus-5-5). Usage shows as "Overnight document review".
- End-of-day summary (`services/briefing.py`), from `DAILY_SUMMARY_HOUR` (default
  17, 5 PM): the only summary email. One email to the firm inbox (Gmail
  send-to-self when connected, else SendGrid to `FIRM_EMAIL`, then without
  anything from the mailbox) with tomorrow's court dates, the week ahead, clients
  waiting for a reply, other mail that matters (each email mentioned once), tasks
  due, check-ins due, firm admin, and the document summaries. While it's on, the
  separate firm admin reminder emails are off. The old `BRIEFING_HOUR` and
  `EMAIL_DIGEST_HOUR` settings do nothing now. "Worth checking" lists court dates in the next 30 days with no
  notice found on file (looked for in Court Orders, Scheduling Orders, Warrants &
  Discovery and Other), court dates that passed with nothing new set, and recent
  time that may be entered twice.

Any hour set to -1 turns that job off; `JOBS_AUTO=0` turns both off.

### Discovery review

Ask the assistant to "review the discovery" for a client. Nothing runs until you
approve the card, which shows the documents, page count and a rough cost. The
review (`services/discovery_review.py`, model `DISCOVERY_REVIEW_MODEL`, default
claude-opus-5-5) runs in the background and saves a Word report in Drafts. A
restart or deploy partway stops it; run it again. Usage shows as "Discovery
review". Try it on a made-up case: `python scripts/discovery_review_demo.py --live`.
