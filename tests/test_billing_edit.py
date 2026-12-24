"""Correcting a billing entry's category, description, date and hours."""

from conftest import access_log
from services import billing, storage

ONE = {"date": "2026-10-01", "hours": 1.0, "note": "Call w/ clinet", "category": "Meeting"}
TWO = {"date": "2026-10-02", "hours": 2.0, "note": "Draft motion", "category": "Drafting"}


def _client(make_client, **kw):
    return make_client("ab", billing_log=[dict(ONE), dict(TWO)], hours_billed=3.0,
                       email="ab@example.com", **kw)


def _edit(session, index=0, was=ONE, **changes):
    return session.post("/portal/attorney/billing-entry/edit",
                        json={"username": "ab", "index": index, "was": was, "changes": changes})


def _log():
    return storage.load_client("ab")["billing_log"]


def test_edit_everything_before_billing(attorney_session, make_client):
    _client(make_client)
    d = _edit(attorney_session, category="Phone/Email", note="Call with client",
              date="2026-10-03", hours="1.5").get_json()
    assert d["success"] and d["total_hours"] == 3.5
    assert d["billing_summary"]["unbilled_hours"] == 3.5
    e = _log()[0]
    assert (e["category"], e["note"], e["date"], e["hours"]) == (
        "Phone/Email", "Call with client", "2026-10-03", 1.5)
    assert e["edits"][0]["was"] == ONE and e["edits"][0]["by"] == "Endocide"
    last = access_log("ab")[-1]
    assert last["action"] == "billing_entry_edited" and "Call w/ clinet" in last["detail"]
    assert _log()[1] == TWO


def test_own_category(attorney_session, make_client):
    _client(make_client)
    assert _edit(attorney_session, category="  Jail   visit ").status_code == 200
    assert _log()[0]["category"] == "Jail visit"


def test_billed_time_keeps_its_hours_but_not_its_wording(attorney_session, make_client,
                                                         sent_statement_emails, capsys):
    _client(make_client)
    billing.issue_statement("ab", reason="manual", issued_by="x", notify=False)
    before = billing.load_ledger("ab")["statements"]
    for change in ({"hours": 5}, {"date": "2026-11-01"}):
        r = _edit(attorney_session, 1, TWO, note="New", **change)
        assert r.status_code == 400 and "already on a statement" in r.get_json()["error"]
    assert _log()[1] == TWO
    # The last billed entry: its fingerprint has to follow the new wording.
    assert _edit(attorney_session, 1, TWO, category="Filing", note="Draft and file motion").status_code == 200
    client, ledger = storage.load_client("ab"), billing.load_ledger("ab")
    assert ledger["statements"] == before
    assert "fingerprint mismatch" not in capsys.readouterr().err
    view = billing.client_billing_view(client, ledger)
    assert view["entries"][0]["note"] == "Draft and file motion"
    assert view["entries"][0]["category"] == "Filing"
    assert "edits" not in view["entries"][0]
    assert sent_statement_emails == []


def test_a_changed_entry_is_not_overwritten(attorney_session, make_client):
    _client(make_client)
    assert _edit(attorney_session, 0, TWO, note="x").status_code == 409
    assert _edit(attorney_session, 9, ONE, note="x").status_code == 409
    assert _edit(attorney_session, -2, ONE, note="x").status_code == 409
    assert _edit(attorney_session, 0, {**ONE, "hours": "abc"}, note="x").status_code == 409
    assert _log() == [ONE, TWO]


def test_bad_values(attorney_session, make_client):
    _client(make_client)
    for change in ({"note": " "}, {"category": ""}, {"category": "x" * 41}, {"hours": -1}, {"hours": "nan"},
                   {"hours": "inf"}, {"hours": ""}, {"date": ""}, {"date": "tomorrow"}, {"note": "x" * 5001}):
        assert _edit(attorney_session, **change).status_code == 400, change
    assert _edit(attorney_session, "0", note="x").status_code == 400
    assert _edit(attorney_session, 0, "nope", note="x").status_code == 400
    assert _log() == [ONE, TWO]


def test_saving_without_changes_records_nothing(attorney_session, make_client):
    _client(make_client)
    assert _edit(attorney_session, **ONE).status_code == 200
    assert _log() == [ONE, TWO]


def test_waiting_and_flat_fee_time_stay_unbilled(attorney_session, make_client):
    pending = billing.auto_entry(date="2026-10-04", hours=0.1, note="Upload", category="Other")
    make_client("ab", billing_log=[pending], hours_billed=0.1)
    assert _edit(attorney_session, 0, pending, note="Reviewed upload", hours=0.2).status_code == 200
    e = _log()[0]
    assert e["pending_review"] and e["billable"] is False and e["hours"] == 0.2


def test_only_the_clients_attorney_can_edit(other_attorney_session, client_session, make_client):
    _client(make_client)
    assert _edit(other_attorney_session, note="x").status_code == 404
    assert _edit(client_session, note="x").status_code in (302, 401, 403, 404)
    assert _log() == [ONE, TWO]
