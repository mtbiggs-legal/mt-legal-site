"""Stuck requests are logged once, with where they wait."""

import logging
import threading
import time

from services import watchdog


def test_stuck_request_is_logged_once(caplog):
    release = threading.Event()

    def handler():
        watchdog.start("GET", "/attorney-portal")
        release.wait(5)
        watchdog.finish()

    t = threading.Thread(target=handler)
    t.start()
    time.sleep(0.1)
    with caplog.at_level(logging.WARNING, logger="services.watchdog"):
        assert watchdog.check(time.monotonic() + watchdog.STUCK_SECONDS + 1) == \
            [("GET", "/attorney-portal", watchdog.STUCK_SECONDS + 1)]
        assert watchdog.check(time.monotonic() + 100) == []          # once only
    release.set()
    t.join()
    assert "Request stuck" in caplog.text and "release.wait" in caplog.text


def test_finished_requests_are_forgotten(client):
    client.get("/client-login")
    assert watchdog.check(time.monotonic() + 1000) == []


def test_route_pattern_not_raw_path_is_recorded(client, monkeypatch):
    seen = []
    monkeypatch.setattr(watchdog, "start", lambda method, path: seen.append(path))
    client.get("/client-portal/reset/c100.secret-token")
    assert seen == ["/client-portal/reset/<token>"]
