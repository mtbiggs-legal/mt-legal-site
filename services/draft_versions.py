"""services/draft_versions.py — which saved draft is a revision of which.

Every revision the assistant saves is its own Word file in the client's
attorney-only Drafts folder; earlier versions are never changed. This records
the chain and each version's text (encrypted, outside the documents folders:
CLIENT_FILES_DIR/<username>/.private/drafts.json).

A revision must name the exact file it was written from: token() is the
document plus a fingerprint of its contents. If the attorney has since edited
that file in Word, or a later version exists, the save is refused, so nobody's
edits are silently dropped.
"""

import hashlib
import re
import threading
from datetime import datetime
from pathlib import Path

import shared
from services import storage

CATEGORY = "Drafts"
_lock = threading.RLock()


class DraftError(ValueError):
    pass


def _path(username: str) -> Path:
    return shared.CLIENT_FILES_DIR / username / ".private" / "drafts.json"


def _load(username: str) -> list:
    path = _path(username)
    if not path.exists():
        return []
    rows = storage.read_encrypted_json(path)
    if not isinstance(rows, list):
        raise DraftError("The draft history for this client can't be read, so nothing was changed.")
    return rows


def _sha(path: Path) -> str:
    from services import client_files
    return hashlib.sha256(client_files.read_bytes(path)).hexdigest()


def token(filename: str, sha: str) -> str:
    return f"{CATEGORY}/{filename}@{sha[:16]}"


def _folder(username: str) -> Path:
    return shared.CLIENT_FILES_DIR / username / "documents" / CATEGORY


def _find(rows: list, filename: str, sha: str):
    """The record for a file: by name, or by contents if it was renamed or restored."""
    row = next((r for r in rows if r["filename"] == filename), None)
    if row is None:
        row = next((r for r in reversed(rows) if r["sha"] == sha), None)
        if row:
            row["filename"] = filename
    return row


def _chain(username: str, rows: list, row: dict) -> list:
    """The versions of this draft still in the Drafts folder, oldest first."""
    return sorted((r for r in rows if r["group"] == row["group"] and r["filename"]
                   and (_folder(username) / r["filename"]).is_file()), key=lambda r: r["version"])


def _extract(path: Path) -> str:
    """Text from the Word file itself, without the ")" column of a caption table."""
    from services import doc_index
    lines = "\n".join(doc_index.extract_pages(path)).split("\n")
    return "\n".join(l for l in lines if l.strip() != ")").strip()


def read(username: str, path: Path) -> dict:
    """A draft's current text, the token a revision of it needs, and its versions."""
    with _lock:
        rows, sha = _load(username), _sha(path)
        row = _find(rows, path.name, sha)
        same = bool(row) and row["sha"] == sha
        return {"text": row["text"] if same and row["text"] else _extract(path),
                "revision_of": token(path.name, sha),
                "version": row["version"] if row else 1,
                "edited_in_word": bool(row) and not same,
                "versions": [{"version": r["version"], "document": f"{CATEGORY}/{r['filename']}",
                              "saved": r["at"]} for r in (_chain(username, rows, row) if row else [])]}


def forget(username: str, filename: str, payload: bytes, removed: set = frozenset()) -> None:
    """Erase the kept text of a permanently deleted draft, and of any draft whose
    file is in neither Drafts nor `removed` (names in Recently removed): it may be
    this document, edited and moved. The version number and name stay, so later
    versions keep their place."""
    sha = hashlib.sha256(payload).hexdigest()
    with _lock:
        rows = _load(username)
        hits = [r for r in rows if r["text"] and (
            r["sha"] == sha or r["filename"] == filename
            or not (r["filename"] in removed or (_folder(username) / r["filename"]).is_file()))]
        for r in hits:
            r["text"] = ""                       # a copy still on file is read from the file
        if hits:
            storage.write_encrypted_json(_path(username), rows)


def save(username: str, stem: str, payload: bytes, text: str, revision_of: str = "") -> dict:
    """Save a new draft, or the next version of an existing one. `stem` is the
    file name without its version, date or extension."""
    from services import client_files
    with _lock:
        rows = _load(username)
        version, group, changed = 1, "", []
        if revision_of:
            m = re.fullmatch(rf"{CATEGORY}/([^/\\]+)@([0-9a-f]{{16}})", revision_of.strip())
            parent = _folder(username) / m[1] if m else None
            if not parent or not parent.is_file():
                raise DraftError("revision_of doesn't match a draft in this client's file. Use read_draft first.")
            sha = _sha(parent)
            if sha[:16] != m[2]:
                raise DraftError("That draft was edited after you read it. Use read_draft again and apply the "
                                 "change to the current text.")
            row = _find(rows, parent.name, sha)
            if row is None:                      # a draft from before versions were kept
                row = {"group": parent.name + ":" + sha[:16], "version": 1, "filename": parent.name, "sha": sha,
                       "text": _extract(parent), "at": datetime.fromtimestamp(
                           parent.stat().st_mtime).strftime("%Y-%m-%dT%H:%M:%S")}
                changed.append(row)
            tip = (_chain(username, rows + changed, row) or [row])[-1]
            if tip["filename"] != parent.name:
                raise DraftError(f"There is a newer version: {CATEGORY}/{tip['filename']}. Use read_draft on it and "
                                 "pass its revision_of (you may still go back to an earlier version's wording).")
            group = row["group"]
            version = 1 + max(r["version"] for r in rows + changed if r["group"] == group)
        folder = client_files.folder(username, CATEGORY)
        base = f"DRAFT_{stem}{f'_v{version}' if version > 1 else ''}_{datetime.now():%Y%m%d}"
        taken = {r["filename"] for r in rows}
        name, n = f"{base}.docx", 2
        # Never a removed draft's name: restoring it must not confuse the two.
        while name in taken or (folder / name).exists():
            name, n = f"{base}_{n}.docx", n + 1
        client_files.write_path(folder / name, payload)
        sha = hashlib.sha256(payload).hexdigest()
        rows += changed
        rows.append({"group": group or f"{name}:{sha[:16]}", "version": version, "filename": name, "sha": sha,
                     "text": text, "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})
        _path(username).parent.mkdir(parents=True, exist_ok=True)
        storage.write_encrypted_json(_path(username), rows)
        return {"filename": name, "version": version, "revision_of": token(name, sha)}
