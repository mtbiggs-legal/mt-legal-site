"""The hosted attorney side answers only trusted devices; the client side is unaffected."""

import pytest

import app as app_module
import shared
from services import trusted_devices

SETUP = "setup-code-long-enough-12345"


@pytest.fixture(scope="module")
def portal_app():
    a = app_module.create_app("portal")
    a.config.update(TESTING=True, CSRF_ENABLED=False, RATE_LIMITS_ENABLED=False)
    return a


@pytest.fixture
def portal(portal_app, patch_dirs, monkeypatch):
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_LOCK", True)
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_SETUP_CODE", SETUP)
    with portal_app.test_client() as c:
        yield c


def _as_attorney(c):
    with c.session_transaction() as s:
        s["username"], s["role"] = "Endocide", "attorney"


def _trust(c, code=SETUP, name="Office PC"):
    r = c.post(f"/device/enroll/{code}", data={"name": name})
    assert r.status_code == 302 and "/attorney-login" in r.headers["Location"]
    return r


def test_untrusted_browser_cannot_see_the_attorney_side(portal):
    assert portal.get("/attorney-login").status_code == 404
    assert portal.get("/attorney-login/verify").status_code == 404
    _as_attorney(portal)                                     # even with a stolen session
    assert portal.get("/portal/attorney/clients").status_code == 404
    assert portal.get("/attorney-portal").status_code == 404


def test_client_side_is_not_locked(portal):
    assert portal.get("/client-login").status_code == 200
    assert portal.get("/client-login/forgot").status_code == 200


def test_setup_code_trusts_a_device(portal):
    r = _trust(portal)
    assert "mtl_device=" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
    assert portal.get("/attorney-login").status_code == 200
    (dev,) = trusted_devices.list_devices()
    assert dev["name"] == "Office PC" and dev["via"] == "setup code"


def test_wrong_or_short_codes_fail(portal, monkeypatch):
    assert portal.get("/device/enroll/nope").status_code == 404
    assert portal.post("/device/enroll/nope", data={"name": "x"}).status_code == 404
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_SETUP_CODE", "short")
    assert portal.get("/device/enroll/short").status_code == 404


def test_link_from_a_trusted_device_adds_another_once(portal, patch_dirs):
    _trust(portal)
    _as_attorney(portal)
    link = portal.post("/portal/attorney/devices/link").get_json()["link"]
    code = link.rsplit("/", 1)[1]
    other = portal.application.test_client()
    assert other.get("/attorney-login").status_code == 404
    _trust(other, code, "iPhone")
    assert other.get("/attorney-login").status_code == 200
    third = portal.application.test_client()
    assert third.post(f"/device/enroll/{code}", data={"name": "x"}).status_code == 404   # used up
    assert {d["name"] for d in trusted_devices.list_devices()} == {"Office PC", "iPhone"}


def test_expired_link_fails(portal, monkeypatch):
    code, _ = trusted_devices.new_link("Endocide")
    from datetime import datetime, timedelta
    later = datetime.now() + timedelta(minutes=31)
    monkeypatch.setattr(trusted_devices, "_now", lambda: later)
    assert portal.get(f"/device/enroll/{code}").status_code == 404


def test_removing_a_device_locks_it_out(portal):
    _trust(portal)
    _as_attorney(portal)
    (dev,) = portal.get("/portal/attorney/devices").get_json()["devices"]
    assert dev["this_device"]
    assert portal.post("/portal/attorney/devices/remove", json={"id": dev["id"]}).get_json()["success"]
    assert portal.get("/attorney-login").status_code == 404


def test_stored_file_has_no_usable_secrets(portal):
    r = _trust(portal)
    cookie = r.headers["Set-Cookie"].split("mtl_device=", 1)[1].split(";", 1)[0]
    raw = (shared.FIRM_SETTINGS_DIR / "trusted-devices.json").read_text()
    assert cookie.split(".", 1)[1] not in raw and SETUP not in raw


def test_lock_can_be_turned_off(portal, monkeypatch):
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_LOCK", False)
    assert portal.get("/attorney-login").status_code == 200


def test_local_app_is_never_locked(client, monkeypatch):
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_LOCK", True)
    assert client.get("/attorney-login").status_code == 200


def test_setup_code_adds_only_the_first_device(portal, portal_app):
    _trust(portal)
    other = portal_app.test_client()
    assert other.get(f"/device/enroll/{SETUP}").status_code == 404
    assert other.post(f"/device/enroll/{SETUP}", data={"name": "x"}).status_code == 404
    assert len(trusted_devices.list_devices()) == 1


def test_guessing_is_rate_limited(portal, portal_app):
    from services import security
    portal_app.config["RATE_LIMITS_ENABLED"] = True
    try:
        codes = [portal.get(f"/device/enroll/guess{i}").status_code for i in range(10)]
        blocked = portal.get(f"/device/enroll/{SETUP}")          # right code, too many tries
    finally:
        portal_app.config["RATE_LIMITS_ENABLED"] = False
        security._rate_hits.clear()
    assert set(codes) == {404} and blocked.status_code == 404


def test_production_combined_app_is_locked_too(client, monkeypatch):
    # Render started with `gunicorn app:app` serves the combined app: still locked.
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_LOCK", True)
    monkeypatch.setattr(shared, "IS_PRODUCTION", True)
    assert client.get("/attorney-login").status_code == 404
    assert client.get("/client-login").status_code == 200


def test_reset_setting_clears_devices_once_per_value(portal, monkeypatch):
    _trust(portal)
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_RESET", "locked-out-1")
    assert trusted_devices.apply_reset_setting()
    assert trusted_devices.list_devices() == []
    assert portal.get("/attorney-login").status_code == 404           # old cookie no longer works
    _trust(portal)                                                     # setup code works again
    assert not trusted_devices.apply_reset_setting()                   # same value: no second reset
    assert len(trusted_devices.list_devices()) == 1
    monkeypatch.setattr(shared, "ATTORNEY_DEVICE_RESET", "")
    assert not trusted_devices.apply_reset_setting()


def test_dates_parse_without_strptime(monkeypatch):
    import datetime as dt_mod

    class NoStrptime(dt_mod.datetime):
        @classmethod
        def strptime(cls, *a, **kw):
            raise AssertionError("strptime used inside the device lock")
    monkeypatch.setattr(trusted_devices, "datetime", NoStrptime)
    assert trusted_devices._parse("2026-12-16T09:55:13").hour == 9
    assert trusted_devices._parse("") is None and trusted_devices._parse("garbage") is None


def test_strptime_helper_is_loaded_at_startup():
    import sys
    import app  # noqa: F401
    assert "_strptime" in sys.modules
