"""services/backup.py — encrypted backups of everything under DATA_DIR.

A backup is a zip encrypted with BACKUP_ENCRYPTION_KEY, separate from
DATA_ENCRYPTION_KEY: a stolen backup plus one key still can't be read. It is
written in small pieces, so a large firm's backup doesn't need a large server
(the first version held it all in memory). It carries a list of every file's
SHA-256, checked on restore.

create()  used by scripts/backup_data.py and by Insights > Backups, which is
          how a backup leaves the server.
restore() unpacks into an empty folder; also reads backups in the old format.
check()   proves a backup file and both saved keys work, without the app: every
          record and document is really decrypted, nothing readable is kept.
"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import struct
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import shared
from services import export_crypto, storage

log = logging.getLogger(__name__)

MAGIC = b"MTLBAK2\n"
MANIFEST = "backup-manifest.json"
REMIND_DAYS = 7
DATA_FOLDERS = (
    "client-accounts", "client-data", "client-files", "client-billing", "firm-settings",
    "security-state", "leads", "pending-intake", "draft-history", "research-history",
    "case-searches", "token-usage", "blog", "email-review",
)
DATA_FILES = ("page-visits.json", "calendar-token.json", "gmail-token.json")
# On a disk of its own everything is backed up except these: process locks, the
# one-time import's copies, the disk's own folder, and the database (copied separately).
SKIP = {"locks", "migration-backup", "lost+found", "db"}

_busy = threading.Lock()


class BackupError(Exception):
    pass


def _key(text: str = None) -> bytes:
    text = (os.getenv("BACKUP_ENCRYPTION_KEY", "") if text is None else text).strip()
    if not text:
        raise BackupError("BACKUP_ENCRYPTION_KEY is not set.")
    try:
        Fernet(text.encode())
    except ValueError:
        raise BackupError("BACKUP_ENCRYPTION_KEY is not a valid key.") from None
    return text.encode()


def configured() -> bool:
    try:
        return bool(_key())
    except BackupError:
        return False


# ── The encrypted file ───────────────────────────────────────────────────────

def _cipher(key: bytes, salt: bytes) -> AESGCM:
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"mtl-backup-v2").derive(key))


class _Writer(export_crypto.EncryptingWriter):
    """The export's chunked AES-256-GCM stream, with a key made from the backup key."""

    def __init__(self, out, key: bytes):
        salt = os.urandom(16)
        self._aead, self._prefix = _cipher(key, salt), os.urandom(8)
        self._out, self._size = out, export_crypto.CHUNK
        self._buf, self._counter, self.closed = bytearray(), 0, False
        out.write(MAGIC + salt + self._prefix)


def _decrypt(backup: Path, key: bytes, out) -> None:
    """The backup's zip into `out`; BackupError for a wrong key, damage or a cut-short file."""
    wrong = "This backup can't be opened: the backup key is wrong, or the file is damaged or incomplete."
    with open(backup, "rb") as fh:
        head = fh.read(len(MAGIC))
        if head != MAGIC:                                  # the first version: one Fernet token
            try:
                out.write(Fernet(key).decrypt(head + fh.read()))
            except InvalidToken:
                raise BackupError(wrong) from None
            return
        salt, prefix = fh.read(16), fh.read(8)
        try:
            export_crypto.decrypt_chunks(fh.read, _cipher(key, salt), prefix, out)
        except (export_crypto.ExportCryptoError, struct.error):
            raise BackupError(wrong) from None


# ── Making one ───────────────────────────────────────────────────────────────

def _sources(root: Path) -> list:
    """Every file to back up except the database. A project folder (local use) holds much
    more than data, so there only the known folders are taken."""
    if root == shared.BASE_DIR:
        tops = [root / n for n in DATA_FOLDERS + DATA_FILES]
    else:
        tops = [p for p in sorted(root.iterdir()) if p.name not in SKIP]
    out = []
    for top in tops:
        out += [p for p in (sorted(top.rglob("*")) if top.is_dir() else [top])
                if p.is_file() and not p.is_symlink() and p.suffix not in (".tmp", ".bak")]
    return out


def write(out) -> dict:
    """Write an encrypted backup to the open binary file `out`. Returns its counts."""
    key, root, sums = _key(), Path(shared.DATA_ROOT), {}

    def add(z, path: Path, name: str) -> None:
        try:
            src = open(path, "rb")
        except FileNotFoundError:
            return                                         # removed since it was listed
        digest = hashlib.sha256()
        info = zipfile.ZipInfo(name, datetime.now().timetuple()[:6])
        info.compress_type = zipfile.ZIP_DEFLATED
        with src, z.open(info, "w", force_zip64=True) as dst:
            while block := src.read(1 << 18):
                digest.update(block)
                dst.write(block)
        sums[name] = digest.hexdigest()

    with _Writer(out, key) as enc, zipfile.ZipFile(enc, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        # The database first, through SQLite's own backup: a consistent copy while the
        # app is writing. Documents added after it are extra files, never missing ones.
        if shared.DB_PATH.exists():
            from services import db
            with tempfile.TemporaryDirectory() as tmp:
                snap = Path(tmp) / "mt-legal.db"
                copy = sqlite3.connect(str(snap))
                db.conn().backup(copy)
                copy.close()
                add(z, snap, shared.DB_PATH.relative_to(root).as_posix())
        for p in _sources(root):
            add(z, p, p.relative_to(root).as_posix())
        z.writestr(MANIFEST, json.dumps({"made": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "files": sums}))
    return {"files": len(sums)}


def file_name() -> str:
    return f"mt-legal-{datetime.now():%Y%m%d-%H%M}.bak"


def create(out_dir: Path) -> Path:
    """Write a backup into a folder outside the project and the data folder."""
    storage.require_outside_dir(out_dir, shared.BASE_DIR)
    storage.require_outside_dir(out_dir, shared.DATA_ROOT)
    _key()
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / file_name()
    part = dest.with_suffix(".part")
    try:
        with open(part, "wb") as fh:
            write(fh)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


# ── Restoring and checking ───────────────────────────────────────────────────

def restore(backup: Path, to: Path, key: str = None) -> int:
    """Unpack into an empty folder, checking every file against the backup's list."""
    to.mkdir(parents=True, exist_ok=True)
    if any(to.iterdir()):
        raise BackupError(f"{to} is not empty. Restore into an empty folder.")
    with tempfile.TemporaryFile() as tmp:                  # its contents are still encrypted by the app
        _decrypt(backup, _key(key), tmp)
        tmp.seek(0)
        with zipfile.ZipFile(tmp) as z:
            names = [i.filename for i in z.infolist()]
            for name in names:
                if to.resolve() not in (to / name).resolve().parents:
                    raise BackupError(f"Unsafe path in the backup: {name}")
            listed = json.loads(z.read(MANIFEST))["files"] if MANIFEST in names else None
            files = [n for n in names if n != MANIFEST]
            if listed is not None and set(listed) != set(files):
                raise BackupError("The backup's list doesn't match its files.")
            for name in files:
                target = to / name
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with z.open(name) as src, open(target, "wb") as dst:
                    while block := src.read(1 << 18):
                        digest.update(block)
                        dst.write(block)
                if listed is not None and digest.hexdigest() != listed[name]:
                    raise BackupError(f"{name} doesn't match the backup's list.")
    return len(files)


def check(backup: Path, backup_key: str, data_key: str) -> dict:
    """Restore into a temporary folder and decrypt everything with the data key.
    Returns counts; "problems" lists what couldn't be read."""
    from services.client_files import MAGIC as DOC_MAGIC
    try:
        data = Fernet(data_key.strip().encode())
    except ValueError:
        raise BackupError("The data key is not a valid key.") from None
    out = {"files": 0, "clients": 0, "matters": 0, "log_entries": 0, "documents": 0, "problems": []}

    def opens(blob, what) -> bool:
        try:
            data.decrypt(bytes(blob))
            return True
        except InvalidToken:
            out["problems"].append(what)
            return False

    folder = Path(tempfile.mkdtemp(prefix="mtl-check-"))
    try:
        out["files"] = restore(backup, folder / "data", backup_key)
        root = folder / "data"
        database = root / "db" / "mt-legal.db"
        if database.is_file():
            c = sqlite3.connect(str(database))
            try:
                if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    out["problems"].append("the database is damaged")
                for (user, blob) in c.execute("SELECT username, data FROM clients"):
                    out["clients"] += opens(blob, f"client record {user}")
                for (mid, blob) in c.execute("SELECT id, data FROM matters"):
                    out["matters"] += opens(blob, f"matter {mid}")
                for (n, blob) in c.execute("SELECT id, detail FROM audit_log"):
                    out["log_entries"] += blob is None or opens(blob, f"activity log entry {n}")
            finally:
                c.close()
        else:
            out["problems"].append("there is no database in this backup")
        for p in root.rglob("*"):
            if p.is_file() and p != database:
                raw, name = p.read_bytes(), p.relative_to(root).as_posix()
                if raw.startswith(DOC_MAGIC):
                    ok = opens(raw[len(DOC_MAGIC):], name)
                    out["documents"] += ok and "/documents/" in name
                elif raw.startswith(b"gAAAA"):
                    opens(raw, name)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out


# ── Downloading from the portal ──────────────────────────────────────────────

def _state_path():
    return shared.FIRM_SETTINGS_DIR / "backup.json"


def status() -> dict:
    state = storage.read_json(_state_path(), {}) or {}
    return {"configured": configured(), "last_download": state.get("last_download", ""),
            "size": state.get("size", 0)}


def overdue(now: datetime = None) -> str:
    """A reminder for the morning briefing, or "". Only for a server with its own data disk."""
    if shared.DATA_ROOT == shared.BASE_DIR:
        return ""
    last = status()["last_download"]
    if not last:
        return "No backup has been downloaded yet (Insights > Backups)"
    days = ((now or datetime.now()) - datetime.fromisoformat(last)).days
    return f"Last backup was downloaded {days} days ago (Insights > Backups)" if days >= REMIND_DAYS else ""


def prepare() -> Path:
    """A finished backup in a temporary file, for download() to send. One at a time."""
    if not _busy.acquire(blocking=False):
        raise BackupError("A backup is already being made. Try again in a few minutes.")
    path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="mtl-backup-", suffix=".bak", delete=False) as fh:
            path = Path(fh.name)
            write(fh)
        return path
    except BaseException:
        if path:
            path.unlink(missing_ok=True)
        _busy.release()
        raise


def finish(path: Path) -> None:
    path.unlink(missing_ok=True)
    try:
        _busy.release()
    except RuntimeError:
        pass


def download(path: Path):
    """Yield the file; the download is noted only once the last piece is handed over."""
    size = path.stat().st_size
    with open(path, "rb") as fh:
        while block := fh.read(1 << 16):
            yield block
    storage.write_json(_state_path(), {"last_download": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "size": size})
