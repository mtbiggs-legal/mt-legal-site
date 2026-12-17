"""services/watchdog.py — log where a stuck request is waiting.

Every request is noted when it starts and forgotten when it ends. A
background thread checks every 5 seconds; a request still running after
STUCK_SECONDS is logged once, with its method, route pattern (never the raw path) and
the code location its thread is waiting at. Only code locations are logged,
never request data, so the log stays free of client information.
"""

import logging
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)

STUCK_SECONDS = 15
CHECK_EVERY = 5

_inflight: dict = {}          # thread id -> [start, method, path, reported]
_guard = threading.Lock()
_thread = None


def start(method: str, path: str) -> None:
    _ensure_thread()
    with _guard:
        _inflight[threading.get_ident()] = [time.monotonic(), method, path, False]


def finish() -> None:
    with _guard:
        _inflight.pop(threading.get_ident(), None)


def check(now: float | None = None) -> list:
    """Log and return [(method, path, seconds)] for newly stuck requests."""
    now = time.monotonic() if now is None else now
    found = []
    frames = sys._current_frames()
    with _guard:
        for tid, entry in _inflight.items():
            started, method, path, reported = entry
            if reported or now - started < STUCK_SECONDS:
                continue
            entry[3] = True
            found.append((tid, method, path, round(now - started)))
    for tid, method, path, secs in found:
        frame = frames.get(tid)
        stack = "".join(traceback.format_stack(frame)[-12:]) if frame else "(no stack)\n"
        log.warning("Request stuck %ss: %s %s — waiting at:\n%s", secs, method, path, stack)
    if found:
        _log_background_threads(frames, {tid for tid, *_ in found})
    return [(m, p, s) for _, m, p, s in found]


def _log_background_threads(frames: dict, skip: set) -> None:
    """Where each non-request thread is (a background job can hold the lock a
    stuck request waits on). Code locations only, as above."""
    with _guard:
        requests = set(_inflight)
    names = {t.ident: t.name for t in threading.enumerate()}
    for tid, frame in frames.items():
        if tid in skip or tid in requests or tid == threading.get_ident():
            continue
        name = names.get(tid, "?")
        if name.startswith(("MainThread", "request-watchdog", "ThreadPoolExecutor")):   # idle server threads
            continue
        stack = "".join(traceback.format_stack(frame)[-8:])
        log.warning("Thread %s at:\n%s", name, stack)


def _loop() -> None:
    while True:
        time.sleep(CHECK_EVERY)
        try:
            check()
        except Exception:
            log.exception("watchdog check failed")


def _ensure_thread() -> None:
    global _thread
    if _thread is not None:
        return
    with _guard:
        if _thread is None:
            _thread = threading.Thread(target=_loop, daemon=True, name="request-watchdog")
            _thread.start()
