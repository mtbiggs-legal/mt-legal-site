"""Tennessee deadlines: each expected date below was worked out by hand from the rules."""

import json
from datetime import date

import pytest

from services import assistant_tools as tools
from services import deadlines as dl


def due(rule, on, **kw):
    return dl.compute(rule, on, **kw)["due"]


def test_2027_legal_holidays():
    h = dl.holidays(2027)
    assert h[date(2027, 1, 18)] == "Martin Luther King, Jr. Day"
    assert h[date(2027, 2, 15)] == "Washington Day"
    assert h[date(2027, 3, 26)] == "Good Friday"                       # Easter is March 28, 2027
    assert h[date(2027, 5, 31)] == "Memorial Day"
    assert h[date(2027, 6, 18)] == "Juneteenth (observed)"             # June 19 is a Saturday
    assert h[date(2027, 7, 5)] == "Independence Day (observed)"        # July 4 is a Sunday
    assert h[date(2027, 9, 6)] == "Labor Day"
    assert h[date(2027, 10, 11)] == "Columbus Day"
    assert h[date(2027, 11, 11)] == "Veterans' Day"
    assert h[date(2027, 11, 25)] == "Thanksgiving Day"
    assert h[date(2027, 12, 24)] == "Christmas Day (observed)"         # Dec 25 is a Saturday
    assert h[date(2027, 12, 31)] == "New Year's Day (observed)"        # Jan 1, 2028 is a Saturday
    assert date(2027, 11, 26) not in h                                 # day after Thanksgiving: not a holiday


def test_good_friday_2026():
    assert dl.holidays(2026)[date(2026, 4, 3)] == "Good Friday"        # Easter April 5, 2026


def test_plain_thirty_days():
    assert due("civil_answer", "2027-01-04") == "2027-02-03"


def test_last_day_on_a_holiday_moves_to_the_next_day():
    assert due("civil_answer", "2026-12-19") == "2027-01-19"           # Jan 18 is MLK Day


def test_weekend_then_holiday_chain():
    r = dl.compute("civil_answer", "2027-06-03")                       # lands Sat July 3
    assert r["due"] == "2027-07-06"                                    # Sun, then Mon July 5 holiday
    assert any("Jul 5" in s and "legal holiday" in s for s in r["steps"])


def test_mail_adds_three_days():
    assert due("interrogatory_answers", "2027-01-08", served_by_mail=True) == "2027-02-10"


def test_mail_adds_nothing_to_periods_from_entry_of_judgment():
    r = dl.compute("civil_new_trial", "2027-01-04", served_by_mail=True)
    assert r["due"] == "2027-02-03" and any("adds no time" in n for n in r["notes"])


def test_defendant_gets_the_later_of_30_and_45_days():
    assert due("interrogatory_answers", "2027-01-05", summons_served="2027-01-04") == "2027-02-18"
    assert due("admission_responses", "2027-03-01", summons_served="2027-01-04") == "2027-03-31"


def test_admissions_warn_they_are_admitted():
    assert any("ADMITTED" in n for n in dl.compute("admission_responses", "2027-03-01")["notes"])


def test_short_civil_period_counts_back_in_business_days():
    # 5 days before Fri Jan 22, 2027, skipping the weekend and MLK Day (Jan 18).
    assert due("msj_response", "2027-01-22") == "2027-01-14"


def test_long_period_back_from_hearing_lands_on_the_earlier_business_day():
    r = dl.compute("msj_serve_motion", "2027-03-01")                   # 30 days back is Sat Jan 30
    assert r["due"] == "2027-01-29" and any("earlier day" in s for s in r["steps"])


def test_criminal_short_period_skips_good_friday():
    assert due("criminal_motion_notice", "2027-03-31") == "2027-03-23"


def test_criminal_ten_days_is_counted_in_calendar_days():
    assert due("criminal_state_affidavits", "2027-01-04") == "2027-01-14"   # 10 is not under 7


def test_general_sessions_appeal_counts_calendar_days():
    assert due("general_sessions_appeal", "2027-06-28") == "2027-07-08"
    assert due("general_sessions_appeal", "2027-01-08") == "2027-01-19"     # Jan 18 is MLK Day


def test_day_after_thanksgiving_is_a_deadline_unless_marked_closed():
    assert due("notice_of_appeal", "2027-10-27") == "2027-11-26"
    assert due("notice_of_appeal", "2027-10-27", closed_days=["2027-11-26"]) == "2027-11-29"


def test_appeal_notice_carries_its_warnings():
    r = dl.compute("notice_of_appeal", "2027-01-04")
    assert r["citation"] == "Tenn. R. App. P. 4(a)" and "Confirm" in r["verify"]
    assert any("Can't be extended" in n for n in r["notes"])


def test_bad_input():
    with pytest.raises(dl.DeadlineError):
        dl.compute("made_up_rule", "2027-01-04")
    with pytest.raises(dl.DeadlineError):
        dl.compute("civil_answer", "next Tuesday")
    with pytest.raises(dl.DeadlineError):
        dl.compute("civil_answer", "2027-01-04", closed_days=["soon"])


def test_every_rule_has_a_citation_and_computes():
    for key in dl.RULES:
        r = dl.compute(key, "2027-05-03")
        assert r["citation"].startswith("Tenn.") and r["due"]


def test_assistant_tool(clients=None):
    out = json.loads(tools.run_data_tool("Endocide", "calculate_deadline",
                                         {"rule": "civil_answer", "date": "2027-01-04"}))
    assert out["due"] == "2027-02-03"
    with pytest.raises(tools.ToolError):
        tools.run_data_tool("Endocide", "calculate_deadline", {"rule": "x", "date": "2027-01-04"})
    d = next(t for t in tools.tool_definitions() if t["name"] == "calculate_deadline")
    assert set(d["input_schema"]["properties"]["rule"]["enum"]) == set(dl.RULES)
