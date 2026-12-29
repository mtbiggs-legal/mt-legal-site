"""services/gcal.py — Google Calendar and Drive."""

import html
import json
from datetime import datetime, timedelta, timezone

import logging
import re
import threading
import time
import shared

log = logging.getLogger(__name__)

# Google Calendar / Drive libraries (optional).
# InstalledAppFlow is imported here only to prove google_auth_oauthlib is present —
# /calendar/authorize needs it, and GOOGLE_LIBS gates that route.
try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: F401
    from google.auth.transport.requests import Request as GoogleRequest
    from googleapiclient.discovery import build as google_build
    GOOGLE_LIBS = True
except ImportError:
    GOOGLE_LIBS = False


# ── Google Calendar / Drive helpers ───────────────────────────────────────────

# The token holds a refresh token for the firm's calendar and Drive, so it is
# stored encrypted with the data key. A plain token from before is still read
# and is encrypted the next time it is saved.

def save_token(token_json: str) -> None:
    from services import storage
    shared.TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    storage._atomic_write(shared.TOKEN_FILE, storage.encrypt_bytes(token_json.encode("utf-8")))


def load_token_info():
    """The stored token as a dict, or None."""
    from services import storage
    if not shared.TOKEN_FILE.exists():
        return None
    raw = shared.TOKEN_FILE.read_bytes()
    try:
        text = raw.decode("utf-8")
        if text.lstrip().startswith("{"):
            return json.loads(text)                       # plain token from before
    except (UnicodeDecodeError, ValueError):
        pass
    try:
        return json.loads(storage.decrypt_bytes(raw).decode("utf-8"))
    except Exception:
        return None


def oauth_client_config():
    """The OAuth client for the authorize flow: the web client from the
    environment, else credentials.json (local machine only), else None."""
    if shared.GOOGLE_CLIENT_ID and shared.GOOGLE_CLIENT_SECRET:
        return {"web": {"client_id": shared.GOOGLE_CLIENT_ID,
                        "client_secret": shared.GOOGLE_CLIENT_SECRET,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token"}}
    return None


def granted_scopes(info) -> list:
    """The scopes the stored token was actually granted. Asking a refresh for
    more than that fails, so a token from before a scope change keeps working
    (with what it has) until the attorney authorizes again."""
    scopes = (info or {}).get("scopes")
    if isinstance(scopes, str):
        scopes = scopes.split()
    return list(scopes) if scopes else list(shared.CALENDAR_SCOPES)


def _google_credentials(not_authorized_message: str):
    """Load stored Google credentials, refreshing them if they have expired.

    Raises ValueError with a user-facing message when the app has never been
    authorized (or the refresh token is gone and the user must re-consent).
    """
    if not GOOGLE_LIBS:
        raise ValueError("Google libraries not installed. Run: pip install -r requirements.txt")
    info = load_token_info()
    creds = Credentials.from_authorized_user_info(info, granted_scopes(info)) if info else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(_TimedGoogleRequest())
            save_token(creds.to_json())
        else:
            raise ValueError(not_authorized_message)
    return creds


# Every Google call gets a time limit. Without one a slow Google response
# holds a server thread indefinitely, and the public site shares those threads.
GOOGLE_TIMEOUT = 20


def _TimedGoogleRequest():
    """Google's token-renewal request, with the same time limit as API calls.
    Credentials.refresh() calls the request without a timeout, which lets a
    stalled renewal wait forever (and the dashboard with it)."""
    request = GoogleRequest()

    def call(*args, timeout=None, **kwargs):
        return request(*args, timeout=timeout or GOOGLE_TIMEOUT, **kwargs)
    return call


def build_service(name: str, version: str, creds):
    """A Google API client whose HTTP calls give up after GOOGLE_TIMEOUT seconds."""
    import google_auth_httplib2
    import httplib2
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=GOOGLE_TIMEOUT))
    return google_build(name, version, http=http, cache_discovery=False)


def get_drive_service():
    creds = _google_credentials(
        "Google Drive not authorized. "
        "Go to the Dashboard and click 'Authorize Google Calendar'."
    )
    return build_service("drive", "v3", creds)


def get_calendar_service():
    creds = _google_credentials(
        "Google Calendar not authorized. "
        "Go to the Dashboard and click 'Authorize Google Calendar'."
    )
    return build_service("calendar", "v3", creds)


def create_intake_doc(record, urgent_dates):
    from googleapiclient.http import MediaInMemoryUpload

    def row(label, val):
        if not val:
            return ""
        return (
            f"<tr><td style='padding:6px 12px;font-weight:bold;width:38%;"
            f"border-bottom:1px solid #eee'>{label}</td>"
            f"<td style='padding:6px 12px;border-bottom:1px solid #eee'>{val}</td></tr>"
        )

    urgent_html = ""
    if urgent_dates:
        items = "".join(
            f"<li><strong>{d['label']}:</strong> {d['date']} "
            f"({d['days_away']} day{'s' if d['days_away'] != 1 else ''} away)</li>"
            for d in urgent_dates
        )
        urgent_html = (
            f"<div style='background:#fde8e8;border:2px solid #c0392b;"
            f"padding:12px 16px;margin-bottom:16px;border-radius:4px'>"
            f"<strong style='color:#c0392b'>⚠ URGENT DEADLINES</strong>"
            f"<ul>{items}</ul></div>"
        )

    html = (
        f"<html><body style='font-family:Georgia,serif;max-width:800px;"
        f"margin:0 auto;padding:24px'>"
        f"<h1 style='color:#1a2c4e;border-bottom:2px solid #c9a84c;"
        f"padding-bottom:8px'>Client Intake — {record['full_name']}</h1>"
        f"<p style='color:#888;font-size:14px'>Created: "
        f"{record['timestamp'][:4]}-{record['timestamp'][4:6]}-{record['timestamp'][6:8]}"
        f" &nbsp;|&nbsp; File: {record['saved_file']}</p>"
        f"{urgent_html}"
        f"<h2 style='color:#1a2c4e'>Client Information</h2>"
        f"<table style='width:100%;border-collapse:collapse'>"
        f"{row('Full Name', record['full_name'])}"
        f"{row('Date of Birth', record.get('dob', ''))}"
        f"{row('Phone', record.get('phone', ''))}"
        f"{row('Email', record.get('email', ''))}"
        f"{row('Case Type', record.get('case_type', ''))}"
        f"{row('Referral Source', record.get('referral_source', ''))}"
        f"</table>"
        f"<h2 style='color:#1a2c4e'>Matter Description</h2>"
        f"<p style='line-height:1.6'>"
        f"{record.get('matter_description', '').replace(chr(10), '<br>')}</p>"
        f"<h2 style='color:#1a2c4e'>Key Dates</h2>"
        f"<table style='width:100%;border-collapse:collapse'>"
        f"{row('Arrest Date', record.get('arrest_date', ''))}"
        f"{row('Court Date', record.get('court_date_1', ''))}"
        f"</table></body></html>"
    )

    service = get_drive_service()
    file_metadata = {
        "name":     f"Intake — {record['full_name']} ({record['timestamp'][:8]})",
        "mimeType": "application/vnd.google-apps.document",
    }
    media = MediaInMemoryUpload(html.encode("utf-8"), mimetype="text/html")
    f = service.files().create(
        body=file_metadata, media_body=media, fields="id,webViewLink"
    ).execute()
    return f.get("webViewLink")


def text_to_doc_html(title: str, text: str) -> str:
    """Plain draft text as HTML Drive converts cleanly: paragraphs on blank
    lines, line breaks kept, everything escaped."""
    paras = [p for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    body = "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paras)
    return (f"<html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
            f"<body style='font-family:\"Times New Roman\",serif;font-size:12pt;line-height:1.5'>"
            f"{body}</body></html>")


def create_google_doc(title: str, text: str) -> dict:
    """Upload a draft to Google Drive as a Google Doc. Returns {"id", "url"}.

    Raises ValueError with a user-facing message when Google isn't authorized."""
    from googleapiclient.http import MediaInMemoryUpload

    service = get_drive_service()
    media   = MediaInMemoryUpload(text_to_doc_html(title, text).encode("utf-8"), mimetype="text/html")
    f = service.files().create(
        body={"name": title, "mimeType": "application/vnd.google-apps.document"},
        media_body=media, fields="id,webViewLink",
    ).execute()
    return {"id": f.get("id"), "url": f.get("webViewLink")}


def _push_court_date_to_gcal(client_name: str, court_date_str: str):
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        return None
    try:
        court_date = datetime.strptime(court_date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    try:
        service = get_calendar_service()
        event = {
            "summary":     f"Court Date: {client_name}",
            "description": f"Court date for client {client_name} — MT Legal",
            "start": {"date": court_date_str},
            "end":   {"date": (court_date + timedelta(days=1)).isoformat()},
        }
        created = service.events().insert(calendarId="primary", body=event).execute()
        return created.get("id")
    except Exception:
        return None


def _gcal_status(exc) -> int | None:
    resp = getattr(exc, "resp", None)
    try:
        return int(getattr(resp, "status", None))
    except (TypeError, ValueError):
        return None


def gcal_connected() -> bool:
    return bool(GOOGLE_LIBS and shared.TOKEN_FILE.exists())


def _gcal_all_day_body(summary: str, description: str, date_str: str):
    day = datetime.strptime(date_str, "%Y-%m-%d").date()
    return {"summary": summary, "description": description,
            "start": {"date": date_str},
            "end":   {"date": (day + timedelta(days=1)).isoformat()}}


COURT_TZ = "America/Chicago"


def timed(start: datetime, minutes: int) -> dict:
    """An event's start and end, Central time."""
    end = start + timedelta(minutes=minutes)
    return {"start": {"dateTime": start.strftime("%Y-%m-%dT%H:%M:00"), "timeZone": COURT_TZ},
            "end":   {"dateTime": end.strftime("%Y-%m-%dT%H:%M:00"), "timeZone": COURT_TZ}}


def central(value: str) -> datetime:
    """An event's own clock time. Google answers in the calendar's time zone, which is Central."""
    return datetime.strptime(value[:16], "%Y-%m-%dT%H:%M")


def alerts(days: list, all_day: bool) -> dict:
    """Pop-up alerts days ahead: at the event's hour, or 9 AM for an all-day event. These replace
    the calendar's usual alert, so a timed event keeps one 30 minutes before."""
    if not days:
        return {}
    minutes = [n * 1440 - (540 if all_day else 0) for n in days] + ([] if all_day else [30])
    return {"reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": m} for m in minutes]}}


def _court_event_body(summary: str, description: str, date_str: str, time_str, alert_days: list = ()):
    """Timed (one hour, Central) when the setting has a time, else all day."""
    extra = alerts(list(alert_days), not time_str)
    if not time_str:
        return {**_gcal_all_day_body(summary, description, date_str), **extra}
    start = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    return {"summary": summary, "description": description, **timed(start, 60), **extra}


def gcal_court_event(event_id, summary: str, description: str, date_str: str, time_str=None, alert_days: list = ()):
    """Create or move a client's court-date event. Returns (outcome, event_id)
    with outcome "ok", "not_connected" or "error"."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        return "not_connected", event_id
    body = _court_event_body(summary, description, date_str, time_str, alert_days)
    try:
        events = get_calendar_service().events()
        if event_id:
            try:
                events.update(calendarId="primary", eventId=event_id, body=body).execute()
                return "ok", event_id
            except Exception as exc:
                if _gcal_status(exc) not in (404, 410):
                    log.warning("Google Calendar refused a court date: %s", type(exc).__name__)
                    return "error", event_id
        created = events.insert(calendarId="primary", body=body).execute()
        return "ok", created.get("id")
    except Exception as exc:
        log.warning("Google Calendar refused a court date: %s", type(exc).__name__)
        return "error", event_id


def gcal_create_all_day(summary: str, description: str, date_str: str):
    """Create an all-day event. Returns its id, or None (not connected / error)."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        return None
    try:
        body = _gcal_all_day_body(summary, description, date_str)
        created = get_calendar_service().events().insert(calendarId="primary", body=body).execute()
        return created.get("id")
    except Exception:
        return None


def gcal_update_all_day(event_id: str, summary: str, description: str, date_str: str) -> str:
    """Move an all-day event. Returns "ok", "gone" (404/410) or "error"."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists() or not event_id:
        return "error"
    try:
        body = _gcal_all_day_body(summary, description, date_str)
        get_calendar_service().events().patch(calendarId="primary", eventId=event_id,
                                              body=body).execute()
        return "ok"
    except Exception as exc:
        return "gone" if _gcal_status(exc) in (404, 410) else "error"


def gcal_delete_event(event_id: str) -> str:
    """Delete an event. Returns "ok", "gone" (already deleted) or "error"."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists() or not event_id:
        return "error"
    try:
        get_calendar_service().events().delete(calendarId="primary", eventId=event_id).execute()
        return "ok"
    except Exception as exc:
        return "gone" if _gcal_status(exc) in (404, 410) else "error"


# ── Events the portal assistant adds (after the attorney approves) ───────────
# Tagged with a private property, so the assistant can remove only what it added.

ASSISTANT_TAG = {"private": {"mtl_source": "assistant"}}


EVENT_LINK = re.compile(r"https://(?:www|calendar)\.google\.com/calendar/(?:u/\d+/)?(?:r/day/\d{4}/\d{1,2}/\d{1,2}"
                        r"|event\?eid=[\w=%-]+(?:&[\w=&%/.~+-]*)?)")


def event_link(event_id: str) -> str:
    """Google's own link that opens this event, or "" (gone, or Google didn't answer)."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists() or not event_id:
        return ""
    link = next((e.get("html_link") for e in cached_events()[0] if e.get("gcal_id") == event_id), "")
    if not link:                                 # just added, or further out than the copy
        try:
            ev = get_calendar_service().events().get(calendarId="primary", eventId=event_id).execute()
        except Exception:
            return ""
        link = ev.get("htmlLink", "") if ev.get("status") != "cancelled" else ""
    return link if EVENT_LINK.fullmatch(link or "") else ""


def day_link(day: str) -> str:
    """A link that opens Google Calendar on this date (YYYY-MM-DD), or ""."""
    try:
        d = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return ""
    return f"https://calendar.google.com/calendar/r/day/{d.year}/{d.month}/{d.day}"


def assistant_event_body(summary: str, date_str: str, time_str: str = "", minutes: int = 60,
                         location: str = "", description: str = "", alert_days: list = ()) -> dict:
    if time_str:
        body = timed(datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M"), minutes)
    else:
        body = _gcal_all_day_body(summary, description, date_str)
    body.update(summary=summary, description=description, extendedProperties=ASSISTANT_TAG,
                **alerts(list(alert_days), not time_str))
    if location:
        body["location"] = location
    return body


def gcal_assistant_create(body: dict) -> str:
    """Add an event. Returns its id; raises if Google isn't connected or refuses."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        raise RuntimeError("Google Calendar is not connected.")
    return get_calendar_service().events().insert(calendarId="primary", body=body).execute().get("id", "")


def gcal_assistant_event(event_id: str) -> dict:
    """An event the assistant added, or {} (missing, or not the assistant's)."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists() or not event_id:
        return {}
    try:
        ev = get_calendar_service().events().get(calendarId="primary", eventId=event_id).execute()
    except Exception:
        return {}
    tag = ((ev.get("extendedProperties") or {}).get("private") or {}).get("mtl_source")
    return ev if tag == "assistant" and ev.get("status") != "cancelled" else {}


def gcal_assistant_update(event_id: str, body: dict) -> None:
    """Replace an event the assistant added with `body` (the whole event)."""
    if not gcal_assistant_event(event_id):
        raise RuntimeError("That event wasn't added by the assistant, or is already gone.")
    get_calendar_service().events().update(calendarId="primary", eventId=event_id, body=body).execute()


# Travel and prep time around a client's court date (services/assistant_desk.py). Each remembers whose
# court date it is for and when that was, so it can follow the date when it moves.

def court_block_body(title: str, kind: str, start: datetime, minutes: int, username: str, court: str) -> dict:
    """`court` is the court date it is for: YYYY-MM-DD, or YYYY-MM-DDTHH:MM with a time."""
    return {"summary": title, "description": "Added by the portal assistant.", **timed(start, minutes),
            "extendedProperties": {"private": {**ASSISTANT_TAG["private"], "mtl_court_for": username,
                                               "mtl_kind": kind, "mtl_court": court}}}


def court_blocks(username: str) -> list:
    """Travel and prep time still ahead for this client: [{id, kind, court, start, event}].
    Raises if Google doesn't answer."""
    found = get_calendar_service().events().list(
        calendarId="primary", privateExtendedProperty=f"mtl_court_for={username}", singleEvents=True,
        timeMin=datetime.now(timezone.utc).isoformat(), maxResults=50).execute().get("items", [])
    out = []
    for ev in found:
        tag = (ev.get("extendedProperties") or {}).get("private") or {}
        if ev.get("status") != "cancelled" and tag.get("mtl_court") and "dateTime" in ev["start"]:
            out.append({"id": ev["id"], "kind": tag.get("mtl_kind", ""), "court": tag["mtl_court"],
                        "start": central(ev["start"]["dateTime"]), "event": ev})
    return out


def gcal_assistant_delete(event_id: str) -> None:
    if not gcal_assistant_event(event_id):
        raise RuntimeError("That event wasn't added by the assistant, or is already gone.")
    get_calendar_service().events().delete(calendarId="primary", eventId=event_id).execute()


def _fetch_gcal_events(days_ahead: int = 180) -> list:
    """Upcoming Google Calendar events, or [] if Google isn't connected or fails."""
    try:
        return _fetch_gcal_events_strict(days_ahead)
    except Exception:
        return []


def _fetch_gcal_events_strict(days_ahead: int = 180) -> list:
    """Like _fetch_gcal_events, but raises on failure (so a cache keeps its last good copy)."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        return []
    service    = get_calendar_service()
    now        = datetime.now(timezone.utc)
    now_iso    = now.isoformat()
    cutoff_iso = (now + timedelta(days=days_ahead)).isoformat()
    result = service.events().list(
        calendarId   = "primary",
        timeMin      = now_iso,
        timeMax      = cutoff_iso,
        maxResults   = 250,
        singleEvents = True,
        orderBy      = "startTime",
    ).execute()
    events = []
    for item in result.get("items", []):
        start        = item.get("start", {})
        date_str     = start.get("date", "")
        datetime_str = start.get("dateTime", "")
        events.append({
            "summary":        item.get("summary", ""),
            "start_date":     date_str or datetime_str[:10],
            "start_datetime": datetime_str,
            "gcal_id":        item.get("id", ""),
            "html_link":      item.get("htmlLink", ""),
            "location":       item.get("location", ""),
            "added_by_assistant": ((item.get("extendedProperties") or {}).get("private") or {})
                                  .get("mtl_source") == "assistant",
        })
    return events


# ── Upcoming events, kept ready in the background ────────────────────────────
# The dashboard used to ask Google on every load and give up after 6 seconds,
# which a slow Google reply (common just after a restart) turned into "Google
# Calendar didn't answer in time". Now a background thread keeps the next 180
# days ready, refreshed every CACHE_FRESH seconds and right after the portal
# changes an event; pages read the copy instantly.

CACHE_FRESH = 120          # refresh in the background once a copy is this old
CACHE_MAX_AGE = 3600       # older than this, a copy isn't shown (Google is down)
_cache = {"events": None, "at": 0.0, "error": "", "took": 0.0}
_cache_lock = threading.Lock()
_refreshing = threading.Event()
_first = threading.Event()
_refresher = None


def refresh_events() -> None:
    """Fetch the next 180 days from Google into the cache (one fetch at a time)."""
    if _refreshing.is_set():
        return
    _refreshing.set()
    started = time.monotonic()
    try:
        events = _fetch_gcal_events_strict(180)
        with _cache_lock:
            _cache.update(events=events, at=time.time(), error="", took=time.monotonic() - started)
        if _cache["took"] > 5:
            log.warning("Google Calendar took %.1fs to answer", _cache["took"])
    except Exception as exc:
        _cache["error"] = type(exc).__name__
        log.warning("Google Calendar refresh failed after %.1fs: %s",
                    time.monotonic() - started, type(exc).__name__)
    finally:
        _refreshing.clear()
        _first.set()


def _refresh_soon() -> None:
    if not _refreshing.is_set():
        threading.Thread(target=refresh_events, daemon=True, name="gcal-refresh").start()


def invalidate_events() -> None:
    """The portal just changed an event: refresh the copy now."""
    with _cache_lock:
        _cache["at"] = 0.0
    _refresh_soon()


def cached_events(wait: float = 0.0) -> tuple:
    """(events, slow) instantly from the background copy. With no copy yet
    (just after a restart), wait up to `wait` seconds for the first fetch;
    slow is True if it still hasn't arrived."""
    if not GOOGLE_LIBS or not shared.TOKEN_FILE.exists():
        return [], False
    with _cache_lock:
        events, age = _cache["events"], time.time() - _cache["at"]
    if events is not None and age < CACHE_FRESH:
        return events, False
    _refresh_soon()
    if events is not None and age < CACHE_MAX_AGE:
        return events, False
    if wait > 0:
        _first.wait(wait)
        with _cache_lock:
            if _cache["events"] is not None and time.time() - _cache["at"] < CACHE_MAX_AGE:
                return _cache["events"], False
    return [], True


def start_event_refresher() -> None:
    """Keep the copy warm: refresh every CACHE_FRESH seconds while Google is connected."""
    global _refresher

    def loop():
        while True:
            if GOOGLE_LIBS and shared.TOKEN_FILE.exists():
                refresh_events()
            time.sleep(CACHE_FRESH)
    if _refresher is None:
        _refresher = threading.Thread(target=loop, daemon=True, name="gcal-refresher")
        _refresher.start()


def _then_refresh(fn):
    """After the portal adds, moves or removes a calendar event, refresh the copy."""
    import functools

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        finally:
            invalidate_events()
    return inner


for _name in ("_push_court_date_to_gcal", "gcal_court_event", "gcal_create_all_day",
              "gcal_update_all_day", "gcal_delete_event", "gcal_assistant_create",
              "gcal_assistant_delete", "gcal_assistant_update"):
    globals()[_name] = _then_refresh(globals()[_name])
