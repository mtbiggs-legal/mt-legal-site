"""Phase 6: calendar events and Gmail drafts from the assistant, only after approval."""

import base64
import copy
import email
import json
import re
from pathlib import Path

import pytest

import shared
from services import assistant, assistant_tools as tools, gcal, gmail, gmail_drafts
from tests.test_assistant import _resp, _script, _tool, clients  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _fresh():
    assistant._conversations.clear()
    yield
    assistant._conversations.clear()


class FakeCalendar:
    def __init__(self):
        self.events, self.n = {}, 0

    def events_(self):
        return self

    # googleapiclient shape: service.events().insert(...).execute()
    def insert(self, calendarId, body):
        self.n += 1
        eid = f"ev{self.n}"
        self.events[eid] = {**body, "id": eid, "status": "confirmed"}
        return _Exec(lambda: {"id": eid})

    def get(self, calendarId, eventId):
        def run():
            if eventId not in self.events:
                raise RuntimeError("404")
            return self.events[eventId]
        return _Exec(run)

    def delete(self, calendarId, eventId):
        return _Exec(lambda: self.events.pop(eventId) and {})

    def update(self, calendarId, eventId, body):
        return _Exec(lambda: self.events.update({eventId: {**body, "id": eventId, "status": "confirmed"}}))

    def list(self, calendarId, privateExtendedProperty, singleEvents, timeMin, maxResults):
        key, value = privateExtendedProperty.split("=")
        return _Exec(lambda: {"items": [copy.deepcopy(e) for e in self.events.values()
                                        if ((e.get("extendedProperties") or {}).get("private") or {}).get(key) == value
                                        and e["start"].get("dateTime", "9") > timeMin[:10]]})


class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


@pytest.fixture
def cal(monkeypatch, tmp_path):
    fake = FakeCalendar()
    token = tmp_path / "calendar-token.json"
    token.write_text("{}")
    monkeypatch.setattr(shared, "TOKEN_FILE", token, raising=False)
    monkeypatch.setattr(gcal, "GOOGLE_LIBS", True)
    monkeypatch.setattr(gcal, "get_calendar_service", lambda: type("S", (), {"events": lambda s: fake})())
    monkeypatch.setattr(gcal, "invalidate_events", lambda: None)
    return fake


class FakeGmail:
    def __init__(self):
        self.drafts_made = []

    def users(self):
        return self

    def drafts(self):
        return self

    def getProfile(self, userId):
        return _Exec(lambda: {"emailAddress": "firm@example.test"})

    def create(self, userId, body):
        self.drafts_made.append(body)
        return _Exec(lambda: {"id": "d1"})


@pytest.fixture
def mail(monkeypatch):
    fake = FakeGmail()
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    monkeypatch.setattr(gmail, "get_service", lambda: fake)
    return fake


def _draft_message(fake):
    raw = fake.drafts_made[0]["message"]["raw"]
    return email.message_from_bytes(base64.urlsafe_b64decode(raw))


# ── Calendar ─────────────────────────────────────────────────────────────────

def test_calendar_event_waits_for_approval_then_is_added(attorney_session, clients, cal, monkeypatch):
    _script(monkeypatch,
            _resp(_tool("add_calendar_event", {"title": "Call with ADA Lee", "date": "2027-01-05",
                                               "time": "14:30", "minutes": 30, "client": "greer"}),
                  stop="tool_use"),
            _resp({"type": "text", "text": "Added."}))
    pend = attorney_session.post("/portal/attorney/assistant/message",
                                 json={"text": "Put a call with ADA Lee on Jan 5 at 2:30"}).get_json()["pending"]
    assert "Tue Jan 5, 2027 at 14:30 for 30 min" in pend[0]["summary"] and cal.events == {}
    attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: True}})
    ev = cal.events["ev1"]
    assert ev["summary"] == "Call with ADA Lee"
    assert ev["start"] == {"dateTime": "2027-01-05T14:30:00", "timeZone": "America/Chicago"}
    assert ev["end"]["dateTime"] == "2027-01-05T15:00:00"
    assert "Travis L. Greer" in ev["description"]
    assert ev["extendedProperties"]["private"]["mtl_source"] == "assistant"


def test_all_day_event(clients, cal):
    tools.run_action("Endocide", "add_calendar_event", {"title": "CLE day", "date": "2027-02-01"})
    assert cal.events["ev1"]["start"] == {"date": "2027-02-01"}


def test_declined_event_is_not_added(attorney_session, clients, cal, monkeypatch):
    _script(monkeypatch, _resp(_tool("add_calendar_event", {"title": "X", "date": "2027-01-05"}), stop="tool_use"),
            _resp({"type": "text", "text": "Ok."}))
    pend = attorney_session.post("/portal/attorney/assistant/message", json={"text": "add"}).get_json()["pending"]
    attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: False}})
    assert cal.events == {}


@pytest.mark.parametrize("bad", [{"title": "", "date": "2027-01-05"}, {"title": "x", "date": "Jan 5"},
                                 {"title": "x", "date": "2027-01-05", "time": "2:30pm"},
                                 {"title": "x", "date": "2027-01-05", "time": "10:00", "minutes": 2000}])
def test_bad_event_input(clients, cal, bad):
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "add_calendar_event", bad)


def test_calendar_not_connected(clients, monkeypatch, tmp_path):
    monkeypatch.setattr(shared, "TOKEN_FILE", tmp_path / "none.json", raising=False)
    with pytest.raises(tools.ToolError, match="isn't connected"):
        tools.prepare_action("Endocide", "add_calendar_event", {"title": "x", "date": "2027-01-05"})


def test_only_events_the_assistant_added_can_be_removed(clients, cal):
    cal.events["mine"] = {"id": "mine", "summary": "Real hearing", "status": "confirmed",
                          "start": {"date": "2027-01-09"}}              # the attorney's own event
    with pytest.raises(tools.ToolError, match="assistant added"):
        tools.prepare_action("Endocide", "remove_calendar_event", {"event_id": "mine"})
    tools.run_action("Endocide", "add_calendar_event", {"title": "Prep", "date": "2027-01-08"})
    card = tools.prepare_action("Endocide", "remove_calendar_event", {"event_id": "ev1"})
    assert "Prep" in card["summary"]
    tools.run_action("Endocide", "remove_calendar_event", {"event_id": "ev1"})
    assert "ev1" not in cal.events and "mine" in cal.events


def test_schedule_shows_ids_of_assistant_events_only(clients, monkeypatch):
    from datetime import date, timedelta
    d = (date.today() + timedelta(days=1)).isoformat()
    monkeypatch.setattr(gcal, "cached_events", lambda wait=0: ([
        {"summary": "Prep", "start_date": d, "start_datetime": "", "gcal_id": "ev1", "added_by_assistant": True},
        {"summary": "Mine", "start_date": d, "start_datetime": "", "gcal_id": "g9", "added_by_assistant": False},
    ], False))
    out = json.loads(tools.get_schedule("Endocide", d, d))["events"]
    by = {e["matter"]: e for e in out if e["type"] == "Google Calendar"}
    assert by["Prep"]["event_id"] == "ev1" and "event_id" not in by["Mine"]


# ── Gmail drafts ─────────────────────────────────────────────────────────────

def test_email_is_drafted_only_after_approval(attorney_session, clients, mail, monkeypatch):
    _script(monkeypatch,
            _resp(_tool("draft_email", {"to": ["ada.lee@da.example.gov"], "subject": "State v. Greer",
                                        "body": "Ms. Lee,\n\nCould we talk Tuesday?\n\nMadison Biggs"}),
                  stop="tool_use"),
            _resp({"type": "text", "text": "Drafted in Gmail."}))
    pend = attorney_session.post("/portal/attorney/assistant/message",
                                 json={"text": "Email the ADA about Tuesday"}).get_json()["pending"]
    s = pend[0]["summary"]
    assert "ada.lee@da.example.gov" in s and "Could we talk Tuesday?" in s and "send it from Gmail" in s
    assert mail.drafts_made == []
    attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: True}})
    msg = _draft_message(mail)
    assert msg["To"] == "ada.lee@da.example.gov" and msg["From"] == "firm@example.test"
    assert msg["Subject"] == "State v. Greer" and "Could we talk Tuesday?" in msg.get_payload()


@pytest.mark.parametrize("to", [["Lee <ada@da.gov>"], ["ada@da.gov?cc=x@evil.com"], ["a@b.com, c@d.com"],
                                ["not-an-email"], [f"p{i}@x.com" for i in range(11)]])
def test_bad_recipients_are_refused(clients, mail, to):
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "draft_email", {"to": to, "subject": "s", "body": "b"})


def test_subject_cannot_inject_headers(clients, mail):
    tools.run_action("Endocide", "draft_email", {"to": ["a@b.com"], "subject": "Hi\r\nBcc: evil@x.com",
                                                 "body": "Body"})
    msg = _draft_message(mail)
    assert msg["Bcc"] is None and msg["Subject"] == "Hi Bcc: evil@x.com"


def test_gmail_not_connected(clients):
    with pytest.raises(tools.ToolError, match="Gmail isn't connected"):
        tools.prepare_action("Endocide", "draft_email", {"to": ["a@b.com"], "subject": "s", "body": "b"})


def test_drafts_module_can_only_create_drafts():
    src = Path(gmail_drafts.__file__).read_text(encoding="utf-8")
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    for forbidden in (".send(", "send_to_self", ".delete(", "trash(", ".modify(", ".update(", "messages()"):
        assert forbidden not in code, forbidden
    assert "drafts().create(" in code


def test_new_actions_are_confirm_first():
    for name in ("add_calendar_event", "remove_calendar_event", "draft_email"):
        assert tools.is_action(name) and name not in tools.DATA_TOOLS
