"""Client "forgot password": same answer for every email, a one-hour single-use link, sessions end."""

from datetime import datetime, timedelta

import pytest

from blueprints import auth, email_service
from services import accounts, security, storage


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(auth, "_dispatch", lambda fn, *a: fn(*a))          # run inline
    monkeypatch.setattr(email_service, "send_password_reset_email",
                        lambda name, email, username, link: sent.append(
                            {"name": name, "email": email, "username": username, "link": link}) or True)
    return sent


def _forgot(client, email):
    return client.post("/client-login/forgot", data={"email": email})


def _token(link):
    return link.rsplit("/", 1)[1]


def test_same_answer_whether_or_not_the_email_is_on_file(client, make_client, mails):
    make_client("c100", email="Jane@Example.com", client_name="Jane Smith",
                password=accounts.hash_password("old-password-1"))
    known = _forgot(client, "jane@example.com")
    unknown = _forgot(client, "nobody@example.com")
    assert known.status_code == unknown.status_code == 200
    from markupsafe import escape
    assert str(escape(auth.RESET_SENT)) in known.get_data(as_text=True)
    assert str(escape(auth.RESET_SENT)) in unknown.get_data(as_text=True)
    assert [m["username"] for m in mails] == ["c100"]
    assert mails[0]["email"] == "Jane@Example.com" and "/client-portal/reset/c100." in mails[0]["link"]
    assert "password_reset" not in str(client.get("/client-login").get_data(as_text=True))


def test_reset_sets_the_password_once_and_ends_old_sessions(client, make_client, mails):
    make_client("c100", email="jane@example.com", password=accounts.hash_password("old-password-1"))
    before = security.session_version("client", "c100")
    _forgot(client, "jane@example.com")
    url = "/client-portal/reset/" + _token(mails[0]["link"])
    page = client.get(url)
    assert page.status_code == 200 and "c100" in page.get_data(as_text=True)
    assert client.post(url, data={"new_password": "short", "confirm_password": "short"}).status_code == 200
    r = client.post(url, data={"new_password": "new-password-22", "confirm_password": "new-password-22"})
    assert r.status_code == 302
    rec = storage.load_client("c100")
    assert accounts.check_password("new-password-22", rec["password"])
    assert not accounts.check_password("old-password-1", rec["password"])
    assert rec["password_reset"] is None
    assert security.session_version("client", "c100") > before
    assert client.get(url).status_code == 404                     # used up


def test_link_expires_after_an_hour(client, make_client, mails):
    make_client("c100", email="jane@example.com")
    _forgot(client, "jane@example.com")
    storage.update_client_atomic("c100", lambda c: c["password_reset"].update(
        expires=(datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S")))
    assert client.get("/client-portal/reset/" + _token(mails[0]["link"])).status_code == 404


def test_tampered_or_other_accounts_tokens_fail(client, make_client, mails):
    make_client("c100", email="jane@example.com")
    make_client("c200", email="bob@example.com")
    _forgot(client, "jane@example.com")
    secret = _token(mails[0]["link"]).split(".", 1)[1]
    assert client.get(f"/client-portal/reset/c200.{secret}").status_code == 404
    assert client.get("/client-portal/reset/c100.wrong").status_code == 404
    assert client.get("/client-portal/reset/garbage").status_code == 404


def test_no_flood_of_emails(client, make_client, mails):
    make_client("c100", email="jane@example.com")
    _forgot(client, "jane@example.com")
    _forgot(client, "jane@example.com")
    assert len(mails) == 1                                        # five-minute cooldown per account


def test_rate_limited(client, make_client, mails):
    client.application.config["RATE_LIMITS_ENABLED"] = True
    try:
        codes = [_forgot(client, f"x{i}@example.com").status_code for i in range(6)]
    finally:
        client.application.config["RATE_LIMITS_ENABLED"] = False
        security._rate_hits.clear()
    assert codes[:5] == [200] * 5 and codes[5] == 429


def test_archived_accounts_get_no_link(client, make_client, mails):
    make_client("c100", email="jane@example.com", archived=True)
    _forgot(client, "jane@example.com")
    assert mails == []


def test_reset_token_never_reaches_the_browser(attorney_session, make_client):
    make_client("testclient", email="jane@example.com")
    assert accounts.issue_reset("testclient")
    view = attorney_session.get("/portal/attorney/client/testclient").get_json()
    assert "password_reset" not in view


def test_login_page_links_to_reset(client):
    assert "/client-login/forgot" in client.get("/client-login").get_data(as_text=True)


def test_someone_elses_requests_cant_block_a_client(client, make_client, mails):
    make_client("c100", email="jane@example.com")
    client.application.config["RATE_LIMITS_ENABLED"] = True
    try:
        for i in range(4):                                       # from other IPs
            client.post("/client-login/forgot", data={"email": "jane@example.com"},
                        environ_base={"REMOTE_ADDR": f"10.0.0.{i}"})
        r = client.post("/client-login/forgot", data={"email": "jane@example.com"},
                        environ_base={"REMOTE_ADDR": "10.0.0.99"})
    finally:
        client.application.config["RATE_LIMITS_ENABLED"] = False
        security._rate_hits.clear()
    assert r.status_code == 200 and len(mails) == 1              # one email, never a lockout page
