"""services/case_tasks.py — the attorney's private task list for each client.

Tasks are the attorney's own to-do items ("get the body cam", "call the DA
Friday"). They are stored encrypted outside the client record and outside the
documents folders (CLIENT_FILES_DIR/<username>/.private/tasks.json), so they
never reach the client portal, document listings, exports or Google Drive.
"""

import secrets
import threading
from datetime import date, datetime

import shared
from services import storage

MAX_TASKS = 200
MAX_TEXT = 500
_lock = threading.Lock()


class TaskError(ValueError):
    pass


def _path(username: str):
    return shared.CLIENT_FILES_DIR / username / ".private" / "tasks.json"


def _load(username: str) -> list:
    data = storage.read_encrypted_json(_path(username), [])
    return data if isinstance(data, list) else []


def _save(username: str, tasks: list) -> None:
    path = _path(username)
    path.parent.mkdir(parents=True, exist_ok=True)
    storage.write_encrypted_json(path, tasks)


def _due(value) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise TaskError("due must be a date like 2026-12-31.") from None


def list_tasks(username: str, include_done: bool = False) -> list:
    tasks = _load(username)
    tasks = tasks if include_done else [t for t in tasks if not t.get("done")]
    return sorted(tasks, key=lambda t: (t.get("done", False), t.get("due") or "9999", t.get("created", "")))


def add(username: str, text: str, due: str = "", by: str = "") -> dict:
    text = " ".join((text or "").split())
    if not text:
        raise TaskError("Say what the task is.")
    if len(text) > MAX_TEXT:
        raise TaskError(f"Keep a task under {MAX_TEXT} characters.")
    task = {"id": secrets.token_hex(4), "text": text, "due": _due(due), "done": False,
            "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "by": by}
    with _lock:
        tasks = _load(username)
        if sum(not t.get("done") for t in tasks) >= MAX_TASKS:
            raise TaskError("This client has too many open tasks; complete some first.")
        tasks.append(task)
        _save(username, tasks)
    return task


def complete(username: str, task_id: str, done: bool = True) -> dict:
    with _lock:
        tasks = _load(username)
        task = next((t for t in tasks if t.get("id") == task_id), None)
        if not task:
            raise TaskError("No task with that id.")
        task["done"] = bool(done)
        task["done_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S") if done else ""
        _save(username, tasks)
    return task


def due_soon(username: str, days: int = 7) -> list:
    """Open tasks due within `days` (or overdue)."""
    today = date.today()
    out = []
    for t in list_tasks(username):
        if t.get("due"):
            left = (date.fromisoformat(t["due"]) - today).days
            if left <= days:
                out.append({**t, "days_left": left})
    return out
