"""services/jobs.py — daily background jobs that survive restarts.

Each job runs once a day, on the first check at or after its hour (server time,
which is Nashville time on Render via TZ). What finished is written to
FIRM_SETTINGS_DIR/jobs.json, so a restart or redeploy doesn't lose track: a job
missed while the server was down runs as soon as it's back, and a job cut off
mid-run (the process died) runs again. A failing job is retried on later checks,
at most MAX_TRIES a day.

The state file holds only job names, times and counts, never client details.
JOBS_AUTO=0 turns every job off.
"""

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

import shared
from services import storage

log = logging.getLogger(__name__)

TICK_SECONDS = 300
MAX_TRIES = 3
STUCK_SECONDS = 3 * 3600      # a "running" mark older than this was left by a dead process


@dataclass
class Job:
    name: str
    title: str
    hour: Callable[[], int]           # read at call time (settings, tests)
    run: Callable[[], dict]
    minute: int = 0


def _review():
    from services import doc_review
    return doc_review.run_nightly()


def _summary():
    from services import briefing
    return briefing.send()


def _court_dates():
    from services import court_settings
    return court_settings.catch_up_calendar()


def _court_reminders():
    from services import court_reminders
    return court_reminders.send_due()


def _morning():
    from services import alley
    return alley.morning()


JOBS = [
    Job("morning_brief", "Alley morning briefing", lambda: 6, _morning, 30),
    Job("court_reminders", "Court date reminders to clients", lambda: 9, _court_reminders),
    Job("court_dates", "Court dates to Google Calendar", lambda: 6, _court_dates),
    Job("overnight_review", "Overnight document review", lambda: shared.DOC_REVIEW_HOUR, _review),
    Job("daily_summary", "End-of-day summary email", lambda: shared.DAILY_SUMMARY_HOUR, _summary),
]

_lock = threading.Lock()
_running: set = set()
_thread = None


def _path():
    return shared.FIRM_SETTINGS_DIR / "jobs.json"


def load_state() -> dict:
    data = storage.read_json(_path(), {}) or {}
    return data if isinstance(data, dict) else {}


def _update(name: str, **fields) -> None:
    with _lock:
        state = load_state()
        state.setdefault(name, {}).update(fields)
        storage.write_json(_path(), state)


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%S")


def due(job: Job, now: datetime, state: dict) -> bool:
    hour = int(job.hour())
    if not (0 <= hour <= 23) or (now.hour,now.minute) < (hour,job.minute):
        return False
    # A late deployment must not send a stale morning email.
    if job.name == "morning_brief" and now.hour >= 12:
        return False
    s = state.get(job.name) or {}
    today = now.date().isoformat()
    if s.get("last_date") == today:
        return False
    if s.get("fail_date") == today and int(s.get("fails_today") or 0) >= MAX_TRIES:
        return False
    if s.get("running_since"):
        try:
            age = (now - datetime.fromisoformat(s["running_since"])).total_seconds()
        except ValueError:
            age = STUCK_SECONDS
        if age < STUCK_SECONDS and job.name in _running:
            return False
    return True


def run_job(job: Job, now: datetime | None = None) -> dict:
    """Run one job now and record the outcome. Never raises."""
    now = now or datetime.now()
    with _lock:
        if job.name in _running:
            return {"skipped": "already running"}
        _running.add(job.name)
    _update(job.name, running_since=_stamp(now))
    started = time.monotonic()
    try:
        result = job.run() or {}
        _update(job.name, last_date=now.date().isoformat(), last_finished=_stamp(datetime.now()),
                last_result=result, running_since="", last_error="",
                seconds=round(time.monotonic() - started, 1))
        log.info("Job %s finished: %s", job.name, result)
        return result
    except Exception as exc:
        s = load_state().get(job.name) or {}
        today = now.date().isoformat()
        fails = (int(s.get("fails_today") or 0) if s.get("fail_date") == today else 0) + 1
        _update(job.name, running_since="", fail_date=today, fails_today=fails,
                last_error=f"{type(exc).__name__} at {_stamp(datetime.now())}")
        log.exception("Job %s failed (try %d of %d today)", job.name, fails, MAX_TRIES)
        return {"error": type(exc).__name__}
    finally:
        with _lock:
            _running.discard(job.name)


def tick(now: datetime | None = None) -> None:
    """Run every job that is due, one after another. Never raises."""
    if not shared.JOBS_AUTO:
        return
    from zoneinfo import ZoneInfo
    morning_now = now or datetime.now(ZoneInfo("America/Chicago")).replace(tzinfo=None)
    now = now or datetime.now()
    for job in JOBS:
        try:
            clock = morning_now if job.name == "morning_brief" else now
            if due(job, clock, load_state()):
                run_job(job, clock)
        except Exception:
            log.exception("Job check failed for %s", job.name)


def status() -> list:
    state = load_state()
    out = []
    for job in JOBS:
        s = state.get(job.name) or {}
        hour = int(job.hour())
        out.append({"name": job.name, "title": job.title,
                    "minute": job.minute, "hour": hour if 0 <= hour <= 23 else None,
                    "last_date": s.get("last_date", ""), "last_finished": s.get("last_finished", ""),
                    "last_result": s.get("last_result") or {}, "last_error": s.get("last_error", ""),
                    "running": job.name in _running})
    return out


def find(name: str):
    return next((j for j in JOBS if j.name == name), None)


def start() -> None:
    """Start the job thread once per process (app.start_background_jobs)."""
    global _thread

    def loop():
        time.sleep(30)                 # let startup finish first
        while True:
            tick()
            time.sleep(TICK_SECONDS)
    if _thread is None:
        _thread = threading.Thread(target=loop, daemon=True, name="daily-jobs")
        _thread.start()
