"""Google Calendar sign-in from the hosted portal, and the encrypted token."""

import json
import types

import pytest

import shared
from blueprints import calendar as cal
from services import gcal


@pytest.fixture
def web_client(monkeypatch):
    monkeypatch.setattr(shared, "GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(shared, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(shared, "PORTAL_URL", "https://portal.midtennlegal.com")
    monkeypatch.setattr(cal, "GOOGLE_LIBS", True)
    made = []

    class FakeFlow:
        def __init__(self, state=None, scopes=None):
            self.state = state
            self.scopes = scopes
            self.code_verifier = "verifier-123"
            self.credentials = types.SimpleNamespace(to_json=lambda: json.dumps({"token": "t", "refresh_token": "r"}))
            self.fetched = None
            made.append(self)

        def authorization_url(self, **kw):
            self.kw = kw
            return "https://accounts.google.com/o/oauth2/auth?state=st-1", "st-1"

        def fetch_token(self, code):
            self.fetched = code

    monkeypatch.setattr(cal, "_web_flow", lambda state=None, scopes=None: FakeFlow(state, scopes))
    return made


def test_token_is_encrypted_and_reads_back(patch_dirs):
    gcal.save_token(json.dumps({"refresh_token": "secret-refresh"}))
    raw = shared.TOKEN_FILE.read_bytes()
    assert b"secret-refresh" not in raw
    assert gcal.load_token_info() == {"refresh_token": "secret-refresh"}


def test_plain_token_from_before_still_reads(patch_dirs):
    shared.TOKEN_FILE.write_text(json.dumps({"refresh_token": "old"}))
    assert gcal.load_token_info() == {"refresh_token": "old"}


def test_no_client_configured_means_no_web_flow(patch_dirs):
    assert gcal.oauth_client_config() is None


def test_authorize_redirects_to_google_and_callback_saves_token(attorney_session, web_client):
    r = attorney_session.get("/calendar/authorize")
    assert r.status_code == 302 and r.headers["Location"].startswith("https://accounts.google.com/")
    assert web_client[0].kw["access_type"] == "offline"
    r = attorney_session.get("/calendar/oauth2callback?state=st-1&code=abc")
    assert r.status_code == 200 and "Google Calendar connected" in r.get_data(as_text=True)
    flow = web_client[1]
    assert flow.fetched == "abc" and flow.code_verifier == "verifier-123" and flow.state == "st-1"
    assert gcal.load_token_info()["refresh_token"] == "r"
    assert b'"r"' not in shared.TOKEN_FILE.read_bytes()
    # The state is single use.
    assert attorney_session.get("/calendar/oauth2callback?state=st-1&code=abc").status_code == 400


def test_callback_rejects_a_wrong_state(attorney_session, web_client):
    attorney_session.get("/calendar/authorize")
    assert attorney_session.get("/calendar/oauth2callback?state=forged&code=abc").status_code == 400
    assert not shared.TOKEN_FILE.exists()


def test_callback_without_starting_is_refused(attorney_session, web_client):
    assert attorney_session.get("/calendar/oauth2callback?state=x&code=abc").status_code == 400


def test_user_declined_at_google(attorney_session, web_client):
    attorney_session.get("/calendar/authorize")
    r = attorney_session.get("/calendar/oauth2callback?state=st-1&error=access_denied")
    assert r.status_code == 400 and not shared.TOKEN_FILE.exists()


def test_redirect_uri_uses_the_portal_host(patch_dirs, monkeypatch):
    from app import app as flask_app
    monkeypatch.setattr(shared, "PORTAL_URL", "https://portal.midtennlegal.com")
    with flask_app.test_request_context("/calendar/authorize", base_url="http://internal:10000"):
        assert cal._redirect_uri() == "https://portal.midtennlegal.com/calendar/oauth2callback"


def test_only_attorneys(client_session, client):
    assert client_session.get("/calendar/oauth2callback?state=x&code=y").status_code in (302, 401, 403, 404)
    assert client.get("/calendar/authorize").status_code in (302, 401, 403, 404)


def test_gmail_uses_the_same_sign_in_with_its_own_scopes(attorney_session, web_client, monkeypatch):
    saved = []
    from services import gmail
    monkeypatch.setattr(gmail, "save_token", lambda creds: saved.append(creds))
    monkeypatch.setattr(gmail, "GOOGLE_LIBS", True)
    r = attorney_session.get("/email-review/authorize")
    assert r.status_code == 302 and r.headers["Location"].startswith("https://accounts.google.com/")
    assert web_client[0].scopes == shared.GMAIL_SCOPES
    r = attorney_session.get("/calendar/oauth2callback?state=st-1&code=abc")
    assert r.status_code == 200 and "Gmail connected" in r.get_data(as_text=True)
    assert web_client[1].scopes == shared.GMAIL_SCOPES and len(saved) == 1
    assert not shared.TOKEN_FILE.exists()                    # the calendar token is untouched


def test_gmail_status_without_credentials_file(patch_dirs, monkeypatch):
    from services import gmail
    monkeypatch.setattr(gmail, "GOOGLE_LIBS", True)
    assert gmail.status()["reason"] == "no_credentials_file"
    monkeypatch.setattr(shared, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(shared, "GOOGLE_CLIENT_SECRET", "sec")
    assert gmail.status()["reason"] == "not_authorized"


def test_failed_exchange_shows_googles_reason(attorney_session, web_client, monkeypatch):
    attorney_session.get("/calendar/authorize")

    class OAuthErr(Exception):
        error, description = "invalid_client", "Unauthorized"

    def boom(code):
        raise OAuthErr()
    monkeypatch.setattr(cal, "_web_flow", lambda state=None, scopes=None: type(
        "F", (), {"code_verifier": None, "fetch_token": staticmethod(boom)})())
    r = attorney_session.get("/calendar/oauth2callback?state=st-1&code=abc")
    assert r.status_code == 400 and "invalid_client: Unauthorized" in r.get_data(as_text=True)


def test_no_merged_scopes_requested(attorney_session, web_client):
    attorney_session.get("/calendar/authorize")
    assert "include_granted_scopes" not in web_client[0].kw
