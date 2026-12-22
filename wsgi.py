"""wsgi.py — production entry point: gunicorn wsgi:application

Serves the public site on every host, and the portals on PORTAL_URL's host
(for example portal.midtennlegal.com), from one process on one data disk.
Each is a separate Flask app (app.create_app) with its own routes and its own
session cookie: nothing from the portal is registered on the public site.
Without PORTAL_URL only the public site is served.

Render adds --preload to gunicorn (GUNICORN_CMD_ARGS): this file is loaded once
in a parent process, which is then copied (forked) to make the one that serves
pages. Nothing here may start a thread while loading: a lock held by a thread at
the moment of the copy stays locked in the copy forever, and the site freezes.
Background jobs start with the serving process's first request instead.
"""

import faulthandler
import logging
import os
import threading
from urllib.parse import urlsplit

# Tell app.py (while it is first imported) not to do its own `gunicorn app:app`
# startup; this file does it below.
os.environ["MTL_WSGI"] = "1"
try:
    import app as app_module  # noqa: E402
finally:
    os.environ.pop("MTL_WSGI", None)
import shared  # noqa: E402

public_app = app_module.create_app("public")
portal_app = app_module.create_app("portal") if shared.PORTAL_URL else None
PORTAL_HOST = (urlsplit(shared.PORTAL_URL).hostname or "").lower() if shared.PORTAL_URL else ""


log = logging.getLogger(__name__)
_jobs_guard = threading.Lock()
_jobs_pid = None          # the process whose background jobs have been started


def _start_jobs() -> None:
    """Start this process's background jobs, once. The hosting health check
    calls the site every few seconds, so this runs right after a restart."""
    global _jobs_pid
    with _jobs_guard:
        if _jobs_pid == os.getpid():
            return
        _jobs_pid = os.getpid()
        try:
            # If gunicorn ever stops a frozen worker, log where each thread was
            # waiting (code locations only). Works even when Python itself is stuck.
            faulthandler.enable()
        except Exception:
            log.warning("Freeze reports are off: no log to write them to")
        try:
            # With the portal on, the Inbox reviewer and Firm Admin reminders run
            # here too (the attorney side is hosted, locked to trusted devices).
            app_module.start_background_jobs(public_app, include_local_only=portal_app is not None)
        except Exception:
            log.exception("Background jobs could not start")


def application(environ, start_response):
    if shared.IS_PRODUCTION and _jobs_pid != os.getpid():
        _start_jobs()
    # The Host header names the domain the request was sent to. Not
    # X-Forwarded-Host: a client can set that to anything.
    host = environ.get("HTTP_HOST") or ""
    host = host.split(",")[0].strip().split(":")[0].lower()
    target = portal_app if portal_app is not None and host == PORTAL_HOST else public_app
    return target(environ, start_response)


if shared.IS_PRODUCTION:
    app_module.prepare_for_serving()
    from services import db  # noqa: E402
    db.close_all()            # a database connection must not be carried into the copy
