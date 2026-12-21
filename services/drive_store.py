"""services/drive_store.py — Google Drive as the master copy of client documents.

Client documents live in a Workspace Shared Drive (DRIVE_SHARED_DRIVE_ID),
synced to the firm Mac by Google Drive for Desktop. The portal reaches Drive
as a service account (DRIVE_SERVICE_ACCOUNT_JSON) that is a member of only
that Shared Drive, never with the attorney's own Google sign-in:

    MT Legal Clients / <Client Name> (<username>) / <Category> / files

The portal's encrypted folders (CLIENT_FILES_DIR) stay as a local cache, so
everything that reads documents is unchanged. Two directions, one worker:

- Portal to Drive: client_files.write/write_path/delete call queue_put /
  queue_delete. The queue is saved to disk and worked by a background thread,
  so a Google outage delays an upload but never a portal request.
- Drive to portal: about every minute the worker reads the Shared Drive's
  change list and applies new, edited, renamed, moved and trashed files to the
  cache. Google Docs/Sheets/Slides are exported as Word/Excel/PDF copies.

The index (FIRM_SETTINGS_DIR/drive-index.json) maps each cached file to its
Drive id and MD5, so unchanged content is never sent back. If a file changed
in Drive since the portal last saw it, the portal's version is uploaded beside
it as "<name> (portal copy)" instead of replacing it. Files trashed in Drive
leave the cache into the client's .drive-trash folder, never deleted outright.
"""

import hashlib
import io
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from werkzeug.utils import secure_filename

import shared
from services import storage

log = logging.getLogger(__name__)

FOLDER = "application/vnd.google-apps.folder"
# Google-native files have no bytes of their own; export them for the portal.
EXPORTS = {
    "application/vnd.google-apps.document":
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    "application/vnd.google-apps.spreadsheet":
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
}
PUSH_EVERY = 10          # seconds between queue passes
PULL_EVERY = 60          # seconds between change-feed reads
MAX_BYTES = 50 * 1024 * 1024
ALL = {"supportsAllDrives": True}

_queue_lock = threading.Lock()
_tick_lock = threading.Lock()        # one pass at a time ("sync now" and the worker)
_index_lock = threading.RLock()
_thread = None
_state = {"last_pull": "", "last_push": "", "error": "", "unknown": 0}


class DriveError(Exception):
    pass


def enabled() -> bool:
    return bool(shared.DRIVE_STORAGE and shared.DRIVE_SHARED_DRIVE_ID and shared.DRIVE_SERVICE_ACCOUNT_JSON)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# ── Files on disk: the queue and the index ───────────────────────────────────

def _queue_path():
    return shared.FIRM_SETTINGS_DIR / "drive-queue.json"


def _index_path():
    return shared.FIRM_SETTINGS_DIR / "drive-index.json"


def _load_index() -> dict:
    data = storage.read_json(_index_path(), {}) or {}
    for k in ("clients", "categories", "files"):
        data.setdefault(k, {})
    data.setdefault("page_token", "")
    return data


def _save_index(data: dict) -> None:
    storage.write_json(_index_path(), data, indent=None)


def _key(username: str, category: str, filename: str) -> str:
    return f"{username}/{category}/{filename}"


def _split(path: Path):
    """(username, category, filename) for a cached document path, else None."""
    try:
        rel = Path(path).resolve().relative_to(shared.CLIENT_FILES_DIR.resolve())
    except (ValueError, OSError):
        return None
    parts = rel.parts
    if len(parts) != 4 or parts[1] != "documents" or parts[2] not in shared.DOCS_CATEGORIES:
        return None
    return parts[0], parts[2], parts[3]


def _enqueue(op: str, path: Path) -> None:
    where = _split(path)
    if not where:
        return
    username, category, filename = where
    item = {"op": op, "key": _key(username, category, filename), "at": _now()}
    with _queue_lock:
        items = [i for i in (storage.read_json(_queue_path(), []) or []) if i.get("key") != item["key"]]
        items.append(item)                       # the latest change to a file wins
        storage.write_json(_queue_path(), items, indent=None)


def queue_put(path: Path) -> None:
    """A cached document was written: send it to Drive (soon, in the background)."""
    if enabled():
        _enqueue("put", path)


def queue_delete(path: Path) -> None:
    """A cached document was deleted: move it to Drive's trash."""
    if enabled():
        _enqueue("delete", path)


def queue_length() -> int:
    with _queue_lock:
        return len(storage.read_json(_queue_path(), []) or [])


# ── Google Drive ─────────────────────────────────────────────────────────────

SCOPES = ["https://www.googleapis.com/auth/drive"]


def _service():
    """Drive as the service account. Its reach is limited by membership: it is
    added to the client Shared Drive only, so it can see nothing else."""
    import json
    from services import gcal
    try:
        info = json.loads(shared.DRIVE_SERVICE_ACCOUNT_JSON)
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    except (ValueError, KeyError, TypeError):
        raise DriveError("DRIVE_SERVICE_ACCOUNT_JSON isn't a valid service account key.") from None
    return gcal.build_service("drive", "v3", creds)


def _folder(svc, name: str, parent: str) -> str:
    body = {"name": name, "mimeType": FOLDER, "parents": [parent]}
    return svc.files().create(body=body, fields="id", **ALL).execute()["id"]


def _client_folder(svc, idx: dict, username: str) -> str:
    fid = idx["clients"].get(username)
    if fid:
        return fid
    client = storage.load_client(username) or {}
    name = f"{(client.get('client_name') or username).strip()} ({username})"
    fid = _folder(svc, name.replace("/", "-")[:200], shared.DRIVE_SHARED_DRIVE_ID)
    idx["clients"][username] = fid
    return fid


def _category_folder(svc, idx: dict, username: str, category: str) -> str:
    key = f"{username}/{category}"
    fid = idx["categories"].get(key)
    if fid:
        return fid
    fid = _folder(svc, category, _client_folder(svc, idx, username))
    idx["categories"][key] = fid
    return fid


def _media(data: bytes, filename: str):
    import mimetypes
    from googleapiclient.http import MediaIoBaseUpload
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return MediaIoBaseUpload(io.BytesIO(data), mimetype=mime, resumable=False)


def _push_one(svc, idx: dict, item: dict) -> None:
    username, category, filename = item["key"].split("/", 2)
    path = shared.CLIENT_FILES_DIR / username / "documents" / category / filename
    known = idx["files"].get(item["key"])
    if item["op"] == "delete" or not path.exists():
        if known:
            svc.files().update(fileId=known["id"], body={"trashed": True}, **ALL).execute()
            idx["files"].pop(item["key"], None)
        return
    from services import client_files
    data = client_files.read_bytes(path)
    md5 = hashlib.md5(data).hexdigest()
    if known and known.get("md5") == md5:
        return                                    # Drive already has exactly this
    parent = _category_folder(svc, idx, username, category)
    if known:
        meta = svc.files().get(fileId=known["id"], fields="id,md5Checksum,trashed", **ALL).execute()
        if not meta.get("trashed") and meta.get("md5Checksum") in (known.get("md5"), md5):
            res = svc.files().update(fileId=known["id"], media_body=_media(data, filename),
                                     fields="id,md5Checksum,modifiedTime", **ALL).execute()
            idx["files"][item["key"]] = {"id": res["id"], "md5": res.get("md5Checksum", md5),
                                         "modified": res.get("modifiedTime", "")}
            return
        # Edited in Drive since the portal last saw it: keep both.
        stem, suffix = Path(filename).stem, Path(filename).suffix
        copy_name = f"{stem} (portal copy){suffix}"
        res = svc.files().create(body={"name": copy_name, "parents": [parent]},
                                 media_body=_media(data, copy_name),
                                 fields="id,md5Checksum,modifiedTime", **ALL).execute()
        # The log gets the folder only; the file name goes to the client's
        # encrypted activity history.
        log.warning("Drive: a %s file changed in Drive and in the portal; kept both", category)
        storage._log_activity(username, "document_upload",
                              f"{category} — \"{filename}\" was changed in Google Drive and in the "
                              f"portal at once; the portal's version was saved as \"{copy_name}\".")
        return
    res = svc.files().create(body={"name": filename, "parents": [parent]},
                             media_body=_media(data, filename),
                             fields="id,md5Checksum,modifiedTime", **ALL).execute()
    idx["files"][item["key"]] = {"id": res["id"], "md5": res.get("md5Checksum", md5),
                                 "modified": res.get("modifiedTime", "")}


def push(svc=None) -> int:
    """Send queued changes to Drive. Returns how many were done; failures stay queued."""
    with _queue_lock:
        items = list(storage.read_json(_queue_path(), []) or [])
    if not items:
        return 0
    svc = svc or _service()
    done = []
    with _index_lock:
        idx = _load_index()
        for item in items:
            try:
                _push_one(svc, idx, item)
                done.append(item)
            except DriveError:
                raise
            except Exception as exc:                 # one bad file never blocks the rest
                log.warning("Drive upload failed for one file: %s", type(exc).__name__)
                _state["error"] = "Some uploads are waiting to retry."
        _save_index(idx)
    with _queue_lock:
        left = [i for i in (storage.read_json(_queue_path(), []) or [])
                if not any(d["key"] == i["key"] and d["at"] == i["at"] for d in done)]
        storage.write_json(_queue_path(), left, indent=None)
    _state["last_push"] = _now()
    return len(done)


# ── Drive to portal ──────────────────────────────────────────────────────────

def _where(idx: dict, parents) -> tuple:
    """(username, category) for a file whose parent is a known category folder."""
    for parent in parents or []:
        for key, fid in idx["categories"].items():
            if fid == parent:
                username, category = key.split("/", 1)
                return username, category
    return None, None


def _adopt_folder(idx: dict, f: dict) -> None:
    """A category folder made in Drive (on the Mac) inside a client folder."""
    if f.get("trashed") or f["name"] not in shared.DOCS_CATEGORIES:
        return
    for username, cid in idx["clients"].items():
        if cid in (f.get("parents") or []):
            idx["categories"].setdefault(f"{username}/{f['name']}", f["id"])


def _cache_path(username, category, filename) -> Path:
    return shared.CLIENT_FILES_DIR / username / "documents" / category / filename


def _write_cache(path: Path, data: bytes) -> None:
    from services import client_files
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._atomic_write(path, client_files.encrypt(data))   # not client_files.write: no re-upload


def _retire(username: str, path: Path) -> None:
    """Out of the portal, but kept: move to the client's .drive-trash folder."""
    if not path.exists():
        return
    trash = shared.CLIENT_FILES_DIR / username / ".drive-trash"
    trash.mkdir(parents=True, exist_ok=True)
    path.replace(trash / f"{datetime.now():%Y%m%d%H%M%S}_{path.parent.name}_{path.name}")


def _by_id(idx: dict, fid: str):
    return next((k for k, v in idx["files"].items() if v.get("id") == fid), None)


def _download(svc, f: dict):
    mime = f.get("mimeType", "")
    if mime in EXPORTS:
        out_mime, ext = EXPORTS[mime]
        data = svc.files().export(fileId=f["id"], mimeType=out_mime).execute()
        name = f["name"] if f["name"].lower().endswith(ext) else f["name"] + ext
        return data, name
    if mime.startswith("application/vnd.google-apps."):
        return None, None                         # forms, shortcuts, maps: nothing to show
    if int(f.get("size") or 0) > MAX_BYTES:
        return None, None
    return svc.files().get_media(fileId=f["id"], **ALL).execute(), f["name"]


def _apply(svc, idx: dict, change: dict) -> None:
    fid = change.get("fileId")
    f = change.get("file") or {}
    old_key = _by_id(idx, fid)
    if change.get("removed") or f.get("trashed"):
        if old_key:
            username, category, filename = old_key.split("/", 2)
            _retire(username, _cache_path(username, category, filename))
            idx["files"].pop(old_key, None)
            storage._log_activity(username, "document_delete",
                                  f"{category} — \"{filename}\" removed in Google Drive.")
        return
    if f.get("mimeType") == FOLDER:
        _adopt_folder(idx, f)
        return
    username, category = _where(idx, f.get("parents"))
    if not username:
        if old_key:                               # moved out of every client folder
            u, c, n = old_key.split("/", 2)
            _retire(u, _cache_path(u, c, n))
            idx["files"].pop(old_key, None)
        else:
            _state["unknown"] += 1
        return
    if old_key and idx["files"][old_key].get("md5") and idx["files"][old_key]["md5"] == f.get("md5Checksum") \
            and old_key.split("/", 2)[:2] == [username, category] \
            and old_key.split("/", 2)[2] == secure_filename(f["name"]):
        return                                    # nothing new (often our own upload)
    data, name = _download(svc, f)
    if data is None:
        return
    filename = secure_filename(name) or "document"
    key = _key(username, category, filename)
    if key != old_key and key in idx["files"]:    # a different Drive file has this name
        stem, suffix = Path(filename).stem, Path(filename).suffix
        filename = f"{stem}_{fid[:6]}{suffix}"
        key = _key(username, category, filename)
    if old_key and old_key != key:                # renamed or moved in Drive
        ou, oc, on = old_key.split("/", 2)
        old = _cache_path(ou, oc, on)
        if old.exists():
            old.unlink()
        idx["files"].pop(old_key, None)
    _write_cache(_cache_path(username, category, filename), data)
    idx["files"][key] = {"id": fid, "md5": f.get("md5Checksum") or hashlib.md5(data).hexdigest(),
                         "modified": f.get("modifiedTime", "")}
    if not old_key:
        storage._log_activity(username, "document_upload",
                              f"{category} — \"{filename}\" added in Google Drive.")


def pull(svc=None) -> int:
    """Apply Drive changes to the portal's cache. Returns how many were read."""
    svc = svc or _service()
    seen = 0
    with _index_lock:
        idx = _load_index()
        token = idx.get("page_token")
        if not token:
            idx["page_token"] = svc.changes().getStartPageToken(
                driveId=shared.DRIVE_SHARED_DRIVE_ID, **ALL).execute()["startPageToken"]
            _save_index(idx)
            return 0
        while token:
            page = svc.changes().list(
                pageToken=token, driveId=shared.DRIVE_SHARED_DRIVE_ID,
                includeItemsFromAllDrives=True, pageSize=200,
                fields="nextPageToken,newStartPageToken,changes(fileId,removed,file(id,name,"
                       "mimeType,parents,trashed,md5Checksum,modifiedTime,size))",
                **ALL).execute()
            for change in page.get("changes", []):
                try:
                    _apply(svc, idx, change)
                except Exception as exc:
                    log.warning("Drive change could not be applied: %s", type(exc).__name__)
                seen += 1
            token = page.get("nextPageToken")
            if page.get("newStartPageToken"):
                idx["page_token"] = page["newStartPageToken"]
        _save_index(idx)
    _state["last_pull"] = _now()
    return seen


# ── Worker and status ────────────────────────────────────────────────────────

def tick() -> None:
    """One push-and-pull pass. Never raises, so the thread can't die."""
    if not enabled() or not _tick_lock.acquire(blocking=False):
        return                                   # a pass is already running
    try:
        svc = _service()
        push(svc)
        if not _state["last_pull"] or time.time() - _state.get("_pulled", 0) >= PULL_EVERY:
            pull(svc)
            _state["_pulled"] = time.time()
        _state["error"] = ""
    except DriveError as exc:
        _state["error"] = str(exc)
    except ValueError as exc:                    # not authorized
        _state["error"] = str(exc)
    except Exception as exc:
        log.warning("Drive sync pass failed: %s", type(exc).__name__)
        _state["error"] = "Google Drive is unreachable right now; changes will retry."
    finally:
        _tick_lock.release()


def _loop() -> None:
    while True:
        tick()
        time.sleep(PUSH_EVERY)


def start() -> None:
    global _thread
    if _thread is None and enabled():
        _thread = threading.Thread(target=_loop, daemon=True, name="drive-sync")
        _thread.start()


def status() -> dict:
    idx = _load_index() if enabled() else {"files": {}}
    return {"enabled": enabled(), "queued": queue_length() if enabled() else 0,
            "files": len(idx["files"]), "last_pull": _state["last_pull"],
            "last_push": _state["last_push"], "error": _state["error"],
            "unknown": _state["unknown"]}
