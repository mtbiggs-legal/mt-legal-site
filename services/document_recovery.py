"""services/document_recovery.py — documents removed from a client's file, kept
so the attorney can put them back.

client_files.delete() and a file trashed in Google Drive both end up here:
CLIENT_FILES_DIR/<username>/.removed/<id> (the encrypted document) beside
<id>.json (encrypted: where it was, when and by whom it was removed). The folder
is outside documents/, so the client portal, document lists, searches, the Mac
export and Google Drive never see it; backups do include it.

Nothing is purged on its own. purge() is the only permanent delete, and only
the attorney can ask for it (Documents tab > Recently removed).
"""

import logging
import re
import secrets
from datetime import datetime
from pathlib import Path

import shared
from services import storage

log = logging.getLogger(__name__)

_ID = re.compile(r"\d{20}-[0-9a-f]{8}\Z")


class RecoveryError(ValueError):
    pass


def _folder(username: str) -> Path:
    return shared.CLIENT_FILES_DIR / storage.safe_username(username) / ".removed"


def keep(path: Path, by: str = "") -> str:
    """Move a document out of the client's file into the removed folder.
    Returns its id, or "" when there was no file. If this raises, the document
    is still where it was. Call with drive_store.cache_lock held."""
    from services import client_files
    path = Path(path)
    if not path.is_file():
        return ""
    username, category = path.parts[-4], path.parts[-2]
    now = datetime.now()
    item = f"{now:%Y%m%d%H%M%S%f}-{secrets.token_hex(4)}"
    folder = _folder(username)
    folder.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes()
    # Details first: details without a document are ignored, a document
    # without details could not be put back.
    storage.write_encrypted_json(folder / f"{item}.json", {
        "category": category, "filename": path.name, "by": by,
        "removed_at": now.strftime("%Y-%m-%dT%H:%M:%S"), "size": client_files.plain_size(path)})
    if client_files.is_encrypted(raw):
        path.replace(folder / item)
    else:                                        # a legacy plaintext file
        storage._atomic_write(folder / item, client_files.encrypt(raw))
        path.unlink()
    return item


def _details(username: str, item: str):
    if not _ID.match(item or "") or not (_folder(username) / item).is_file():
        return None
    data = storage.read_encrypted_json(_folder(username) / f"{item}.json")
    return data if isinstance(data, dict) and data.get("filename") else None


def items(username: str) -> list:
    """Removed documents, most recent first."""
    folder = _folder(username)
    if not folder.is_dir():
        return []
    out = []
    for f in sorted(folder.iterdir(), reverse=True):
        if _ID.match(f.name):
            d = _details(username, f.name)
            if d:
                out.append({"id": f.name, **d})
            else:
                log.warning("A removed document's details can't be read (%s)", f.name)
    return out


def restore(username: str, item: str) -> dict:
    """Put a removed document back in its folder (a numbered name if that name
    is taken again). Returns {category, filename}."""
    from services import client_files, drive_store
    with drive_store.cache_lock:
        d = _details(username, item)
        if not d:
            raise RecoveryError("That document is no longer in Recently removed.")
        # A folder that no longer exists: Drafts, which the client can't see.
        category = d["category"] if d["category"] in shared.DOCS_CATEGORIES else "Drafts"
        dest = client_files.unique_path(username, category, d["filename"])
        (_folder(username) / item).replace(dest)
        drive_store.queue_put(dest)
        (_folder(username) / f"{item}.json").unlink(missing_ok=True)
    return {"category": category, "filename": dest.name}


def purge(username: str, item: str) -> dict:
    """Permanently delete one removed document, with the text the portal copied
    from it (search index, overnight summary, draft history). Those go first: if
    one can't be updated, the document stays listed and the purge can be retried."""
    from services import client_files, discovery_review, doc_index, doc_review, draft_versions, drive_store
    gone = RecoveryError("That document is no longer in Recently removed.")
    d = _details(username, item)
    if not d:
        raise gone
    # A running review may already have read this document and would quote it in
    # its report. (One that starts later can't: the document is off the file.)
    if discovery_review.status(username).get("status") == "running":
        raise RecoveryError("A discovery review is running for this client and may be using this document. "
                            "Delete it when the review finishes.")
    try:
        raw = client_files.read_bytes(_folder(username) / item)
    except FileNotFoundError:
        raise gone from None
    # Outside cache_lock: draft_versions.save takes its own lock, then cache_lock.
    try:
        # By contents too: a draft may have been moved to another folder in Drive.
        drafts = draft_versions.CATEGORY
        draft_versions.forget(username, d["filename"] if d["category"] == drafts else "", raw,
                              {i["filename"] for i in items(username) if i["category"] == drafts and i["id"] != item})
        doc_index.forget(username, d["category"], d["filename"])
        doc_review.forget(username, d["category"], d["filename"])
    except (draft_versions.DraftError, doc_index.IndexUnreadable):
        raise RecoveryError("This client's saved document text can't be read, so nothing was deleted. "
                            "The document is still in Recently removed.") from None
    with drive_store.cache_lock:
        if not _details(username, item):
            raise gone
        (_folder(username) / item).unlink()
        (_folder(username) / f"{item}.json").unlink(missing_ok=True)
    return {"category": d["category"], "filename": d["filename"]}
