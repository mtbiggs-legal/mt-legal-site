"""Check a portal backup on the Mac: that the file is whole, and that both saved
keys open it. The same check as `scripts/backup_data.py check`, in one file that
needs only `cryptography`, so the Mac needs no copy of the project.

    python3 check_backup.py                     (the newest mt-legal-*.bak in Downloads)
    python3 check_backup.py path/to/file.bak

It asks for both keys, sends nothing anywhere, changes nothing and leaves
nothing behind. Kept in step with services/backup.py by tests/test_backup.py.
Works with Python 3.9, the version Apple's developer tools install.
"""

import getpass
import hashlib
import json
import shutil
import sqlite3
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

BACKUP_MAGIC = b"MTLBAK2\n"
DOC_MAGIC = b"MTLENC1\n"
MANIFEST = "backup-manifest.json"
DATABASE = "db/mt-legal.db"
MAX_CHUNK = 1048592
MORE, LAST = b'more', b'last'
WRONG = "This backup can't be opened: the backup key is wrong, or the file is damaged or incomplete."


class CheckError(Exception):
    pass


def _fernet(key, name):
    try:
        return Fernet(key.strip().encode())
    except ValueError:
        raise CheckError("What you pasted for %s is not a valid key." % name) from None


def _decrypt(path, key, out):
    with open(path, "rb") as fh:
        if fh.read(len(BACKUP_MAGIC)) != BACKUP_MAGIC:
            raise CheckError("That file is not a backup from the portal.")
        salt, prefix = fh.read(16), fh.read(8)
        aead = AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt,
                           info=b"mtl-backup-v2").derive(key.strip().encode()))
        counter, last = 0, False
        while not last:
            size = fh.read(4)
            length = struct.unpack(">I", size)[0] if len(size) == 4 else 0
            if not 16 <= length <= MAX_CHUNK:
                raise CheckError(WRONG)
            block, nonce = fh.read(length), prefix + struct.pack(">I", counter)
            try:
                plain = aead.decrypt(nonce, block, MORE)
            except (InvalidTag, ValueError):
                try:
                    plain, last = aead.decrypt(nonce, block, LAST), True
                except (InvalidTag, ValueError):
                    raise CheckError(WRONG) from None
            out.write(plain)
            counter += 1
        if fh.read(1):
            raise CheckError(WRONG)


def check(path, backup_key, data_key):
    """Counts of what was read; "problems" lists what couldn't be."""
    _fernet(backup_key, "BACKUP_ENCRYPTION_KEY")
    data = _fernet(data_key, "DATA_ENCRYPTION_KEY")
    out = {"files": 0, "clients": 0, "matters": 0, "log_entries": 0, "documents": 0, "problems": []}

    def opens(blob, what):
        try:
            data.decrypt(bytes(blob))
            return True
        except InvalidToken:
            out["problems"].append(what)
            return False

    folder = Path(tempfile.mkdtemp(prefix="mtl-check-"))
    try:
        with tempfile.TemporaryFile() as tmp:
            _decrypt(path, backup_key, tmp)
            tmp.seek(0)
            with zipfile.ZipFile(tmp) as z:
                files = [n for n in z.namelist() if n != MANIFEST]
                listed = json.loads(z.read(MANIFEST))["files"]
                if set(listed) != set(files):
                    raise CheckError("The backup's list doesn't match its files.")
                for name in files:
                    raw = z.read(name)
                    if hashlib.sha256(raw).hexdigest() != listed[name]:
                        raise CheckError("%s doesn't match the backup's list." % name)
                    out["files"] += 1
                    if name == DATABASE:
                        (folder / "check.db").write_bytes(raw)
                    elif raw.startswith(DOC_MAGIC):
                        out["documents"] += opens(raw[len(DOC_MAGIC):], name) and "/documents/" in name
                    elif raw.startswith(b"gAAAA"):
                        opens(raw, name)
        if (folder / "check.db").exists():
            c = sqlite3.connect(str(folder / "check.db"))
            try:
                if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    out["problems"].append("the database is damaged")
                for user, blob in c.execute("SELECT username, data FROM clients"):
                    out["clients"] += opens(blob, "client record %s" % user)
                for mid, blob in c.execute("SELECT id, data FROM matters"):
                    out["matters"] += opens(blob, "matter %s" % mid)
                for n, blob in c.execute("SELECT id, detail FROM audit_log"):
                    out["log_entries"] += blob is None or opens(blob, "activity log entry %s" % n)
            finally:
                c.close()
        else:
            out["problems"].append("there is no database in this backup")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out


def newest(folder):
    found = sorted(folder.glob("mt-legal-*.bak"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise CheckError("There is no mt-legal backup in %s. Download one from Insights > Backups first." % folder)
    return found[-1]


def _ask(name):
    typed = getpass.getpass("Paste %s, then press Return: " % name)
    return "".join(ch for ch in typed if ch.isprintable()).strip()


def main(argv):
    try:
        path = Path(argv[0]) if argv else newest(Path.home() / "Downloads")
        if not path.is_file():
            raise CheckError("There is no file at %s." % path)
        print("Checking %s" % path)
        print("Use the LIVE server's keys, from your password manager. Nothing shows as you paste.")
        backup_key, data_key = _ask("BACKUP_ENCRYPTION_KEY"), _ask("DATA_ENCRYPTION_KEY")
        r = check(path, backup_key, data_key)
    except CheckError as exc:
        print("\nPROBLEM: %s" % exc)
        return 1
    print("\nOpened with the backup key: %d files, all matching the backup's list." % r["files"])
    print("Read with the data key: %d client records, %d matters, %d documents, %d activity log entries."
          % (r["clients"], r["matters"], r["documents"], r["log_entries"]))
    if r["problems"]:
        print("\nPROBLEM: %d item(s) could not be read. The data key may be the wrong one." % len(r["problems"]))
        for p in r["problems"][:10]:
            print("  - %s" % p)
        return 1
    print("\nGOOD: this backup can be restored, and both keys work.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
