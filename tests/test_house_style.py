"""One drafting style and the firm's fixed details, in every drafting path."""

import io
import types
import zipfile

import shared
from config import Settings
from services import assistant, house_style, prompts, storage, client_files
import blueprints.drafting as drafting


def test_fixed_details_default_when_unset():
    s = Settings(env={})
    assert s.ATTORNEY_BPR == "039446"
    assert s.FIRM_ADDRESS == "611 Commerce Street, Suite 2611; Nashville, TN 37203"
    assert Settings(env={"ATTORNEY_BPR": "111111"}).ATTORNEY_BPR == "111111"


def test_style_guide_has_the_firm_details(monkeypatch):
    monkeypatch.setattr(shared, "ATTORNEY_BPR", "039446")
    monkeypatch.setattr(shared, "FIRM_ADDRESS", "611 Commerce Street, Suite 2611; Nashville, TN 37203")
    g = house_style.style_guide()
    for s in ("BPR No. 039446", "611 Commerce Street, Suite 2611", "Nashville, TN 37203",
              "Phone: ", "Email: ", "Respectfully submitted,", "Sincerely,", "/s/ Madison T. Biggs",
              "no markdown", "letterhead (it is added automatically)", "[TO BE COMPLETED]"):
        assert s in g, s
    assert "[TO BE COMPLETED]" not in house_style.filing_signature()


def test_every_drafting_path_uses_it():
    g = house_style.style_guide()
    assert g in assistant.system_prompt()
    assert g in drafting.drafting_system_prompt()
    assert prompts.draft_prompt("Criminal Defense").endswith(g)
    assert "BPR No. [TO BE COMPLETED]" not in drafting.drafting_system_prompt()
    assert "[CLIENT NAME]" not in prompts.draft_prompt("Criminal Defense")


def test_assistant_points_fee_letters_to_the_engagement_tool():
    assert "use draft_engagement_letter, never save_draft_document" in assistant.system_prompt()


def test_motion_draft_gets_the_client_file(attorney_session, make_client, monkeypatch):
    make_client("testclient", client_name="Evan R. Mercer", court="Davidson County Criminal Court",
                case_no="2026-C-1234", county="Davidson", charges="T.C.A. 39-17-417")
    seen = {}

    def create(**kw):
        seen.update(kw)
        return types.SimpleNamespace(content=[types.SimpleNamespace(text="MOTION")],
                                     usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))
    import blueprints.research as research
    monkeypatch.setattr(research, "get_anthropic_client",
                        lambda: types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))
    r = attorney_session.post("/portal/attorney/research/draft", json={
        "username": "testclient", "motion_type": "Motion to Suppress", "issues": "Stop was prolonged."})
    assert r.get_json()["success"]
    msg = seen["messages"][0]["content"]
    for s in ("Evan R. Mercer", "Davidson County Criminal Court", "2026-C-1234", "39-17-417"):
        assert s in msg, s
    assert "BPR No." in seen["system"]


def test_saved_motion_is_a_word_document(attorney_session, make_client):
    make_client("testclient")
    d = attorney_session.post("/portal/attorney/research/save-draft", json={
        "username": "testclient", "category": "Motions", "motion_type": "Motion to Suppress",
        "filename": "motion_to_suppress_20261216.docx",
        "draft": "IN THE CRIMINAL COURT FOR DAVIDSON COUNTY, TENNESSEE\nCase No. 1\nMOTION TO SUPPRESS\nText."}).get_json()
    assert d["success"] and d["filename"] == "motion_to_suppress_20261216.docx"
    path = shared.CLIENT_FILES_DIR / "testclient" / "documents" / "Motions" / d["filename"]
    xml = zipfile.ZipFile(io.BytesIO(client_files.read_bytes(path))).read("word/document.xml").decode()
    assert "MOTION TO SUPPRESS" in xml and "IN THE CRIMINAL COURT FOR DAVIDSON COUNTY" in xml


# ── Caption table ───────────────────────────────────────────────────────────

def _xml(text):
    from services.docx_writer import text_to_docx
    return zipfile.ZipFile(io.BytesIO(text_to_docx("t", text))).read("word/document.xml").decode()


def test_two_party_caption_becomes_the_parenthesis_table():
    from services.docx_writer import _caption_parts
    court, rows = _caption_parts(["IN THE GENERAL SESSIONS COURT OF DAVIDSON COUNTY, TENNESSEE", "[CIVIL DIVISION]",
                                  "FORSYTHE FIN., LLC,", "Plaintiff,", "v.", "WILLIAM HARRIS,", "Defendant.",
                                  "Docket No. 25-GC19217"])
    assert court == ["IN THE GENERAL SESSIONS COURT OF DAVIDSON COUNTY, TENNESSEE", "[CIVIL DIVISION]"]
    assert [r[0] for r in rows] == ["FORSYTHE FIN., LLC,", "", "Plaintiff,", "", "v.", "", "WILLIAM HARRIS,", "",
                                    "Defendant."]
    assert [r[2] for r in rows].index("Docket No. 25-GC19217") == 4          # beside "v."
    xml = _xml("IN THE CRIMINAL COURT FOR DAVIDSON COUNTY, TENNESSEE\nSTATE OF TENNESSEE,\nv.\nJOHN DOE,\n"
               "Defendant.\nCase No. 2026-C-1\nMOTION TO DISMISS\nBody.")
    assert "<w:tbl>" in xml and xml.count('<w:t xml:space="preserve">)</w:t>') == 7
    assert 'w:val="nil"' in xml and "Case No. 2026-C-1" in xml
    assert xml.index("<w:tbl>") < xml.index("MOTION TO DISMISS")


def test_caption_without_parties_stays_as_before():
    xml = _xml("IN THE CIRCUIT COURT FOR DAVIDSON COUNTY\nCase No. 1\nMOTION TO DISMISS\nBody.")
    assert "<w:tbl>" not in xml


def test_house_style_asks_for_role_lines():
    assert '"Plaintiff,"' in house_style.FORMAT_RULES and "column of \")\"" in house_style.FORMAT_RULES


import pytest


@pytest.mark.parametrize("line", ["Case No. GS1074680", "Case Nos. GS1074680; GS1074679", "Docket No: 25-GC1",
                                  "Warrant Numbers GS1, GS2", "No. 2026-C-1", "Case # 44", "Indictment No. 2026-A-9"])
def test_case_number_variants_go_on_the_right(line):
    from services.docx_writer import _caption_parts
    _, rows = _caption_parts(["IN THE GENERAL SESSIONS COURT OF DAVIDSON COUNTY, TENNESSEE", "DIVISION II",
                              "STATE OF TENNESSEE,", "v.", "JUAN MANUEL MORA,", "Defendant.", line])
    assert line not in [r[0] for r in rows] and [r[2] for r in rows].index(line) == 2


def test_party_names_are_not_mistaken_for_case_numbers():
    from services.docx_writer import _caption_parts
    _, rows = _caption_parts(["IN THE CHANCERY COURT FOR DAVIDSON COUNTY, TENNESSEE", "NOAH SMITH,", "Plaintiff,",
                              "v.", "NOBLE HOMES, LLC,", "Defendant.", "Case No. 26-0001-I"])
    assert [r[0] for r in rows if r[0]] == ["NOAH SMITH,", "Plaintiff,", "v.", "NOBLE HOMES, LLC,", "Defendant."]


# ── Dashboard never waits on Google ─────────────────────────────────────────

@pytest.fixture
def gcal_copy(monkeypatch, tmp_path):
    """Google connected (a token file exists); the background copy starts empty."""
    from services import gcal
    token = tmp_path / "calendar-token.json"
    token.write_text("{}")
    monkeypatch.setattr(shared, "TOKEN_FILE", token, raising=False)
    monkeypatch.setattr(gcal, "GOOGLE_LIBS", True)
    monkeypatch.setattr(gcal, "_cache", {"events": None, "at": 0.0, "error": "", "took": 0.0})
    gcal._first.clear()
    gcal._refreshing.clear()
    return gcal


def test_dashboard_answers_when_google_hangs(attorney_session, make_client, monkeypatch, gcal_copy):
    import threading
    import blueprints.portal_attorney.pages as pages
    release = threading.Event()
    monkeypatch.setattr(gcal_copy, "_fetch_gcal_events_strict", lambda days_ahead=180: release.wait(5) or [])
    monkeypatch.setattr(pages, "DASHBOARD_GOOGLE_BUDGET", 0.2)
    make_client("testclient", next_court_date="2026-12-30")
    try:
        d = attorney_session.get("/portal/attorney/dashboard").get_json()
    finally:
        release.set()
    assert d["google_slow"] is True and any(e["username"] == "testclient" for e in d["calendar"])


def test_dashboard_includes_google_when_it_answers(attorney_session, monkeypatch, gcal_copy):
    monkeypatch.setattr(gcal_copy, "_fetch_gcal_events_strict", lambda days_ahead=180: [
        {"summary": "CLE seminar", "start_date": "2026-12-20", "start_datetime": "", "gcal_id": "g1"}])
    d = attorney_session.get("/portal/attorney/dashboard").get_json()
    assert d["google_slow"] is False and any(e.get("type") == "Event (GCal)" for e in d["calendar"])


def test_dashboard_uses_the_copy_without_waiting_on_google(monkeypatch, gcal_copy):
    import time
    calls = []

    def slow_google(days_ahead=180):
        calls.append(1)
        time.sleep(0.3)
        return [{"summary": "Hearing", "start_date": "2026-12-21", "start_datetime": "", "gcal_id": "g2"}]
    monkeypatch.setattr(gcal_copy, "_fetch_gcal_events_strict", slow_google)
    gcal_copy.refresh_events()                                   # the background refresh
    started = time.monotonic()
    events, slow = gcal_copy.cached_events(wait=6)
    assert time.monotonic() - started < 0.1 and not slow and events[0]["summary"] == "Hearing"
    assert len(calls) == 1                                        # served from the copy


def test_a_failed_refresh_keeps_the_last_good_copy(monkeypatch, gcal_copy):
    monkeypatch.setattr(gcal_copy, "_fetch_gcal_events_strict", lambda days_ahead=180: [
        {"summary": "Kept", "start_date": "2026-12-22", "start_datetime": "", "gcal_id": "g3"}])
    gcal_copy.refresh_events()

    def boom(days_ahead=180):
        raise RuntimeError("google down")
    monkeypatch.setattr(gcal_copy, "_fetch_gcal_events_strict", boom)
    import time
    gcal_copy._cache["at"] = time.time() - gcal_copy.CACHE_FRESH - 1   # due for a refresh, under an hour old
    gcal_copy.refresh_events()
    assert gcal_copy.cached_events()[0][0]["summary"] == "Kept"
    assert gcal_copy._cache["error"] == "RuntimeError"


def test_portal_calendar_changes_refresh_the_copy(monkeypatch, gcal_copy):
    seen = []
    monkeypatch.setattr(gcal_copy, "invalidate_events", lambda: seen.append(1))
    wrapped = gcal_copy._then_refresh(lambda: "ok")
    assert wrapped() == "ok" and seen == [1]
    assert gcal_copy.gcal_delete_event.__wrapped__                # the real ones are wrapped too


def test_token_renewal_has_a_time_limit(monkeypatch):
    from services import gcal
    seen = {}
    class Fake:
        def __call__(self, *a, **kw):
            seen.update(kw)
    monkeypatch.setattr(gcal, "GoogleRequest", Fake, raising=False)
    gcal._TimedGoogleRequest()("https://oauth2.googleapis.com/token", method="POST")
    assert seen["timeout"] == gcal.GOOGLE_TIMEOUT
