"""Move every client document into the Google Drive Shared Drive (one time).

Run it in the Render Shell BEFORE setting DRIVE_STORAGE in Render's Environment:
with Drive already on, the portal's own sync would work the same upload list at
the same time and could upload files twice. DRIVE_SHARED_DRIVE_ID and the service
account's sign-in must be set (docs/DEPLOY.md).

    DRIVE_STORAGE=1 python scripts/drive_migrate.py            # counts, and checks the connection
    DRIVE_STORAGE=1 python scripts/drive_migrate.py --apply    # upload everything

The portal's encrypted copies stay where they are (they become the cache), so
nothing is lost if this stops part way; running it again skips what Drive
already has.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import shared  # noqa: E402
from services import drive_store  # noqa: E402


def documents():
    base = shared.CLIENT_FILES_DIR
    if not base.exists():
        return []
    out = []
    for client in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for category in shared.DOCS_CATEGORIES:
            folder = client / "documents" / category
            if folder.is_dir():
                out += [f for f in sorted(folder.iterdir()) if f.is_file() and not f.name.startswith(".")]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="upload (default: dry run)")
    args = ap.parse_args(argv)
    files = documents()
    clients = {f.parts[-4] for f in files}
    print(f"{len(files)} document(s) for {len(clients)} client(s).")
    if not drive_store.enabled():
        print("DRIVE_STORAGE=1, DRIVE_SHARED_DRIVE_ID and the service account's sign-in "
              "(GCP_WORKLOAD_IDENTITY_PROVIDER and GCP_SERVICE_ACCOUNT_EMAIL) must be set.")
        return 1
    try:
        svc = drive_store._service()
        print(f'Connected to "{drive_store.check(svc)}" in Google Drive.')
    except drive_store.DriveError as exc:
        print(f"Not connected: {exc}")
        return 1
    if not args.apply:
        print("Dry run. Re-run with --apply to upload.")
        return 0
    drive_store.pull(svc)            # take the change-feed position first: no Mac edit is missed
    for f in files:
        drive_store.queue_put(f)
    total = 0
    while drive_store.queue_length():
        done = drive_store.push(svc)
        total += done
        print(f"  uploaded {total} of {len(files)}")
        if not done:
            print("Some files could not be uploaded; run again to retry them.")
            return 1
    print("Done. Every document is in Google Drive.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
