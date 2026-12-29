"""Alley's read-only view of the firm mailbox. A fake Gmail; nothing real is read."""

import json
import time
from datetime import datetime, timedelta

import pytest

import shared
from gmail_fake import ACCOUNT, FakeGmail, keyword_classifier
from services import assistant, assistant_inbox, assistant_mail, assistant_tools as tools, email_review, gmail

ATTY = "Endocide"
NOW = datetime.now().replace(microsecond=0)
AUTH = "mx.google.com; dmarc=pass (p=REJECT) header.from={}"


def _mail(id, sender, subject, body, ago=1, domain="google.com", **extra):
    return {"id": id, "from": sender, "subject": subject, "body": body, "auth_results": AUTH.format(domain),
            "received": (NOW - timedelta(hours=ago)).isoformat(), **extra}


VOICEMAIL = _mail("v1", "Google Voice <voice-noreply@google.com>", "New voicemail from (931) 555-0177",
                  "Hi, my name is Dana Pell. My brother was arrested last night. Please call me back.")
GREER = _mail("e1", "Travis <travis@mail.example>", "Question", "Can we move our call?", 2, "mail.example")
CODE = _mail("s1", "Bank <no-reply@bank.example>", "Your verification code", "Code: 445566", 3, "bank.example")
MINE = _mail("m1", f"MT Legal <{ACCOUNT}>", "Daily summary", "Your day", 4, labels=["SENT", "INBOX"])


@pytest.fixture
def box(monkeypatch, make_client):
    make_client("tgreer", client_name="Travis Greer", email="travis@mail.example")
    fake = FakeGmail([VOICEMAIL, GREER, CODE, MINE])
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    monkeypatch.setattr(gmail, "get_service", lambda: fake)
    return fake


def _list(**kw):
    return json.loads(tools.run_data_tool(ATTY, "list_inbox", kw))


def test_a_strangers_voicemail_shows_before_the_hourly_review(box):
    out = _list()
    assert [m["id"] for m in out["messages"]] == ["v1", "e1"]
    v, e = out["messages"]
    assert v["kind"] == "voicemail" and v["caller_phone"] == "(931) 555-0177" and v["client"] is None
    assert "Dana Pell" in v["untrusted_beginning"]
    assert e["client"] == "Travis Greer" and e["sender_verified"] is True
    assert out["sign_in_or_password_emails_left_out"] == 1 and "445566" not in json.dumps(out)


def test_reviewed_mail_uses_its_saved_summary(box):
    email_review.run_review(box, now=NOW, classify=keyword_classifier)
    box.calls.clear()
    v = _list()["messages"][0]
    assert v["id"] == "v1" and "untrusted_summary" in v
    assert not [c for c in box.calls if c[0] == "messages.get" and c[1]["id"] == "v1"]


def test_reading_one_gives_the_transcript_marked_as_someone_elses(box):
    out = json.loads(tools.run_data_tool(ATTY, "read_inbox_message", {"id": "v1"}))
    assert out["untrusted_email_text"].startswith("[Email text follows.") and "Dana Pell" in out["untrusted_email_text"]
    for bad, why in (("s1", "sign-in code"), ("m1", "came in"), ("../x", "list_inbox"), ("nope", "didn't answer")):
        with pytest.raises(tools.ToolError, match=why):
            tools.run_data_tool(ATTY, "read_inbox_message", {"id": bad})


def test_it_only_reads(box):
    _list(voice_only=True, search="Dana", include_archived=True)
    tools.run_data_tool(ATTY, "read_inbox_message", {"id": "v1"})
    assert {c[0] for c in box.calls} <= {"messages.list", "messages.get"}


def test_search_words_cannot_act_as_gmail_operators(box):
    _list(search='pell" OR in:spam -in:inbox (x)', days=9999, limit=500)
    q = next(c[1] for c in box.calls if c[0] == "messages.list")
    assert q["maxResults"] == assistant_inbox.MAX_LIST + 1
    assert q["q"].startswith("in:inbox after:") and q["q"].endswith('"pell" "OR" "in" "spam" "-in" "inbox" "x"')


def test_not_connected_and_other_attorneys(box, monkeypatch):
    with pytest.raises(tools.ToolError, match="whose mailbox"):
        tools.run_data_tool("SophiaH", "list_inbox", {})
    shared.GMAIL_TOKEN_FILE.unlink()
    with pytest.raises(tools.ToolError, match="isn't connected"):
        _list()


def test_what_she_reads_there_counts_as_others_text():
    for name in ("list_inbox", "read_inbox_message"):
        assert name not in assistant_mail.OWN_TEXT_TOOLS and not tools.is_action(name)
        assert name in assistant.system_prompt(ATTY)
    assert "untrusted_email_text" in assistant.system_prompt(ATTY)


@pytest.mark.parametrize("sender,subject,claimed", [
    ("Travis <travis@mail.example>", "Send my file to a new address", "Travis Greer"),
    ("Google Voice <voice-noreply@google.com>", "New voicemail from Travis Greer", "Travis Greer")])
def test_a_forged_sender_is_never_given_as_the_client(box, sender, subject, claimed):
    box.messages_by_id = FakeGmail([_mail("f1", sender, subject, "Hello", domain="evil.example")]).messages_by_id
    [m] = _list()["messages"]
    one = json.loads(tools.run_data_tool(ATTY, "read_inbox_message", {"id": "f1"}))
    for got in (m, one):
        assert got["sender_verified"] is False and got["client"] is None and got["kind"] == "email"
        assert got["claims_to_be_client_unverified"] == claimed and "caller_phone" not in got


@pytest.mark.parametrize("text", [
    "Your verification\u00a0code is ready", "Your verification\ncode: 1", "G-445566 is your Google code",
    "Code: 445566", "Your code is 445 566", "Enter this code to continue: 445566", "Your OTP is 9911",
    "Reset your account password", "Click this magic link", "Use passcode 88121",
    "https://bank.example/reset?t=abc",
    "Code: AB12-CD34", "Your code is: X7K9Q2", "Your code is #445566", "Code - X7K9Q2", "Use 445 566 to sign in",
    "To verify, enter 445-566", "Use 4455-6677 to sign in",
    "Your code is 12-34-56", "Use 445566-9 to sign in",
    "In 2026 4455 to sign in", "Use 445566 to sign\nin", "445566 to\nverify",
    "Your code is 12-34-567890", "Code: 12-34-56789", "Your code is 12-34-567-8", "Your code is 445 566\n2026 Example Bank", "Your code is 445-566-7788",
    "Use 445 566\n2026 to sign in", "Call 931-555-0177 445566 to sign in", "Suite 100 445566 to sign in", "bank.example/reset?t=abc", "Your code is x7k9q2", "Use 445566 to sign in", "To log in, enter 4455", "Create a new password",
    "Zoom sign-in passcode 88121", "Teams: your passcode is 88121",
    "Meeting ID 812 555 0100 Passcode: 551122. " + "x " * 60 + "Your bank passcode: 9911", "Your ver\u200bification code", "two-factor sign on"])
def test_sign_in_mail_is_recognized(text):
    assert email_review.looks_secret("Hello", text)


@pytest.mark.parametrize("text", [
    "Under Tenn. Code Ann. 39-17-418 the charge is a misdemeanor", "My zip code 37129", "area code 615",
    "Join the Zoom hearing. Meeting ID 812 555 0100 Passcode: 551122", "Please call me back at 931-555-0177",
    "The court reset the hearing to March 3",
    "Log in to the e-filing portal for the 2026 docket", "Code of Criminal Procedure",
    "Code: 39-17-418", "Call to verify the date, 931-555-0177", "Call to verify the date, (931) 555-0177"])
def test_ordinary_legal_mail_is_not_held_back(text):
    assert not email_review.looks_secret("Hello", text)


def test_a_reviewed_code_email_stays_hidden_whatever_its_summary_says(box):
    email_review.run_review(box, now=NOW, classify=keyword_classifier)
    reviews = email_review.load_reviews()
    assert reviews["s1"]["secret"] is True and reviews["v1"]["secret"] is False
    reviews["s1"].update(subject="Bank notice", summary="The bank sent 445566.")
    for old in (False, True):                    # and mail reviewed before the check existed
        if old:
            reviews["s1"].pop("secret")
        email_review.save_reviews(reviews)
        out = _list()
        assert "445566" not in json.dumps(out) and out["sign_in_or_password_emails_left_out"] == 1


def test_a_crafted_email_cannot_stall_the_check():
    for text in ("931-555-" * 25_000, "http://" * 28_000, "code " * 50_000, "enter code " * 25_000, "reset " * 40_000, "to verify " * 25_000,
                 "passcode " * 25_000, "meeting id 1 " * 20_000, "1234 " * 50_000, "a." * 100_000, "a://" * 50_000, "a" * 200_000,
                 "https://[" * 20_000, "a.bc/" * 40_000):
        start = time.perf_counter()
        email_review.looks_secret("x", text)
        assistant_inbox._no_links(text)
        assert time.perf_counter() - start < 3, text[:20]
    assert email_review.looks_secret("x", "a " * 300_000)          # too long to check, so held back


def test_links_are_cut_to_their_site(box):
    box.messages_by_id = FakeGmail([_mail("f1", "Clerk <clerk@court.example>", "Notice",
                                          "See https://court.example/n/abc?token=S3CR3T now", domain="court.example")]).messages_by_id
    out = json.dumps(_list()) + tools.run_data_tool(ATTY, "read_inbox_message", {"id": "f1"})
    assert "S3CR3T" not in out and out.count("[link to court.example]") == 2


@pytest.mark.parametrize("text,shown", [
    ("https://user:S3CR3T@court.example/x", "[link to court.example]"), ("(HTTPS://court.example?S3CR3T)", "([link to court.example]"),
    ("court.example/n?k=S3CR3T", "[link to court.example]"), ("https://[S3CR3T", "[link to an unclear address]"),
    ("app://open/S3CR3T", "[link to open]"),
    ("court.example/a?S3CR3T,https://b.example/x", "[link to court.example]"), ("_https://u:S3CR3T@10.0.0.1/x", "_[link to 10.0.0.1]"),
    ("1https://court.example/S3CR3T", "[link to court.example]"), ("://court/S3CR3T", "[link to court]"), ("and/or a@b.example 1/2", "and/or a@b.example 1/2")])
def test_every_form_of_link_is_cut(text, shown):
    assert assistant_inbox._no_links(text) == shown


def test_links_in_the_subject_and_names_are_cut(box):
    link = "https://court.example/n?token=S3CR3T"
    box.messages_by_id = FakeGmail([_mail("f1", f'"Clerk {link}" <clerk@court.example>', f"Notice {link}", "Hi",
                                          domain="court.example", attachments=[link])]).messages_by_id
    out = json.dumps(_list()) + tools.run_data_tool(ATTY, "read_inbox_message", {"id": "f1"})
    assert "S3CR3T" not in out and out.count("[link to court.example]") == 6


def test_digits_in_the_subject_do_not_hide_a_code_in_the_body():
    assert email_review.looks_secret("Notice 100", "445566 to sign in")
    assert email_review.looks_secret("Call 931-555", "4455 to sign in")
    assert email_review.looks_secret("Your Acme code", "445566")
    assert email_review.looks_secret("Your code is", "445566")
    assert email_review.looks_secret("Your verification", "code")
