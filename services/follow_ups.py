"""services/follow_ups.py — emails the attorney is waiting to hear back on.

Each item is a person, what it is about and the day to check on it, encrypted in
FIRM_SETTINGS_DIR/follow-ups/<attorney>.json. They show in the daily summary from the
day before they are due until they are closed. Nothing is ever sent to the person.
"""

import hashlib
import logging
import secrets
import threading
import time
from datetime import date, datetime

import shared
from services import storage

log = logging.getLogger(__name__)

MAX_OPEN = 200
KEEP_DONE = 50
_lock = threading.Lock()


class FollowUpError(ValueError):
    pass


def _path(attorney: str):
    return shared.FIRM_SETTINGS_DIR / "follow-ups" / (hashlib.sha256(attorney.encode()).hexdigest()[:32] + ".json")


def _load(attorney: str) -> list:
    data = storage.read_encrypted_json(_path(attorney), [])
    return data if isinstance(data, list) else []


def _save(attorney: str, items: list) -> None:
    done = [i for i in items if i.get("done")][-KEEP_DONE:]
    path = _path(attorney)
    path.parent.mkdir(parents=True, exist_ok=True)
    storage.write_encrypted_json(path, [i for i in items if not i.get("done")] + done)


def clean_day(value) -> str:
    try:
        day = date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise FollowUpError("due must be a date like 2026-12-31.") from None
    if day < date.today():
        raise FollowUpError("That follow-up date has passed.")
    return day.isoformat()


def add(attorney: str, who: str, about: str, due: str, email: str = "", client: str = "") -> dict:
    item = {"id": secrets.token_hex(4), "who": who, "about": about, "due": clean_day(due), "email": email.lower(),
            "client": client, "created": time.time(), "done": False}
    with _lock:
        items = _load(attorney)
        if sum(not i.get("done") for i in items) >= MAX_OPEN:
            raise FollowUpError("There are too many open follow-ups. Close some first.")
        _save(attorney, items + [item])
    return item


def find(attorney: str, item_id: str) -> dict:
    item = next((i for i in _load(attorney) if i["id"] == item_id and not i.get("done")), None)
    if not item:
        raise FollowUpError("No open follow-up with that id.")
    return item


def update(attorney: str, item_id: str, due: str = "") -> dict:
    """Close a follow-up, or with `due` move it to that day."""
    due = clean_day(due) if due else ""
    with _lock:
        items = _load(attorney)
        item = next((i for i in items if i["id"] == item_id and not i.get("done")), None)
        if not item:
            raise FollowUpError("No open follow-up with that id.")
        if due:
            item["due"] = due
        else:
            item.update(done=True, done_at=datetime.now().strftime("%Y-%m-%dT%H:%M:%S"))
        _save(attorney, items)
    return item


def open_items(attorney: str, within: int | None = None) -> list:
    """Open follow-ups, soonest first; `within` keeps those due in that many days, or overdue."""
    today, out = date.today(), []
    for i in _load(attorney):
        left = (date.fromisoformat(i["due"]) - today).days
        if not i.get("done") and (within is None or left <= within):
            out.append({**i, "days_left": left})
    return sorted(out, key=lambda i: i["due"])


def mark_replies(items: list, limit: int = 25) -> list:
    """Note on each item whether mail from that address has come in since it was made:
    reply_came_in is True, False, or None when it couldn't be checked."""
    from services import gmail
    try:
        service = gmail.get_service() if shared.GMAIL_TOKEN_FILE.exists() and any(i["email"] for i in items) else None
    except Exception:
        service = None
    for n, i in enumerate(items):
        i["reply_came_in"] = None
        if service and i["email"] and n < limit:
            try:
                i["reply_came_in"] = bool(gmail.search_ids(service, f"from:({i['email']}) after:{int(i['created'])}", 1))
            except Exception as exc:
                log.warning("A follow-up's replies couldn't be checked: %s", type(exc).__name__)
                service = None
    return items
