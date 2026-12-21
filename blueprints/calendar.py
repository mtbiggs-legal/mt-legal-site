"""blueprints/calendar.py — Google Calendar integration routes."""

import html
import logging
import secrets

import os
from datetime import datetime, timedelta
from flask import Blueprint, redirect, request, jsonify, session

import shared
from shared import require_auth, require_attorney
from services import audit
from services.gcal import GOOGLE_LIBS, get_calendar_service, load_token_info, oauth_client_config, save_token
from services.storage import all_clients, _log_activity
from services.accounts import can_access_client

log = logging.getLogger(__name__)

calendar_bp = Blueprint("calendar", __name__)


@calendar_bp.route("/calendar/status")
@require_auth
@require_attorney
def calendar_status():
    if not GOOGLE_LIBS:
        return jsonify({"authorized": False, "reason": "libraries_missing"})
    if not oauth_client_config() and not shared.CREDENTIALS_FILE.exists() and not shared.TOKEN_FILE.exists():
        return jsonify({"authorized": False, "reason": "no_credentials_file"})
    info = load_token_info()
    if not info:
        return jsonify({"authorized": False, "reason": "not_authorized"})
    try:
        from google.oauth2.credentials import Credentials
        from services.gcal import granted_scopes
        creds = Credentials.from_authorized_user_info(info, granted_scopes(info))
        if creds.valid or (creds.expired and creds.refresh_token):
            return jsonify({"authorized": True})
    except Exception:
        log.warning("Ignored error in calendar", exc_info=True)
    return jsonify({"authorized": False, "reason": "token_invalid"})


def _redirect_uri() -> str:
    base = shared.PORTAL_URL or request.host_url.rstrip("/")
    return f"{base}/calendar/oauth2callback"


# One Google sign-in flow for both connections: Calendar/Drive and the Inbox
# reviewer's Gmail. Each keeps its own token and scopes; the session says which
# one a returning sign-in is for, so Google needs only one redirect URI.
_PURPOSES = {
    "calendar": ("CALENDAR_SCOPES", "Google Calendar", "/attorney-portal"),
    "gmail":    ("GMAIL_SCOPES", "Gmail", "/attorney-portal"),
}


def _web_flow(state=None, scopes=None):
    from google_auth_oauthlib.flow import Flow
    return Flow.from_client_config(oauth_client_config(), scopes=scopes or shared.CALENDAR_SCOPES,
                                   redirect_uri=_redirect_uri(), state=state)


def _oauth_reason(exc) -> str:
    """Google's short error code (invalid_client, redirect_uri_mismatch,
    invalid_grant...) for the attorney's error page. Never includes secrets."""
    code = getattr(exc, "error", "") or ""
    desc = getattr(exc, "description", "") or ""
    text = f"{code}: {desc}" if code else f"{type(exc).__name__}: {exc}"
    return text[:200]


def start_google_sign_in(purpose: str):
    """Send the attorney to Google. State and the PKCE verifier stay in this
    attorney's session until Google sends them back."""
    flow = _web_flow(scopes=getattr(shared, _PURPOSES[purpose][0]))
    # No include_granted_scopes: Calendar and Gmail keep separate tokens, and
    # merging earlier grants in makes the token's scopes differ from the
    # request, which the OAuth library treats as an error.
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    session["gcal_oauth"] = {"state": state, "verifier": flow.code_verifier, "purpose": purpose}
    return redirect(url)


@calendar_bp.route("/calendar/authorize")
@require_auth
@require_attorney
def calendar_authorize():
    if GOOGLE_LIBS and oauth_client_config():
        return start_google_sign_in("calendar")        # works from the hosted portal
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return (
            "<h2 style='font-family:Arial;padding:2rem'>Authorization must be completed "
            "on the local machine. Open <a href='http://127.0.0.1/calendar/authorize'>"
            "http://127.0.0.1/calendar/authorize</a> in a browser on your computer.</h2>",
            403,
        )
    if not GOOGLE_LIBS:
        return "Google libraries not installed. Run: pip install -r requirements.txt", 400
    if not shared.CREDENTIALS_FILE.exists():
        return (
            f"<h2 style='font-family:Arial;padding:2rem'>credentials.json not found.<br><br>"
            f"The app is looking here:<br><code>{shared.CREDENTIALS_FILE}</code><br><br>"
            f"Make sure the file is named exactly <strong>credentials.json</strong> "
            f"and is in that folder.</h2>",
            400,
        )
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow  = InstalledAppFlow.from_client_secrets_file(str(shared.CREDENTIALS_FILE), shared.CALENDAR_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    save_token(creds.to_json())
    return (
        "<h2 style='font-family:Arial;padding:2rem;color:#1e7e34'>"
        "&#10003; Google Calendar authorized! You can close this tab and return to the app.</h2>"
    )



@calendar_bp.route("/calendar/oauth2callback")
@require_auth
@require_attorney
def calendar_oauth_callback():
    """Google sends the attorney back here with a one-time code."""
    pending = session.pop("gcal_oauth", None) or {}
    state = request.args.get("state", "")
    if not oauth_client_config() or not pending.get("state") \
            or not secrets.compare_digest(state, pending["state"]):
        return "<h2 style='font-family:Arial;padding:2rem'>That authorization link has expired. " \
               "Start again from the Dashboard.</h2>", 400
    purpose = pending.get("purpose") if pending.get("purpose") in _PURPOSES else "calendar"
    scopes_name, label, back = _PURPOSES[purpose]
    if request.args.get("error") or not request.args.get("code"):
        return f"<h2 style='font-family:Arial;padding:2rem'>{label} was not connected.</h2>", 400
    flow = _web_flow(state=state, scopes=getattr(shared, scopes_name))
    flow.code_verifier = pending.get("verifier")
    try:
        # Google may list the granted scopes in another form; that isn't an error.
        os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
        flow.fetch_token(code=request.args["code"])
    except Exception as exc:
        log.warning("Google token exchange failed", exc_info=True)
        return ("<h2 style='font-family:Arial;padding:2rem'>Google didn't accept the authorization. "
                "Start again from the portal.</h2><p style='font-family:Arial;padding:0 2rem'>"
                f"Google's reason: <code>{html.escape(_oauth_reason(exc))}</code></p>"), 400
    if purpose == "gmail":
        from services import gmail
        gmail.save_token(flow.credentials)
        audit.record("gmail_connected")
    else:
        save_token(flow.credentials.to_json())
        audit.record("google_calendar_authorized")
    return (f"<h2 style='font-family:Arial;padding:2rem;color:#1e7e34'>&#10003; {label} connected! "
            f"<a href='{back}'>Return to the portal</a>.</h2>")

@calendar_bp.route("/calendar/schedule", methods=["POST"])
@require_auth
@require_attorney
def calendar_schedule():
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data received."}), 400

    client_name = data.get("client_name", "").strip()
    matter      = data.get("matter_description", "").strip()
    case_type   = data.get("case_type", "").strip()
    date_str    = data.get("date", "").strip()
    time_str    = data.get("time", "").strip()
    duration    = int(data.get("duration", 60))
    notes       = data.get("notes", "").strip()

    if not client_name or not date_str or not time_str:
        return jsonify({"error": "Client name, date, and time are required."}), 400

    try:
        service = get_calendar_service()
    except ValueError as e:
        return jsonify({"error": str(e)}), 401

    try:
        start_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
        end_dt   = start_dt + timedelta(minutes=duration)
    except ValueError:
        return jsonify({"error": "Invalid date or time."}), 400

    timezone     = os.getenv("TIMEZONE", "America/Chicago")
    desc_parts   = []
    if case_type: desc_parts.append(f"Case Type: {case_type}")
    if matter:    desc_parts.append(f"\nMatter:\n{matter}")
    if notes:     desc_parts.append(f"\nNotes:\n{notes}")

    event = {
        "summary":     f"Meeting: {client_name}",
        "description": "\n".join(desc_parts),
        "start": {"dateTime": start_dt.isoformat(), "timeZone": timezone},
        "end":   {"dateTime": end_dt.isoformat(),   "timeZone": timezone},
    }

    try:
        created = service.events().insert(calendarId="primary", body=event).execute()
        if session.get("role") == "attorney":
            atty = session.get("username", "")
            for c in all_clients():
                if not can_access_client(atty, c):
                    continue
                if (c.get("client_name") or "").strip().lower() == client_name.strip().lower():
                    notes_short = (notes[:80] + "...") if len(notes) > 80 else notes
                    _log_activity(
                        c.get("username", ""), "meeting_scheduled",
                        f"Meeting scheduled: {date_str} at {time_str}"
                        + (f" — {notes_short}" if notes_short else "") + ".",
                    )
                    break
        return jsonify({"success": True, "event_link": created.get("htmlLink")})
    except Exception as e:
        return jsonify({"error": f"Failed to create event: {str(e)}"}), 500
