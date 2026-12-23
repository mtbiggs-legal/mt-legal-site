"""The portal's Inbox: conversations with clients only, gone once cleared, and
one end-of-day email for the rest."""

import json
from datetime import datetime, timedelta

import pytest

import shared
from gmail_fake import ACCOUNT, FakeGmail, keyword_classifier, load_samples
from services import assistant_tools, briefing, email_review, gmail, inbox, jobs, storage

NOW = datetime.now().replace(microsecond=0)
ATTY = "Endocide"
AUTH = "mx.google.com; dmarc=pass (p=REJECT) header.from={}"


def _mail(id, sender, subject, body="Can we move our call?", ago=1, domain=None, **extra):
    m = {"id": id, "from": sender, "subject": subject, "body": body,
         "received": (NOW - timedelta(hours=ago)).isoformat(), **extra}
    if domain:
        m["auth_results"] = AUTH.format(domain)
    return m


TEXT = _mail("t1", '"(615) 555-0142 (SMS)" <16155550100.16155550142.aBcD-9@txt.voice.google.com>',
             "New text message from (615) 555-0142", domain="txt.voice.google.com")
TEXT_STRANGER = _mail("t2", '"(931) 555-0177 (SMS)" <16155550100.19315550177.xYz@txt.voice.google.com>',
                      "New text message from (931) 555-0177", "about your payout", domain="txt.voice.google.com")
VOICEMAIL = _mail("v1", "Google Voice <voice-noreply@google.com>", "New voicemail from Travis Greer",
                  domain="google.com")
COURT = _mail("c1", "Clerk <clerk@court.example>", "Notice of hearing", "NOTICE OF HEARING Nov 12")
SHOP = _mail("s1", "Stripe <pay@stripe.example>", "Your payout", "payout")


@pytest.fixture
def box():
    return FakeGmail([TEXT, TEXT_STRANGER, VOICEMAIL, COURT, SHOP,
                      _mail("e1", "Travis <travis@mail.example>", "Question", domain="mail.example")])


@pytest.fixture
def greer(make_client):
    return make_client("tgreer", client_name="Travis Greer", email="Travis@mail.example",
                       phone="615.555.0142", messages=[])


def _run(box, now=None):
    return email_review.run_review(box, now=now or NOW, classify=keyword_classifier)


def _ids():
    return {i["id"] for i in inbox.items(ATTY)}


# ── Google Voice ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mail,expected", [
    ({"from_email": "16155550100.16155550142.k@txt.voice.google.com", "subject": "New text message from Jane Roe"},
     {"kind": "text", "phone": "6155550142", "name": "Jane Roe"}),
    ({"from_email": "voice-noreply@google.com", "subject": "New voicemail from (615) 555-0142"},
     {"kind": "voicemail", "phone": "6155550142", "name": ""}),
    ({"from_email": "voice-noreply@google.com", "subject": "New missed call from +1 615-555-0142"},
     {"kind": "missed_call", "phone": "6155550142", "name": ""}),
    ({"from_email": "voice-noreply@google.com", "subject": "Your Voice account"}, None),
    ({"from_email": "x@txt.voice.google.com.evil.example", "subject": "New text message from (615) 555-0142"}, None),
])
def test_voice_info(mail, expected):
    assert email_review.voice_info(mail) == expected


@pytest.mark.parametrize("text,digits", [
    ("615.555.0142", "6155550142"), ("+1 (615) 555-0142", "6155550142"), ("16155550142", "6155550142"),
    ("555-0142", ""), ("", ""), (None, ""), ("6155550142999", "")])
def test_phone_key(text, digits):
    assert email_review.phone_key(text) == digits


# ── What the Inbox shows ─────────────────────────────────────────────────────

def test_only_client_conversations(box, greer):
    _run(box)
    got = {i["id"]: i for i in inbox.items(ATTY)}
    assert set(got) == {"t1", "v1", "e1"}                  # not the clerk, Stripe or a stranger's text
    assert got["t1"]["kind"] == "text" and got["t1"]["client"] == "Travis Greer"
    assert got["v1"]["kind"] == "voicemail" and got["e1"]["kind"] == "email"
    assert not any(i["unverified"] for i in got.values())


def test_a_forged_client_address_is_flagged(greer):
    _run(FakeGmail([_mail("e9", "Travis <travis@mail.example>", "New bank details")]))
    assert inbox.items(ATTY)[0]["unverified"] is True


def test_archived_clients_and_other_attorneys_clients_stay_out(box, greer, make_client):
    _run(box)
    storage.update_client_atomic("tgreer", lambda c: c.update(archived=True))
    assert _ids() == set()
    storage.update_client_atomic("tgreer", lambda c: c.update(archived=False, assigned_attorney="someone"))
    assert _ids() == set()


def test_a_name_shared_by_two_clients_is_not_guessed(greer, make_client):
    make_client("tgreer2", client_name="Travis Greer", email="other@mail.example", phone="")
    _run(FakeGmail([VOICEMAIL]))
    assert _ids() == set()


# ── Cleared mail ─────────────────────────────────────────────────────────────

def test_mail_cleared_from_gmail_leaves_the_inbox_and_comes_back(box, greer):
    _run(box)
    box.archived = {"t1", "e1"}
    assert email_review.sync_cleared(box, force=True) is True
    assert _ids() == {"v1"}
    assert email_review.sync_cleared(box, force=True) is False
    box.archived = set()
    email_review.sync_cleared(box, force=True)
    assert _ids() == {"t1", "v1", "e1"}


def test_the_hourly_check_also_drops_cleared_mail(box, greer):
    _run(box)
    box.archived = {"t1", "v1", "e1"}
    _run(box, NOW + timedelta(hours=1))
    assert _ids() == set()


def test_paging_never_reads_as_cleared(box, greer, monkeypatch):
    _run(box)
    box.page_size = 1
    email_review.sync_cleared(box, force=True)
    assert _ids() == {"t1", "v1", "e1"}
    real = gmail.current_inbox_ids
    monkeypatch.setattr(gmail, "current_inbox_ids", lambda s, a: real(s, a, max_pages=2))
    email_review.sync_cleared(box, force=True)             # too much to list: changes nothing
    assert _ids() == {"t1", "v1", "e1"}


def test_sync_route(attorney_session, box, greer, monkeypatch):
    assert attorney_session.post("/email-review/sync").get_json() == {"success": True, "changed": False}
    _run(box)
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    monkeypatch.setattr(gmail, "get_service", lambda: box)
    monkeypatch.setattr(email_review, "_last_sync", -1e9)
    box.archived = {"t1"}
    assert attorney_session.post("/email-review/sync").get_json()["changed"] is True


def test_our_own_summary_is_never_reviewed(box, greer):
    box = FakeGmail([_mail("own", ACCOUNT, "Daily summary", labels=["INBOX", "SENT"])])
    email_review.run_review(box, now=NOW, classify=lambda *a: pytest.fail("reviewed our own email"))
    assert email_review.list_reviews() == []


# ── Portal messages ──────────────────────────────────────────────────────────

def _say(who, text="hello", date="2026-12-21 09:00"):
    storage.update_client_atomic("tgreer", lambda c: c.setdefault("messages", []).append(
        {"from": who, "date": date, "text": text}))


def test_the_automatic_reply_is_not_an_answer(greer):
    _say("client", "first"); _say("ai"); _say("client", "second"); _say("ai")
    [i] = inbox.items(ATTY)
    assert i["kind"] == "portal" and i["text"] == "second" and i["count"] == 2
    att = json.loads(assistant_tools.get_attention_items(ATTY))
    assert att["unanswered_client_messages"][0]["message"] == "second"
    _say("attorney")
    assert inbox.items(ATTY) == []


def test_done_on_a_portal_message_until_the_next_one(attorney_session, greer):
    _say("client"); _say("ai")
    ok = attorney_session.post("/email-review/handled", json={"id": inbox.items(ATTY)[0]["id"], "handled": True})
    assert ok.get_json() == {"success": True}
    assert inbox.items(ATTY)[0]["handled"] is True
    assert json.loads(assistant_tools.get_attention_items(ATTY))["unanswered_client_messages"] == []
    _say("client", "one more thing")
    assert inbox.items(ATTY)[0]["handled"] is False
    missing = attorney_session.post("/email-review/handled", json={"id": "portal:1:nobody", "handled": True})
    assert missing.status_code == 404


def test_done_never_covers_a_message_that_arrived_meanwhile(greer):
    _say("client", "first")
    on_screen = inbox.items(ATTY)[0]["id"]
    _say("client", "second")
    assert inbox.set_handled(ATTY, on_screen, True)
    [i] = inbox.items(ATTY)
    assert i["text"] == "second" and i["handled"] is False
    assert not inbox.set_handled(ATTY, "portal:x:tgreer", True)


# ── The one summary email ────────────────────────────────────────────────────

@pytest.fixture
def connected(box, monkeypatch):
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    monkeypatch.setattr(gmail, "get_service", lambda: box)
    monkeypatch.setattr(email_review, "classify_email", keyword_classifier)
    monkeypatch.setattr(shared, "EMAIL_REVIEW_AUTO", True)
    monkeypatch.setattr(shared, "DAILY_SUMMARY_HOUR", 17)
    return box


def test_one_email_covers_the_mailbox_and_the_cases(connected, greer):
    assert briefing.send()["via"] == "gmail"
    [mail] = connected.sent
    text = mail.get_body(("plain",)).get_content()
    assert mail["To"] == ACCOUNT and mail["Subject"].startswith("Daily summary")
    assert "CLIENTS WAITING FOR A REPLY" in text and "Travis Greer (text" in text
    assert "URGENT EMAIL" in text and "Clerk <clerk@court.example>: Notice of hearing" in text
    assert "NUMBERS NOT ON A CLIENT FILE" in text and "931" in text
    assert "1 more in the mailbox" in text


def test_other_mail_is_mentioned_once_and_not_after_its_cleared(connected, greer):
    connected.archived = set()
    _run(connected)
    connected.archived = {"c1"}
    text = json.dumps(briefing.build()["sections"])
    assert "Clerk" in text                                  # not noticed yet
    email_review.sync_cleared(connected, force=True)
    assert "Clerk" not in json.dumps(briefing.build()["sections"])
    connected.archived = set()
    email_review.sync_cleared(connected, force=True)
    later = (datetime.now() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S")
    jobs._update("daily_summary", last_finished=later)
    sections = json.dumps(briefing.build()["sections"])
    assert "Clerk" not in sections and "Travis Greer (text" in sections   # clients stay until answered


def test_long_lists_say_how_many_were_left_out(greer):
    _run(FakeGmail([{**COURT, "id": f"c{n}"} for n in range(18)]))
    urgent = dict(briefing.build()["sections"])["Urgent email"]
    assert len(urgent) == 16 and urgent[-1] == "and 3 more in the mailbox"


def test_mail_reviewed_while_sending_is_in_the_next_summary(connected, greer):
    result = briefing.send()
    later = (datetime.now() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
    jobs._update("daily_summary", last_finished=later, last_result=result)
    assert briefing._since(datetime.now()) == result["mail_read_at"] < later


def test_expired_gmail_still_gets_a_summary_without_mail(connected, greer, monkeypatch):
    from blueprints import email_service
    _run(connected)

    def expired():
        raise gmail.GmailError("expired")
    sent = []
    monkeypatch.setattr(gmail, "get_service", expired)
    monkeypatch.setattr(email_service, "_api_key", lambda: "SG.test")
    monkeypatch.setattr(email_service, "_send", lambda to, name, subj, html, text, **k: sent.append(text) or True)
    assert briefing.send()["via"] == "sendgrid"
    assert "sign-in has expired" in sent[0] and "Clerk" not in sent[0] and "(text" not in sent[0]


def test_the_summary_says_why_a_client_item_is_urgent(greer):
    _run(FakeGmail([_mail("e9", "Travis <travis@mail.example>", "New bank details", "wire my settlement")]))
    text = json.dumps(briefing.build()["sections"])
    assert "may be forged" in text and "possible payment fraud" in text


def test_voice_prompt_says_what_it_is():
    msg = {"from": "x", "subject": "New text", "body": "hi", "voice": {"kind": "text"}}
    turn = email_review._user_turn({**msg, "sender_verified": True}, True, NOW.date())
    assert "Google Voice notification of a text message" in turn and "existing client record" in turn
    assert "forged" not in turn
    forged = email_review._user_turn({**msg, "client_address_unverified": True}, False, NOW.date())
    assert "may be forged" in forged and "existing client record" not in forged


def test_the_summary_marks_unauthenticated_senders(greer):
    fake_voice = {**TEXT_STRANGER, "id": "t3", "auth_results": ""}
    _run(FakeGmail([COURT, TEXT_STRANGER, fake_voice]))
    sections = dict(briefing.build()["sections"])
    assert "may be forged" in sections["Urgent email"][0]
    voice = sections["Texts and calls from numbers not on a client file"]
    assert sorted("may be forged" in v for v in voice) == [False, True]


def test_the_page(attorney_session):
    html = attorney_session.get("/attorney-portal").get_data(as_text=True)
    assert 'id="er-kind"' in html and "er-digest" not in html
