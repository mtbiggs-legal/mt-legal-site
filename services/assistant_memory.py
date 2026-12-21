"""services/assistant_memory.py — what the portal assistant remembers.

Three kinds of memory, all encrypted with DATA_ENCRYPTION_KEY:

- Saved chats: each conversation is written to disk after every turn
  (FIRM_SETTINGS_DIR/assistant-chats/<id>.json), so a restart or redeploy
  doesn't lose it and the attorney can reopen recent chats. Kept CHAT_KEEP_DAYS,
  at most MAX_CHATS per attorney.
- Client facts: short notes the attorney asked the assistant to remember about
  one client ("prosecutor is ADA Smith", "client prefers texts after 5pm"),
  stored beside the private task list (CLIENT_FILES_DIR/<u>/.private/memory.json),
  so they never reach the client portal, document listings, exports or Drive.
- Preferences: each attorney's own standing instructions ("sign letters 'Best
  regards'", "use Tue Nov 10 style dates"), added to that attorney's
  assistant instructions only (FIRM_SETTINGS_DIR/assistant-preferences/<hash>.json).

Facts and preferences are only written after the attorney confirms them in the
chat (they are action tools), so text inside a document can't plant one.
"""

import hashlib
import re
import secrets
import threading
import time
from datetime import datetime

import shared
from services import storage

CHAT_KEEP_DAYS = 30
MAX_CHATS = 50              # per attorney
MAX_FACTS = 100             # per client
MAX_PREFERENCES = 40
MAX_TEXT = 500

_lock = threading.Lock()
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class MemoryError_(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _clean(text: str, what: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        raise MemoryError_(f"Say what the {what} is.")
    if len(text) > MAX_TEXT:
        raise MemoryError_(f"Keep a {what} under {MAX_TEXT} characters.")
    return text


# ── Saved chats ──────────────────────────────────────────────────────────────

def _chats_dir():
    return shared.FIRM_SETTINGS_DIR / "assistant-chats"


def _chat_path(cid: str):
    if not _ID.match(cid or ""):
        return None
    return _chats_dir() / f"{cid}.json"


def save_chat(conv: dict) -> None:
    """Write a conversation (without its lock) to disk."""
    path = _chat_path(conv.get("id", ""))
    if path is None or not conv.get("messages"):
        return
    data = {k: conv.get(k) for k in ("id", "attorney", "messages", "pending", "updated", "created", "title")}
    data["hidden"] = sorted(conv.get("hidden") or [])
    storage.write_encrypted_json(path, data)


def load_chat(cid: str, attorney: str):
    """A saved conversation for this attorney, or None."""
    path = _chat_path(cid)
    if path is None:
        return None
    data = storage.read_encrypted_json(path, None)
    if not isinstance(data, dict) or data.get("attorney") != attorney:
        return None
    if time.time() - float(data.get("updated") or 0) > CHAT_KEEP_DAYS * 86400:
        return None
    data["hidden"] = set(data.get("hidden") or [])
    data["lock"] = threading.Lock()
    return data


def delete_chat(cid: str) -> None:
    path = _chat_path(cid)
    if path is not None and path.exists():
        path.unlink()


def list_chats(attorney: str) -> list:
    """This attorney's saved chats, newest first, pruning old and excess ones."""
    folder = _chats_dir()
    if not folder.exists():
        return []
    rows, cutoff = [], time.time() - CHAT_KEEP_DAYS * 86400
    for path in folder.glob("*.json"):
        data = storage.read_encrypted_json(path, None)
        if not isinstance(data, dict):
            continue
        if float(data.get("updated") or 0) < cutoff:
            path.unlink(missing_ok=True)
            continue
        if data.get("attorney") == attorney:
            rows.append({"id": data.get("id"), "title": data.get("title") or "Chat",
                         "updated": float(data.get("updated") or 0)})
    rows.sort(key=lambda r: r["updated"], reverse=True)
    for extra in rows[MAX_CHATS:]:
        delete_chat(extra["id"])
    return rows[:MAX_CHATS]


def title_from(text: str) -> str:
    text = " ".join((text or "").split())
    return text[:60] + ("…" if len(text) > 60 else "")


# ── Client facts ─────────────────────────────────────────────────────────────

def _facts_path(username: str):
    return shared.CLIENT_FILES_DIR / username / ".private" / "memory.json"


def facts(username: str) -> list:
    data = storage.read_encrypted_json(_facts_path(username), [])
    return data if isinstance(data, list) else []


def add_fact(username: str, text: str, by: str = "") -> dict:
    fact = {"id": secrets.token_hex(4), "fact": _clean(text, "fact"), "created": _now(), "by": by}
    with _lock:
        items = facts(username)
        if len(items) >= MAX_FACTS:
            raise MemoryError_("This client has too many remembered facts; forget some first.")
        items.append(fact)
        storage.write_encrypted_json(_facts_path(username), items)
    return fact


def forget_fact(username: str, fact_id: str) -> dict:
    with _lock:
        items = facts(username)
        hit = next((f for f in items if f.get("id") == fact_id), None)
        if not hit:
            raise MemoryError_("No remembered fact with that id.")
        storage.write_encrypted_json(_facts_path(username), [f for f in items if f is not hit])
    return hit


# ── Each attorney's preferences ──────────────────────────────────────────────

def _prefs_path(attorney: str):
    if not attorney:
        raise MemoryError_("No attorney for these preferences.")
    key = hashlib.sha256(attorney.encode("utf-8")).hexdigest()[:24]
    return shared.FIRM_SETTINGS_DIR / "assistant-preferences" / f"{key}.json"


def preferences(attorney: str) -> list:
    data = storage.read_encrypted_json(_prefs_path(attorney), [])
    return [p for p in data if p.get("by") == attorney] if isinstance(data, list) else []


def add_preference(attorney: str, text: str) -> dict:
    pref = {"id": secrets.token_hex(4), "preference": _clean(text, "preference"), "created": _now(),
            "by": attorney}
    with _lock:
        items = preferences(attorney)
        if len(items) >= MAX_PREFERENCES:
            raise MemoryError_("Too many saved preferences; forget some first.")
        items.append(pref)
        storage.write_encrypted_json(_prefs_path(attorney), items)
    return pref


def forget_preference(attorney: str, pref_id: str) -> dict:
    with _lock:
        items = preferences(attorney)
        hit = next((p for p in items if p.get("id") == pref_id), None)
        if not hit:
            raise MemoryError_("No saved preference with that id.")
        storage.write_encrypted_json(_prefs_path(attorney), [p for p in items if p is not hit])
    return hit


def preferences_block(attorney: str) -> str:
    """This attorney's saved preferences, for the end of their system prompt."""
    items = preferences(attorney) if attorney else []
    if not items:
        return ""
    lines = "\n".join(f"- [{p['id']}] {p['preference']}" for p in items)
    return ("\n\nThe attorney's saved preferences (they confirmed each one; follow them unless a "
            "message says otherwise, and use the id with forget_preference):\n" + lines)
