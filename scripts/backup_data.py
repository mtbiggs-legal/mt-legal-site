"""Make, check or restore an encrypted backup of everything under DATA_DIR.

    python scripts/backup_data.py create --out D:\\mt-legal-backups
    python scripts/backup_data.py check D:\\mt-legal-backups\\mt-legal-20261109-0900.bak
    python scripts/backup_data.py restore D:\\mt-legal-backups\\mt-legal-20261109-0900.bak --to C:\\restore-test

From the live server, use Insights > Backups in the attorney portal instead of
`create`. `check` asks for both keys (paste them from your password manager;
nothing shows as you paste), so it also proves the saved keys are right. It
never uses this computer's own .env keys, changes nothing, and leaves nothing
behind. docs/DEPLOY.md, "Data and backups", has the steps for a real restore.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env")   # this project's own only

from services import backup  # noqa: E402


def _ask(name: str) -> str:
    # In a classic console Ctrl+V can arrive as a control character: drop those.
    return "".join(ch for ch in getpass.getpass(f"Paste {name}, then press Enter: ") if ch.isprintable()).strip()


def _check(path: Path) -> int:
    if not path.is_file():
        raise backup.BackupError(f"There is no file at {path}.")
    print("Use the LIVE server's keys, from your password manager. Nothing shows as you paste.")
    backup_key, data_key = _ask("BACKUP_ENCRYPTION_KEY"), _ask("DATA_ENCRYPTION_KEY")
    print("Checking every file. This can take a few minutes.", flush=True)
    r = backup.check(path, backup_key, data_key)
    print(f"\nOpened with the backup key: {r['files']} files, all matching the backup's list.\n"
          f"Read with the data key: {r['clients']} client records, {r['matters']} matters, "
          f"{r['documents']} documents, {r['log_entries']} activity log entries.")
    if r["problems"]:
        print(f"\nPROBLEM: {len(r['problems'])} item(s) could not be read. The data key may be the wrong one.")
        for p in r["problems"][:10]:
            print("  -", p)
        return 1
    print("\nGOOD: this backup can be restored, and both keys work.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--out", required=True, type=Path)
    k = sub.add_parser("check")
    k.add_argument("backup", type=Path)
    r = sub.add_parser("restore")
    r.add_argument("backup", type=Path)
    r.add_argument("--to", required=True, type=Path)
    args = ap.parse_args()
    try:
        if args.cmd == "create":
            print(f"Backup written: {backup.create(args.out)}")
        elif args.cmd == "check":
            return _check(args.backup)
        else:
            print(f"Restored {backup.restore(args.backup, args.to)} file(s) into {args.to}. "
                  "Point DATA_DIR at that folder to use it.")
    except backup.BackupError as exc:
        raise SystemExit(str(exc)) from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
