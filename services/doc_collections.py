"""services/doc_collections.py — the attorney's private groups of a client's documents.

A collection ("Trial exhibits") is a name and a list of Category/filename. The files stay
where they are and who can see them doesn't change. Encrypted, attorney-only, in
CLIENT_FILES_DIR/<username>/.private/collections.json. An empty collection goes away.
"""

import threading

import shared
from services import storage

MAX_COLLECTIONS = 40
MAX_FILES = 500
MAX_NAME = 60
_lock = threading.Lock()


class CollectionError(ValueError):
    pass


def _path(username: str):
    return shared.CLIENT_FILES_DIR / username / ".private" / "collections.json"


def _load(username: str) -> dict:
    data = storage.read_encrypted_json(_path(username), {})
    return data if isinstance(data, dict) else {}


def _on_file(username: str, ref: str) -> bool:
    category, _, name = ref.partition("/")
    return category in shared.DOCS_CATEGORIES and "/" not in name and "\\" not in name and not name.startswith(".") \
        and (shared.CLIENT_FILES_DIR / username / "documents" / category / name).is_file()


def listing(username: str) -> dict:
    """{name: [Category/filename]}, without files that have since been removed."""
    out = {name: [r for r in refs if _on_file(username, r)] for name, refs in _load(username).items()}
    return {n: refs for n, refs in sorted(out.items(), key=lambda x: x[0].lower()) if refs}


def clean_name(username: str, name) -> str:
    """The name, spelled as an existing collection already spells it."""
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in str(name or "")).split())
    if not name or len(name) > MAX_NAME:
        raise CollectionError(f"Give the collection a name of up to {MAX_NAME} characters.")
    return next((n for n in _load(username) if n.lower() == name.lower()), name)


def change(username: str, name: str, add=(), remove=()) -> list:
    """Add documents to a collection (made if new) or take them out. Returns what it holds."""
    for ref in add:
        if not _on_file(username, ref):
            raise CollectionError("That document isn't in the client's file.")
    with _lock:
        name, data = clean_name(username, name), _load(username)
        if name not in data and not add:
            raise CollectionError("There's no collection with that name.")
        if name not in data and len(data) >= MAX_COLLECTIONS:
            raise CollectionError("This client has too many collections.")
        refs = [r for r in dict.fromkeys([*data.get(name, []), *add]) if r not in set(remove)]
        if len(refs) > MAX_FILES:
            raise CollectionError(f"A collection holds at most {MAX_FILES} documents.")
        data[name] = refs
        path = _path(username)
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.write_encrypted_json(path, {n: r for n, r in data.items() if r})
    return refs
