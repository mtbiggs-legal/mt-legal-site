"""services/trusted_devices.py — the devices allowed to reach the hosted attorney side.

On the hosted portal (app kind "portal") the attorney sign-in and every
attorney page answer only a browser that carries a trusted-device cookie;
anyone else gets a 404, as if those pages didn't exist. Password and
authenticator code still apply on top. The local app (kind "all") is not
locked.

A device is added with a single-use link that expires after 30 minutes,
made from the portal on a device that is already trusted. The very first
device uses ATTORNEY_DEVICE_SETUP_CODE from the host's settings instead:
/device/enroll/<that code>. The setup code works only while no device is
trusted, so it adds exactly one; remove the setting afterwards. (If every
device is removed, the setup code works again: that is the recovery path.)

Only SHA-256 digests of the cookie secrets and link codes are stored
(FIRM_SETTINGS_DIR/trusted-devices.json), so a copy of the file can't be
used to get in. Removing a device stops its cookie working at once.
"""

import hashlib
import hmac
import secrets
import threading
from datetime import datetime, timedelta

import shared
from services import storage

COOKIE = "mtl_device"
COOKIE_DAYS = 400
LINK_TTL = timedelta(minutes=30)
MIN_SETUP_CODE = 20
LAST_SEEN_EVERY = timedelta(hours=1)
MAX_DEVICES = 20

_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now()


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _parse(s: str):
    # fromisoformat, not strptime: it never imports anything at call time, so
    # it can't block while this module's lock is held.
    try:
        return datetime.fromisoformat(s or "")
    except ValueError:
        return None


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _path():
    return shared.FIRM_SETTINGS_DIR / "trusted-devices.json"


def _load() -> dict:
    data = storage.read_json(_path(), {}) or {}
    data.setdefault("devices", [])
    data.setdefault("links", [])
    return data


def _save(data: dict) -> None:
    storage.write_json(_path(), data)


def lock_active(app_kind: str) -> bool:
    """On for the hosted portal, and for any production server however it was
    started (gunicorn app:app serves the combined app). Only the local app,
    which is never production, is left unlocked."""
    return bool(shared.ATTORNEY_DEVICE_LOCK) and (app_kind == "portal" or bool(shared.IS_PRODUCTION))


# ── Checking a browser ───────────────────────────────────────────────────────

def is_trusted(cookie: str) -> bool:
    """True if `cookie` is a current trusted-device cookie."""
    dev_id, _, secret = (cookie or "").partition(".")
    if not dev_id or not secret:
        return False
    with _lock:
        data = _load()
        dev = next((d for d in data["devices"] if d.get("id") == dev_id), None)
        if not dev or not hmac.compare_digest(dev.get("digest", ""), _digest(secret)):
            return False
        seen = _parse(dev.get("last_seen", ""))
        if not seen or _now() - seen > LAST_SEEN_EVERY:
            dev["last_seen"] = _ts(_now())
            _save(data)
    return True


# ── Adding a device ──────────────────────────────────────────────────────────

def new_link(created_by: str) -> tuple:
    """A single-use enrollment code and when it expires."""
    code = secrets.token_urlsafe(24)
    expires = _now() + LINK_TTL
    with _lock:
        data = _load()
        data["links"] = [l for l in data["links"] if (_parse(l.get("expires", "")) or _now()) > _now()]
        data["links"].append({"digest": _digest(code), "expires": _ts(expires), "by": created_by})
        _save(data)
    return code, _ts(expires)


def _is_setup_code(code: str, data: dict) -> bool:
    """The settings' setup code, accepted only while no device is trusted."""
    setup = shared.ATTORNEY_DEVICE_SETUP_CODE or ""
    return (not data["devices"] and len(setup) >= MIN_SETUP_CODE
            and hmac.compare_digest((code or "").encode(), setup.encode()))


def code_valid(code: str) -> bool:
    """True for an unexpired, unused link code, or the setup code (first device only)."""
    if not code:
        return False
    with _lock:
        data = _load()
    if _is_setup_code(code, data):
        return True
    return any(hmac.compare_digest(l.get("digest", ""), _digest(code))
               and (_parse(l.get("expires", "")) or _now()) > _now() for l in data["links"])


def enroll(code: str, name: str, ip: str = ""):
    """Use up `code` and register a device. Returns the cookie value, or None."""
    name = " ".join((name or "").split())[:60] or "Unnamed device"
    with _lock:
        data = _load()
        via_setup = _is_setup_code(code, data)
        if not via_setup:
            match = next((l for l in data["links"]
                          if hmac.compare_digest(l.get("digest", ""), _digest(code or ""))
                          and (_parse(l.get("expires", "")) or _now()) > _now()), None)
            if not match:
                return None
            data["links"].remove(match)                      # single use
        if len(data["devices"]) >= MAX_DEVICES:
            return None
        dev_id, secret = secrets.token_hex(6), secrets.token_urlsafe(32)
        data["devices"].append({"id": dev_id, "name": name, "digest": _digest(secret),
                                "added": _ts(_now()), "last_seen": _ts(_now()),
                                "added_ip": ip, "via": "setup code" if via_setup else "link"})
        _save(data)
    return f"{dev_id}.{secret}"


# ── Recovery ─────────────────────────────────────────────────────────────────

def apply_reset_setting() -> bool:
    """If ATTORNEY_DEVICE_RESET holds a value not used before, remove every
    trusted device and pending link (once per value: a reset value left in the
    settings does nothing on later starts). Returns True if it reset."""
    value = shared.ATTORNEY_DEVICE_RESET or ""
    if not value:
        return False
    with _lock:
        data = _load()
        if data.get("reset_done") == _digest(value):
            return False
        data.update(devices=[], links=[], reset_done=_digest(value))
        _save(data)
    return True


# ── Listing and removing ─────────────────────────────────────────────────────

def list_devices(current_cookie: str = "") -> list:
    current = (current_cookie or "").partition(".")[0]
    with _lock:
        data = _load()
    return [{"id": d["id"], "name": d.get("name", ""), "added": d.get("added", ""),
             "last_seen": d.get("last_seen", ""), "via": d.get("via", ""),
             "this_device": d["id"] == current} for d in data["devices"]]


def remove(dev_id: str) -> bool:
    with _lock:
        data = _load()
        before = len(data["devices"])
        data["devices"] = [d for d in data["devices"] if d.get("id") != dev_id]
        if len(data["devices"]) == before:
            return False
        _save(data)
    return True
