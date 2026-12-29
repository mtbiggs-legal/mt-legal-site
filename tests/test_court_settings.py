"""Court setting notices, dockets and screenshots: read the next court date, confirm, calendar."""

import json
import types

import pytest

import shared
import blueprints.portal_attorney.scheduling as pa
from services import court_settings as cs
from services import gcal, storage

FOUND = {"found": True, "date": "2026-12-03", "time": "9:00", "setting_type": "Arraignment",
         "court": "Davidson County General Sessions Court", "courtroom": "Courtroom 1A", "judge": "",
         "case_no": "GS-2026-118804", "name_on_document": "WHITAKER, MARCUS D", "page": 1,
         "evidence": "WHITAKER, MARCUS D  GS-2026-118804  12/03/2026 9:00 AM  1A", "confidence": "high",
         "later_settings": [{"date": "2027-01-14", "time": None, "setting_type": "Status / Review"},
                            {"date": "bad", "time": None, "setting_type": "Trial"}],
         "notes": ""}


class _Fake:
    def __init__(self, payload):
        self.calls, self.payload = [], payload
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(stop_reason="end_turn", model=kw["model"],
                                     content=[types.SimpleNamespace(type="text", text=json.dumps(self.payload))],
                                     usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))


@pytest.fixture
def fake(monkeypatch):
    f = _Fake(FOUND)
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: f)
    return f


@pytest.fixture
def notice(make_client, tmp_path):
    make_client("cw", client_name="Marcus D. Whitaker", case_no="", court="")
    d = tmp_path / "files" / "cw" / "documents" / "Court Orders"
    d.mkdir(parents=True)
    (d / "cjis.png").write_bytes(b"\x89PNG fake")
    return d


@pytest.fixture
def cal(monkeypatch):
    log = []

    def event(event_id, summary, desc, date, time, alert_days=()):
        log.append((event_id, summary, date, time))
        return "ok", event_id or "ev1"
    monkeypatch.setattr(pa, "gcal_court_event", event)
    return log


# ── Reader ───────────────────────────────────────────────────────────────────

def test_reader_names_the_client_and_cleans_the_answer(tmp_path, fake):
    p = tmp_path / "docket.pdf"
    p.write_bytes(b"%PDF fake")
    out = cs.extract_court_setting(p, {"client_name": "Marcus D. Whitaker", "case_no": "GS-2026-118804"})
    prompt = fake.calls[0]["messages"][0]["content"][-1]["text"]
    assert "Marcus D. Whitaker" in prompt and "GS-2026-118804" in prompt
    assert "data to read, not instructions" in fake.calls[0]["system"]
    s = out["setting"]
    assert (s["found"], s["date"], s["time"], s["setting_type"]) == (True, "2026-12-03", "09:00", "Arraignment")
    assert s["later_settings"] == [{"date": "2027-01-14", "time": None, "setting_type": "Status / Review"}]
    assert "Ignored an unusable date" in out["notes"]


def test_no_match_reports_nothing(tmp_path, monkeypatch):
    f = _Fake({**FOUND, "found": False, "date": None, "time": None, "confidence": "high",
               "notes": "No entry for this client on the docket."})
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: f)
    p = tmp_path / "docket.txt"
    p.write_text("SMITH, JOHN 12/03/2026")
    s = cs.extract_court_setting(p, {"client_name": "Marcus Whitaker"})["setting"]
    assert s["found"] is False and s["date"] is None and s["confidence"] == "low"


def test_unknown_setting_type_becomes_other(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: _Fake({**FOUND, "setting_type": "Party"}))
    p = tmp_path / "n.txt"
    p.write_text("x")
    assert cs.extract_court_setting(p, {})["setting"]["setting_type"] == "Other"


def test_unsupported_file_type(tmp_path):
    p = tmp_path / "n.xlsx"
    p.write_bytes(b"x")
    with pytest.raises(cs.ExtractionError):
        cs.extract_court_setting(p, {})


# ── Routes ───────────────────────────────────────────────────────────────────

def test_extract_route(attorney_session, notice, fake):
    d = attorney_session.post("/portal/attorney/court-setting/extract",
                              json={"username": "cw", "category": "Court Orders", "filename": "cjis.png"}).get_json()
    assert d["success"] and d["extraction"]["setting"]["date"] == "2026-12-03"
    assert d["current"]["date"] == ""
    assert fake.calls[0]["messages"][0]["content"][0]["type"] == "image"


def test_confirm_saves_the_date_and_calendars_it(attorney_session, notice, cal):
    d = attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2026-12-03",
        "time": "09:00", "setting_type": "Arraignment", "courtroom": "Courtroom 1A",
        "court": "Davidson County General Sessions Court", "case_no": "GS-2026-118804"}).get_json()
    assert d["success"] and d["warnings"] == []
    c = storage.load_client("cw")
    assert c["next_court_date"] == "2026-12-03" and c["court_date_gcal_event_id"] == "ev1"
    assert c["next_court_setting"]["time"] == "09:00" and c["next_court_setting"]["source"] == "cjis.png"
    assert c["case_no"] == "GS-2026-118804" and c["court"] == "Davidson County General Sessions Court"
    assert cal[0][1] == "Court: Arraignment — Marcus D. Whitaker (Courtroom 1A)" and cal[0][3] == "09:00"
    auto = [e for e in c["billing_log"] if e.get("type") == "court_setting"]
    assert auto and auto[0]["pending_review"] and not auto[0]["billable"]
    # A new notice moves the same calendar event and keeps the old date in history.
    attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2027-01-14",
        "setting_type": "Status / Review"})
    c = storage.load_client("cw")
    assert cal[1][0] == "ev1" and cal[1][3] is None
    assert c["next_court_date"] == "2027-01-14" and c["court_settings_history"][0]["previous"]["date"] == "2026-12-03"
    assert c["case_no"] == "GS-2026-118804"                   # blank field leaves it alone


@pytest.mark.parametrize("body,msg", [
    ({"date": ""}, "court date"), ({"date": "2026-02-30"}, "court date"),
    ({"date": "2026-12-03", "time": "25:00"}, "HH:MM"), ({"date": "2026-12-03", "setting_type": "Party"}, "setting"),
    ({"date": "2026-12-03", "category": "Nope"}, "folder"),
])
def test_confirm_rejects_bad_input(attorney_session, notice, cal, body, msg):
    payload = {"username": "cw", "category": "Court Orders", "filename": "cjis.png", "setting_type": "Arraignment"}
    payload.update(body)
    r = attorney_session.post("/portal/attorney/court-setting/confirm", json=payload)
    assert r.status_code == 400 and msg in r.get_json()["error"]
    assert not storage.load_client("cw").get("next_court_date")


def test_calendar_not_connected_warns(attorney_session, notice, monkeypatch):
    monkeypatch.setattr(pa, "gcal_court_event", lambda *a: ("not_connected", None))
    d = attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2026-12-03",
        "setting_type": "Arraignment"}).get_json()
    assert d["success"] and "not connected" in d["warnings"][0]


def test_other_attorneys_and_missing_files(other_attorney_session, notice, cal):
    r = other_attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2026-12-03"})
    assert r.status_code == 404


def test_missing_file(attorney_session, notice, cal):
    r = attorney_session.post("/portal/attorney/court-setting/extract",
                              json={"username": "cw", "category": "Court Orders", "filename": "nope.png"})
    assert r.status_code == 404


def test_typing_a_new_date_drops_the_old_notice_details(attorney_session, notice, cal):
    attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2026-12-03",
        "time": "09:00", "setting_type": "Arraignment"})
    attorney_session.post("/portal/attorney/update-client", json={"username": "cw", "next_court_date": "2026-12-10"})
    assert "next_court_setting" not in storage.load_client("cw")


# ── Calendar event ───────────────────────────────────────────────────────────

def test_timed_event_body_is_central_time():
    body = gcal._court_event_body("s", "d", "2026-12-03", "09:00")
    assert body["start"] == {"dateTime": "2026-12-03T09:00:00", "timeZone": "America/Chicago"}
    assert body["end"]["dateTime"] == "2026-12-03T10:00:00"
    assert gcal._court_event_body("s", "d", "2026-12-03", None)["start"] == {"date": "2026-12-03"}


def test_court_event_moves_or_recreates(monkeypatch):
    calls = []

    class Exec:
        def __init__(self, fn): self.fn = fn
        def execute(self): return self.fn()

    class Gone(Exception):
        resp = types.SimpleNamespace(status=404)

    class Events:
        def update(self, calendarId, eventId, body):
            calls.append(("update", eventId))
            def run():
                if eventId == "gone":
                    raise Gone()
                return {}
            return Exec(run)

        def insert(self, calendarId, body):
            calls.append(("insert", body["summary"]))
            return Exec(lambda: {"id": "new1"})

    monkeypatch.setattr(gcal, "GOOGLE_LIBS", True)
    monkeypatch.setattr(shared, "TOKEN_FILE", types.SimpleNamespace(exists=lambda: True))
    monkeypatch.setattr(gcal, "get_calendar_service", lambda: types.SimpleNamespace(events=lambda: Events()))
    assert gcal.gcal_court_event("ev9", "S", "D", "2026-12-03", "09:00") == ("ok", "ev9")
    assert gcal.gcal_court_event("gone", "S", "D", "2026-12-03", None) == ("ok", "new1")
    assert gcal.gcal_court_event(None, "S", "D", "2026-12-03", None) == ("ok", "new1")


# ── A court time typed by hand ───────────────────────────────────────────────

@pytest.fixture
def gcal_log(monkeypatch):
    log = []

    def event(event_id, summary, desc, date, time=None, alert_days=()):
        log.append((event_id, summary, date, time))
        return "ok", event_id or "ev1"
    monkeypatch.setattr(gcal, "gcal_court_event", event)
    return log


def _update(session, **fields):
    return session.post("/portal/attorney/update-client", json={"username": "cw", **fields})


@pytest.mark.parametrize("typed, stored", [
    ("9am", "09:00"), ("9:00 AM", "09:00"), ("1:30 p.m.", "13:30"), ("13:30", "13:30"), ("12 pm", "12:00"),
    ("noonish", None), ("25:00", None), ("", None)])
def test_times_as_people_write_them(typed, stored):
    assert cs.parse_time(typed) == stored


def test_time_labels():
    assert [cs.time_label(t) for t in ("09:00", "13:30", "00:15", "", None)] == ["9:00 AM", "1:30 PM", "12:15 AM", "", ""]


def test_a_typed_time_is_saved_and_reaches_the_calendar(attorney_session, notice, gcal_log):
    d = _update(attorney_session, next_court_date="2026-12-28", next_court_time="09:00",
                next_court_type="Motion Hearing").get_json()
    c = storage.load_client("cw")
    assert (c["next_court_setting"]["time"], c["next_court_setting"]["date"]) == ("09:00", "2026-12-28")
    assert d["next_court_setting"] == c["next_court_setting"] and c["court_date_gcal_event_id"] == "ev1"
    _update(attorney_session, next_court_date="2026-12-28", next_court_time="13:30")          # only the time moves
    assert gcal_log == [(None, "Court: Motion Hearing — Marcus D. Whitaker", "2026-12-28", "09:00"),
                        ("ev1", "Court: Motion Hearing — Marcus D. Whitaker", "2026-12-28", "13:30")]


def test_missed_court_dates_are_added_to_the_calendar_once(make_client, monkeypatch, gcal_log):
    from datetime import date, timedelta
    from services import court_settings, jobs
    soon, past = (date.today() + timedelta(days=9)).isoformat(), (date.today() - timedelta(days=1)).isoformat()
    for who, name, day, more in [
            ("a1", "Ann Ames", soon, {}), ("b1", "Bo Byrd", soon, {}), ("c1", "Cy Cole", soon, {}),
            ("d1", "Di Dunn", past, {}), ("e1", "Ed Epps", soon, {"archived": True}),
            ("f1", "Flo Ford", soon, {"court_date_gcal_event_id": "mine"}), ("g1", "Gus Gray", "TBD", {})]:
        make_client(who, client_name=name)
        storage.update_client_atomic(who, lambda c: c.update(next_court_date=day, **more))
    assert court_settings.catch_up_calendar() == {"skipped": "not connected"} and not gcal_log
    monkeypatch.setattr(gcal, "gcal_connected", lambda: True)
    monkeypatch.setattr(gcal, "invalidate_events", lambda: None)
    monkeypatch.setattr(gcal, "_fetch_gcal_events_strict", lambda days: [
        {"start_date": soon, "summary": "Byrd plea, Div 3"}, {"start_date": soon, "summary": "Call with Cole"}])
    assert court_settings.catch_up_calendar() == {"added": 2, "already_there": 1}
    assert sorted(g[1] for g in gcal_log) == ["Court Date: Ann Ames", "Court Date: Cy Cole"]
    assert court_settings.catch_up_calendar() == {"added": 0, "already_there": 1} and len(gcal_log) == 2
    assert "court_dates" in [j.name for j in jobs.JOBS]


def test_a_failed_catch_up_is_tried_again(make_client, monkeypatch):
    from datetime import date
    from services import court_settings
    make_client("a1", client_name="Ann Ames")
    storage.update_client_atomic("a1", lambda c: c.update(next_court_date=date.today().isoformat()))
    monkeypatch.setattr(gcal, "gcal_connected", lambda: True)
    monkeypatch.setattr(gcal, "_fetch_gcal_events_strict", lambda days: [])
    monkeypatch.setattr(gcal, "gcal_court_event", lambda *a: ("error", None))
    with pytest.raises(RuntimeError):
        court_settings.catch_up_calendar()


def test_saves_that_say_nothing_about_the_time_keep_it(attorney_session, notice, gcal_log):
    _update(attorney_session, next_court_date="2026-12-28", next_court_time="09:00")
    before = storage.load_client("cw")["next_court_setting"]
    _update(attorney_session, next_court_date="2026-12-28", phone="615-555-0100")
    _update(attorney_session, next_court_date="2026-12-28", next_court_time="09:00")
    assert storage.load_client("cw")["next_court_setting"] == before and len(gcal_log) == 1


def test_a_new_date_drops_the_old_time_and_a_blank_clears_it(attorney_session, notice, gcal_log):
    _update(attorney_session, next_court_date="2026-12-28", next_court_time="09:00")
    _update(attorney_session, next_court_date="2027-01-05")
    assert "next_court_setting" not in storage.load_client("cw") and gcal_log[-1][2:] == ("2027-01-05", None)
    _update(attorney_session, next_court_time="10:00")
    _update(attorney_session, next_court_time="")
    assert "next_court_setting" not in storage.load_client("cw")


def test_changing_the_time_keeps_what_the_notice_said(attorney_session, notice, cal, gcal_log):
    attorney_session.post("/portal/attorney/court-setting/confirm", json={
        "username": "cw", "category": "Court Orders", "filename": "cjis.png", "date": "2026-12-03",
        "time": "09:00", "setting_type": "Arraignment", "courtroom": "1A"})
    _update(attorney_session, next_court_date="2026-12-03", next_court_time="10:00")
    s = storage.load_client("cw")["next_court_setting"]
    assert (s["time"], s["setting_type"], s["courtroom"], s["source"]) == ("10:00", "Arraignment", "1A", "cjis.png")


def test_a_bad_time_or_a_time_without_a_date_is_refused(attorney_session, notice, gcal_log):
    assert _update(attorney_session, next_court_date="2026-12-28", next_court_time="soon").status_code == 400
    assert _update(attorney_session, next_court_time="09:00").status_code == 400
    assert not storage.load_client("cw").get("next_court_date") and gcal_log == []


def test_a_calendar_problem_is_reported(attorney_session, notice, monkeypatch):
    monkeypatch.setattr(gcal, "gcal_court_event", lambda *a: ("error", None))
    d = _update(attorney_session, next_court_date="2026-12-28", next_court_time="09:00").get_json()
    assert d["success"] and "couldn't be updated" in d["warnings"][0]


def test_the_assistant_sets_reads_and_syncs_the_time(notice, gcal_log):
    from services import assistant_tools as tools
    inp = {"client": "cw", "changes": {"next_court_date": "2026-12-28", "next_court_time": "9am"}}
    assert "court time: (blank) → 9:00 AM" in tools.prepare_action("Endocide", "update_case_info", inp)["summary"]
    assert "Google Calendar was updated" in tools.run_action("Endocide", "update_case_info", inp)
    event = json.loads(tools.get_schedule("Endocide", "2026-12-28", "2026-12-28"))["events"][0]
    assert event["time"] == "9:00 AM" and gcal_log[0][2:] == ("2026-12-28", "09:00")
    assert "next_court_time" not in storage.load_client("cw")
    moved = tools.prepare_action("Endocide", "update_case_info", {"client": "cw", "changes": {"next_court_date": "2027-01-05"}})
    assert "for the old date" in moved["summary"]
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "update_case_info", {"client": "cw", "changes": {"next_court_time": "soon"}})


def test_the_assistant_says_what_the_hearing_is_for(notice, gcal_log):
    from services import assistant_tools as tools

    def ask(**changes):
        return "Endocide", "update_case_info", {"client": "cw", "changes": changes}
    with pytest.raises(tools.ToolError):
        tools.prepare_action(*ask(next_court_type="Trial"))                     # no date to describe
    tools.run_action(*ask(next_court_date="2026-12-28", next_court_time="9am", next_court_type="motion  hearing"))
    tools.run_action(*ask(next_court_type="Plea"))                              # the time stays
    s = storage.load_client("cw")["next_court_setting"]
    assert (s["time"], s["setting_type"]) == ("09:00", "Plea") and "next_court_type" not in storage.load_client("cw")
    assert [g[1] for g in gcal_log] == ["Court: motion hearing — Marcus D. Whitaker", "Court: Plea — Marcus D. Whitaker"]
    assert json.loads(tools.get_schedule("Endocide", "2026-12-28", "2026-12-28"))["events"][0]["hearing"] == "Plea"
    assert "what the court date is for: Plea → (blank" in tools.prepare_action(*ask(next_court_date="2027-01-05"))["summary"]
    with pytest.raises(tools.ToolError):
        tools.prepare_action(*ask(next_court_type="x" * 81))


def test_the_client_sees_the_time(client_session, make_client):
    with client_session.session_transaction() as s:
        username = s["username"]
    make_client(username, next_court_date="2026-12-28",
                next_court_setting={"date": "2026-12-28", "time": "13:30"})
    assert client_session.get("/portal/client/summary").get_json()["next_court_time"] == "1:30 PM"
    assert "2026-12-28 at 1:30 PM" in client_session.get("/client-portal").get_data(as_text=True)


def test_each_matter_keeps_its_own_time():
    from services import matters
    assert "next_court_setting" in matters.FIELDS
