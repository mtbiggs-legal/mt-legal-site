"""Caseload counts and breakdowns for the assistant (services/caseload.py)."""

import json

import pytest

from evals.assistant_chat import firm
from services import assistant_tools as tools, caseload, matters

ME = "Endocide"


@pytest.fixture
def practice(make_client):
    for rec in firm.clients():
        rec = dict(rec)
        make_client(rec.pop("username"), **rec)


def report(**kw):
    return json.loads(tools.caseload_report(ME, **kw))


def names(out, key="cases"):
    return sorted(c["client"].split()[-1] for c in out[key])


@pytest.mark.parametrize("asked", ["Aggravated Assault", "agg. assault", "aggravated assaults", "AGG ASSAULT"])
def test_counts_a_charge_however_it_is_written(practice, asked):
    out = report(charge=asked)
    assert out["cases_counted"] == 4 and names(out) == ["Baker", "Harlan", "Ortiz", "Patel"]
    assert out["check_these"] == []


def test_archived_and_other_attorneys_clients(practice):
    assert "White" in names(report(charge="aggravated assault", include_closed=True))
    everything = json.dumps(report(include_closed=True)) + json.dumps(report(charge="theft"))
    assert "Pryor" not in everything and "Theft" not in everything and "Shelby" not in everything


def test_filters(practice):
    assert names(report(charge="DUI")) == ["Greer", "Miller"]
    assert names(report(charge="driving under the influence")) == ["Greer", "Miller"]
    out = report(county="Davidson County")
    assert out["cases_counted"] == 5
    assert names(report(charge="aggravated assault", county="davidson")) == ["Ortiz", "Patel"]
    assert names(report(case_type="family law")) == ["Green", "Miller"]
    assert names(report(court="chancery")) == ["Green"]


def test_breakdown(practice):
    out = report()
    assert out["cases_counted"] == out["clients_counted"] == 10
    b = out["breakdown"]
    assert b["practice_area"] == {"Criminal Defense": 7, "Family Law": 2, "Civil Litigation": 1}
    assert b["case_type"]["Civil Litigation — Personal Injury"] == 1
    assert b["county"]["Davidson"] == 5 and sum(b["county"].values()) == 10
    assert b["charge_level"]["felony"] == 3 and b["charge_level"]["(not entered)"] == 3


def test_words_from_two_different_charges_are_not_a_match(make_client):
    make_client("a", client_name="Ann Two", charges="Aggravated Robbery; Simple Assault")
    make_client("b", client_name="Bob Reversed", charges="Assault, aggravated")
    out = report(charge="aggravated assault")
    assert out["cases_counted"] == 0 and names(out, "check_these") == ["Reversed", "Two"]


def test_blank_charges_are_reported_not_ignored(make_client):
    make_client("a", client_name="Ann Issue", charges="", legal_issue="Agg assault at a bar")
    make_client("b", client_name="Bob Empty", charges="", legal_issue="")
    make_client("c", client_name="Cy Civil", case_type="Contract Dispute", charges="")
    out = report(charge="aggravated assault")
    assert out["cases_counted"] == 0
    assert names(out, "check_these") == ["Issue"] and names(out, "missing_info") == ["Empty"]


def test_a_missing_field_is_reported_when_filtering_on_it(practice):
    out = report(charge="aggravated assault", charge_level="felony")
    assert names(out) == ["Harlan", "Ortiz", "Patel"] and names(out, "missing_info") == ["Baker"]


def test_uncounted_charges_are_shown_so_odd_spellings_are_noticed(practice):
    assert report(charge="aggravated assault")["other_charges"]["Simple Assault"] == 1


def test_amounts_are_not_split(make_client):
    make_client("a", client_name="Ann", charges="Vandalism under $1,000, Theft over $10,000")
    assert report()["breakdown"]["charge"] == {"Vandalism under $1,000": 1, "Theft over $10,000": 1}


def test_each_open_matter_is_a_case(make_client):
    make_client("a", client_name="Ann Many", case_type="Criminal Defense", charges="DUI", county="Davidson")
    first = matters.list_for("a")[0]["id"]
    matters.open_matter("a", {"title": "Divorce", "case_type": "Family Law — Divorce", "county": "Wilson"})
    out = report()
    assert out["cases_counted"] == 2 and out["clients_counted"] == 1
    assert out["breakdown"]["county"] == {"Davidson": 1, "Wilson": 1}
    matters.close("a", first)
    assert report()["breakdown"]["practice_area"] == {"Family Law": 1}
    assert report(include_closed=True)["cases_counted"] == 2


def test_charges_stay_with_their_own_matter(make_client):
    make_client("a", client_name="Ann Many", case_type="Criminal Defense", charges="DUI", charge_level="misdemeanor")
    first = matters.list_for("a")[0]["id"]
    new = matters.open_matter("a", {"title": "Divorce", "case_type": "Family Law — Divorce"})
    out = report(charge="DUI")
    assert out["cases_counted"] == 1 and out["cases"][0]["case_type"] == "Criminal Defense"
    matters.close("a", first)
    assert report(charge="DUI")["cases_counted"] == 0       # the open case is the divorce
    from services import storage
    assert storage.load_client("a")["charges"] == ""
    matters.switch("a", first)
    c = storage.load_client("a")
    assert (c["charges"], c["charge_level"]) == ("DUI", "misdemeanor")
    matters.switch("a", new["id"])
    assert storage.load_client("a")["charges"] == ""


def test_matters_saved_before_this_keep_the_charges_on_file(make_client):
    from services import db, storage
    make_client("a", client_name="Ann", charges="DUI")
    first = matters.list_for("a")[0]
    second = matters.open_matter("a", {"title": "Second"})
    storage.update_client_field_atomic("a", "charges", "Theft")
    old = {k: v for k, v in first.items() if k in matters.FIELDS and k not in ("charges", "charge_level")}
    with db.transaction() as c:                             # a row from the earlier version
        c.execute("UPDATE matters SET data = ? WHERE id = ?", (matters._enc(old), first["id"]))
    matters.switch("a", first["id"])
    assert second and storage.load_client("a")["charges"] == "Theft"


def test_a_report_never_changes_records(make_client):
    from services import storage
    make_client("a", client_name="Ann")
    before = storage.load_client("a")
    report()
    assert storage.load_client("a") == before


def test_a_charge_with_no_words_is_refused(practice):
    with pytest.raises(tools.ToolError):
        report(charge="...")


def test_find_clients_understands_abbreviations(practice):
    found = json.loads(tools.find_clients(ME, "aggravated assault"))
    assert "Maria Ortiz" in [c["client"] for c in found["clients"]]
    assert json.loads(tools.find_clients(ME, "agg assault"))["count"] == 4
    assert json.loads(tools.find_clients(ME, "gre"))["count"] == 2      # partial names still work


def test_the_assistant_has_the_tool():
    assert "caseload_report" in {d["name"] for d in tools.tool_definitions()}
    assert not tools.is_action("caseload_report")
    assert caseload.words("Agg. Assault") == ["aggravated", "assault"]
