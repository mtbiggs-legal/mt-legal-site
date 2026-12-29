"""services/drive_store.py — Google Drive as the master copy of client documents.

Client documents live in a Workspace Shared Drive (DRIVE_SHARED_DRIVE_ID),
synced to the firm Mac by Google Drive for Desktop. The portal reaches Drive
as a service account that is a member of only that Shared Drive, never with
the attorney's own Google sign-in. No key is stored: Render proves the
service's identity to Google (GCP_WORKLOAD_IDENTITY_PROVIDER and
GCP_SERVICE_ACCOUNT_EMAIL). DRIVE_SERVICE_ACCOUNT_JSON, a downloaded key,
still works where Google allows one.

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
leave the cache for the client's Recently removed list (document_recovery), never
deleted outright.
A Drive change that can't be applied is remembered in the index ("retry") and
tried again on every pull, so one bad file neither gets lost nor blocks the rest.
"""

import hashlib
import io
import json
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
FILE_FIELDS = "id,name,mimeType,parents,trashed,md5Checksum,modifiedTime,size"

# Saving a document and queueing it happen under this lock, and so does replacing
# a cached copy with Drive's: neither side can slip between the other's two steps.
# Hold it only for work on disk, never across a call to Google.
cache_lock = _queue_lock = threading.RLock()
_tick_lock = threading.Lock()        # one pass at a time ("sync now" and the worker)
_index_lock = threading.RLock()
_thread = None
_state = {"last_pull": "", "last_push": "", "error": "", "unknown": 0}


class DriveError(Exception):
    pass


class _Waiting(DriveError):
    """The portal's own change to this file hasn't reached Drive yet."""


def _keyless() -> bool:
    return bool(shared.GCP_WORKLOAD_IDENTITY_PROVIDER and shared.GCP_SERVICE_ACCOUNT_EMAIL)


def enabled() -> bool:
    return bool(shared.DRIVE_STORAGE and shared.DRIVE_SHARED_DRIVE_ID
                and (_keyless() or shared.DRIVE_SERVICE_ACCOUNT_JSON))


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
    data.setdefault("retry", [])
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
    item = {"op": op, "key": _key(username, category, filename), "at": time.time_ns()}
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


def _keyless_credentials():
    """Short-lived access as the service account, from the file Render writes.
    Only a plain token file for that one account is accepted."""
    try:
        info = json.loads(Path(shared.GOOGLE_APPLICATION_CREDENTIALS or "missing").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise DriveError("Render hasn't set up its Google sign-in for this service. Check "
                         "GCP_WORKLOAD_IDENTITY_PROVIDER, then redeploy.") from None
    if not isinstance(info, dict) or info.get("type") != "external_account" \
            or "executable" in (info.get("credential_source") or {}):
        raise DriveError("GOOGLE_APPLICATION_CREDENTIALS isn't the file Render writes; remove that setting.")
    try:
        from google.auth import identity_pool
        creds = identity_pool.Credentials.from_info(info, scopes=SCOPES)
    except (ValueError, KeyError, TypeError):
        raise DriveError("Render's Google sign-in file could not be read. Redeploy, then try again.") from None
    if creds.service_account_email != shared.GCP_SERVICE_ACCOUNT_EMAIL:
        raise DriveError("Render's Google sign-in is for a different account than "
                         "GCP_SERVICE_ACCOUNT_EMAIL. Check it, then redeploy.")
    return creds


def _service():
    """Drive as the service account. Its reach is limited by membership: it is
    added to the client Shared Drive only, so it can see nothing else."""
    from services import gcal
    if _keyless():
        return gcal.build_service("drive", "v3", _keyless_credentials())
    try:
        info = json.loads(shared.DRIVE_SERVICE_ACCOUNT_JSON)
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    except (ValueError, KeyError, TypeError):
        raise DriveError("DRIVE_SERVICE_ACCOUNT_JSON isn't a valid service account key.") from None
    return gcal.build_service("drive", "v3", creds)


def _sign_in_refused(exc) -> bool:
    return type(exc).__name__ == "RefreshError" and not getattr(exc, "retryable", False)


SIGN_IN_REFUSED = ("Google refused the portal's sign-in. Check the workload identity provider "
                   "and the service account's Workload Identity User access.")


def check(svc=None) -> str:
    """The Shared Drive's name, if the service account can reach it and add files.
    Reads only; raises DriveError saying what to fix."""
    from services.gcal import _gcal_status
    try:
        svc = svc or _service()
        drive = svc.drives().get(driveId=shared.DRIVE_SHARED_DRIVE_ID,
                                 fields="name,capabilities/canAddChildren").execute()
    except DriveError:
        raise
    except Exception as exc:
        if _sign_in_refused(exc):
            raise DriveError(SIGN_IN_REFUSED) from None
        status = _gcal_status(exc)
        if status == 404:
            raise DriveError("The Shared Drive wasn't found: check DRIVE_SHARED_DRIVE_ID, and that the "
                             "service account is a member of it.") from None
        if status == 403:
            raise DriveError("Google refused access: check that the Google Drive API is enabled in the "
                             "service account's project.") from None
        raise DriveError(f"Google Drive could not be reached ({type(exc).__name__}).") from None
    if not (drive.get("capabilities") or {}).get("canAddChildren"):
        raise DriveError("The service account can't add files: make it a Content manager of the Shared Drive.")
    return drive.get("name", "")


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


def ensure_client_folder(username: str) -> dict:
    """Return the shared-drive client folder, creating it if needed."""
    if not enabled():
        raise DriveError("Shared Drive storage is not enabled or configured for this portal.")
    svc = _service()
    with _index_lock:
        idx = _load_index()
        folder_id = _client_folder(svc, idx, username)
        _save_index(idx)
    return {"id": folder_id,
            "url": f"https://drive.google.com/drive/folders/{folder_id}"}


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


def _retry_later(idx: dict, fid: str) -> None:
    if fid and fid not in idx["retry"]:
        idx["retry"].append(fid)


def _changed_in_drive(known: dict, meta: dict) -> bool:
    """Whether a file was edited in Drive since the portal last copied it."""
    if meta.get("md5Checksum"):
        return bool(known.get("md5")) and meta["md5Checksum"] != known["md5"]
    # Google Docs and Sheets have no checksum: go by the time of the last edit.
    return bool(known.get("modified")) and meta.get("modifiedTime") != known["modified"]


def _push_one(svc, idx: dict, item: dict) -> None:
    username, category, filename = item["key"].split("/", 2)
    path = shared.CLIENT_FILES_DIR / username / "documents" / category / filename
    known = idx["files"].get(item["key"])
    if item["op"] == "delete":
        if known:
            meta = svc.files().get(fileId=known["id"], fields="id,md5Checksum,modifiedTime,trashed",
                                   **ALL).execute()
            if not meta.get("trashed") and _changed_in_drive(known, meta):
                _retry_later(idx, known["id"])    # the next pull brings the newer version back
                storage._log_activity(username, "document_upload",
                                      f"{category} — \"{filename}\" was not deleted: it had been edited "
                                      "in Google Drive since the portal last copied it.")
                return
            svc.files().update(fileId=known["id"], body={"trashed": True}, **ALL).execute()
            idx["files"].pop(item["key"], None)
        return
    if not path.exists():
        # Nobody deleted it, so this is a lost cache file, never a reason to
        # touch the master copy: fetch that one back instead.
        log.warning("Drive: a queued %s file is missing from the portal", category)
        if known:
            _retry_later(idx, known["id"])
        else:
            storage._log_activity(username, "document_upload",
                                  f"{category} — \"{filename}\" could not be sent to Google Drive: "
                                  "the portal's copy is missing.")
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


def _check_waiting(*keys) -> None:
    """Call with cache_lock held, right before changing a cached file."""
    if any(i.get("key") in keys for i in (storage.read_json(_queue_path(), []) or [])):
        raise _Waiting("A portal change is waiting to upload.")


def _write_cache(path: Path, data: bytes) -> None:
    from services import client_files
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._atomic_write(path, client_files.encrypt(data))   # not client_files.write: no re-upload


def _retire(username: str, path: Path) -> None:
    """Out of the portal, but kept in the client's Recently removed list."""
    from services import document_recovery
    if not path.exists():
        return
    with cache_lock:
        _check_waiting(_key(username, path.parent.name, path.name))
        document_recovery.keep(path, "Google Drive")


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
            and old_key.split("/", 2)[2] == secure_filename(f["name"]) \
            and _cache_path(*old_key.split("/", 2)).exists():
        return                                    # nothing new (often our own upload)
    data, name = _download(svc, f)
    if data is None:
        if int(f.get("size") or 0) > MAX_BYTES:
            storage._log_activity(username, "document_upload",
                                  f"{category} — \"{f['name']}\" is too large to copy into the portal "
                                  f"(over {MAX_BYTES // 1024 // 1024} MB). Open it in Google Drive.")
        return
    filename = secure_filename(name) or "document"
    key = _key(username, category, filename)
    if key != old_key and key in idx["files"]:    # a different Drive file has this name
        stem, suffix = Path(filename).stem, Path(filename).suffix
        filename = f"{stem}_{fid[:6]}{suffix}"
        key = _key(username, category, filename)
    with cache_lock:
        _check_waiting(key, old_key)
        _write_cache(_cache_path(username, category, filename), data)
        if old_key and old_key != key:            # renamed or moved in Drive
            _cache_path(*old_key.split("/", 2)).unlink(missing_ok=True)
            idx["files"].pop(old_key, None)
    idx["files"][key] = {"id": fid, "md5": f.get("md5Checksum") or hashlib.md5(data).hexdigest(),
                         "modified": f.get("modifiedTime", "")}
    if not old_key:
        storage._log_activity(username, "document_upload",
                              f"{category} — \"{filename}\" added in Google Drive.")


def _try_apply(svc, idx: dict, change: dict) -> None:
    """Apply one change, or remember the file so the next pull tries again."""
    fid = change.get("fileId")
    try:
        _apply(svc, idx, change)
    except Exception as exc:
        if not isinstance(exc, _Waiting):
            log.warning("Drive change could not be applied: %s", type(exc).__name__)
        _retry_later(idx, fid)
    else:
        if fid in idx["retry"]:
            idx["retry"].remove(fid)


def _retry_change(svc, fid: str) -> dict:
    """The file's current state in Drive, in the shape of a change-feed entry."""
    from services.gcal import _gcal_status
    try:
        return {"fileId": fid, "file": svc.files().get(fileId=fid, fields=FILE_FIELDS, **ALL).execute()}
    except Exception as exc:
        if _gcal_status(exc) in (404, 410):
            return {"fileId": fid, "removed": True}
        raise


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
        waiting = list(idx["retry"])
        while token:
            page = svc.changes().list(
                pageToken=token, driveId=shared.DRIVE_SHARED_DRIVE_ID,
                includeItemsFromAllDrives=True, pageSize=200,
                fields=f"nextPageToken,newStartPageToken,changes(fileId,removed,file({FILE_FIELDS}))",
                **ALL).execute()
            for change in page.get("changes", []):
                _try_apply(svc, idx, change)
                if change.get("fileId") in waiting:
                    waiting.remove(change["fileId"])     # just tried
                seen += 1
            token = page.get("nextPageToken")
            if page.get("newStartPageToken"):
                idx["page_token"] = page["newStartPageToken"]
        for fid in waiting:
            try:
                change = _retry_change(svc, fid)
            except Exception as exc:
                log.warning("Drive retry failed: %s", type(exc).__name__)
                continue                                 # still in idx["retry"]
            _try_apply(svc, idx, change)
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
        _state["error"] = ""                     # push sets it again if an upload fails
        push(svc)
        if not _state["last_pull"] or time.time() - _state.get("_pulled", 0) >= PULL_EVERY:
            pull(svc)
            _state["_pulled"] = time.time()
    except DriveError as exc:
        _state["error"] = str(exc)
    except ValueError as exc:                    # not authorized
        _state["error"] = str(exc)
    except Exception as exc:
        log.warning("Drive sync pass failed: %s", type(exc).__name__)
        _state["error"] = (SIGN_IN_REFUSED if _sign_in_refused(exc) else
                           "Google Drive is unreachable right now; changes will retry.")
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
    idx = _load_index() if enabled() else {"files": {}, "retry": []}
    retrying = len(idx["retry"])
    return {"enabled": enabled(), "queued": queue_length() if enabled() else 0,
            "files": len(idx["files"]), "last_pull": _state["last_pull"],
            "last_push": _state["last_push"], "retrying": retrying,
            "error": _state["error"] or (f"{retrying} file(s) could not be copied from Drive yet; "
                                         "the portal will retry." if retrying else ""),
            "unknown": _state["unknown"]}
