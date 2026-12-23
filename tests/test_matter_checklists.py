"""The must-do checklist on each client's matters."""

import json

import pytest

import shared
from services import assistant_tools as tools, matter_checklists as mc, matters, storage

URL = "/portal/attorney/matter-checklist"


def _get(session, username="testclient"):
    return session.get(f"{URL}/{username}").get_json()["checklist"]


def _post(session, view, **change):
    return session.post(URL, json={"username": "testclient", "matter": view["matter"],
                                   "track": view["track"], **change})


@pytest.mark.parametrize("case_type, track", [
    ("Criminal Defense", "criminal"), ("Criminal Defense — DUI", "criminal"), ("Estate Planning", "estate"),
    ("Simple will", "estate"), ("Crypto Trust Planning", "crypto_trust"), ("Crypto Estate Planning", "crypto_trust"),
    ("Real Estate", ""), ("DeFi / Crypto Law", ""), ("Crypto LLC Formation", ""), ("Family Law — Divorce", ""), ("", ""), (None, ""),
])
def test_case_type_picks_the_list(case_type, track):
    assert mc.track_for(case_type) == track


def test_lists_are_complete():
    assert {k: len(v[1]) for k, v in mc.TRACKS.items()} == {"criminal": 10, "estate": 8, "crypto_trust": 10}
    for track, (_, steps) in mc.TRACKS.items():
        assert len({s[0] for s in steps}) == len(steps) and all(s[1] and s[2] for s in steps), track


def test_check_note_and_uncheck(attorney_session, make_client):
    make_client(case_type="Criminal Defense")
    view = _get(attorney_session)
    assert view["track"] == "criminal" and not any(i["status"] for i in view["items"])
    _post(attorney_session, view, key="contact", status="done")
    d = _post(attorney_session, view, key="contact", note="  Called the jail  ").get_json()
    item = next(i for i in d["checklist"]["items"] if i["key"] == "contact")
    assert (item["status"], item["note"], item["by"]) == ("done", "Called the jail", "Endocide") and item["at"]
    _post(attorney_session, view, key="contact", status="")
    item = next(i for i in _get(attorney_session)["items"] if i["key"] == "contact")
    assert (item["status"], item["at"], item["by"], item["note"]) == ("", "", "", "Called the jail")
    _post(attorney_session, view, key="offers", status="na")
    assert next(i for i in _get(attorney_session)["items"] if i["key"] == "offers")["status"] == "na"


def test_each_matter_has_its_own(attorney_session, make_client):
    make_client(case_type="Criminal Defense")
    first = _get(attorney_session)
    _post(attorney_session, first, key="open", status="done")
    matters.open_matter("testclient", {"title": "Will", "case_type": "Estate Planning"})
    second = _get(attorney_session)
    assert second["track"] == "estate" and second["matter"] != first["matter"]
    assert not any(i["status"] for i in second["items"])
    # A page still showing the first matter saves to the first matter.
    assert _post(attorney_session, first, key="contact", status="done").status_code == 200
    assert not any(i["status"] for i in _get(attorney_session)["items"])
    matters.switch("testclient", first["matter"])
    assert [i["key"] for i in _get(attorney_session)["items"] if i["status"]] == ["open", "contact"]


def test_changing_the_list_keeps_the_work(attorney_session, make_client):
    make_client(case_type="DeFi / Crypto Law")
    view = _get(attorney_session)
    assert view["track"] == "" and view["items"] == []
    view = _post(attorney_session, view, track="crypto_trust").get_json()["checklist"]
    _post(attorney_session, view, key="holdings", status="done")
    other = _post(attorney_session, view, track="estate").get_json()["checklist"]
    assert other["track"] == "estate" and not any(i["status"] for i in other["items"])
    # A page still showing the old list is told so, and nothing is saved.
    assert _post(attorney_session, view, key="draft", status="done").status_code == 400
    back = _post(attorney_session, view, track="crypto_trust").get_json()["checklist"]
    assert [i["key"] for i in back["items"] if i["status"]] == ["holdings"]


def test_started_list_stays_when_the_case_type_changes(attorney_session, make_client):
    make_client(case_type="Criminal Defense")
    _post(attorney_session, _get(attorney_session), key="open", status="done")
    storage.update_client_field_atomic("testclient", "case_type", "Other")
    assert _get(attorney_session)["track"] == "criminal"


@pytest.mark.parametrize("change", [
    {"key": "nope", "status": "done"}, {"key": "open", "status": "maybe"}, {"key": "open", "status": ["done"]},
    {"key": "open", "note": "x" * 1001}, {"track": "nope"}, {"matter": "m_other", "key": "open", "status": "done"},
    {"matter": "", "key": "open", "status": "done"},
])
def test_bad_input_is_refused(attorney_session, make_client, change):
    make_client(case_type="Criminal Defense")
    r = _post(attorney_session, _get(attorney_session), **change)
    assert r.status_code == 400 and r.get_json()["error"]
    assert not any(i["status"] or i["note"] for i in _get(attorney_session)["items"])


def test_private_and_encrypted(attorney_session, make_client):
    make_client(case_type="Criminal Defense")
    _post(attorney_session, _get(attorney_session), key="open", note="SECRET-NOTE")
    path = shared.CLIENT_FILES_DIR / "testclient" / ".private" / "matter-checklists.json"
    assert b"SECRET-NOTE" not in path.read_bytes()
    assert "SECRET-NOTE" not in json.dumps(storage.load_client("testclient"), default=str)


def test_unreadable_file_is_never_saved_over(attorney_session, make_client):
    make_client(case_type="Criminal Defense")
    view = _get(attorney_session)
    path = shared.CLIENT_FILES_DIR / "testclient" / ".private" / "matter-checklists.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"damaged")
    assert attorney_session.get(f"{URL}/testclient").status_code == 400
    assert _post(attorney_session, view, key="open", status="done").status_code == 400
    assert path.read_bytes() == b"damaged"


def test_only_the_clients_attorney(attorney_session, make_client, client):
    make_client(case_type="Criminal Defense")
    view = _get(attorney_session)
    with attorney_session.session_transaction() as s:
        s["username"] = "SophiaH"
    assert attorney_session.get(f"{URL}/testclient").status_code == 404
    assert _post(attorney_session, view, key="open", status="done").status_code == 404
    with attorney_session.session_transaction() as s:
        s.update(username="testclient", role="client")
    assert attorney_session.get(f"{URL}/testclient").status_code != 200
    assert _post(attorney_session, view, key="open", status="done").status_code != 200


def test_page_has_the_card_and_case_types(attorney_session):
    page = attorney_session.get("/attorney-portal").get_data(as_text=True)
    assert 'id="mc-card"' in page and "attorney_checklist.js" in page
    assert page.count('<option value="Crypto Trust Planning">Crypto') == 2


# ── Alley ────────────────────────────────────────────────────────────────────

def _read(client=""):
    return json.loads(tools.get_matter_checklist("Endocide", client))


def _update(**inp):
    summary = tools._prep_matter_steps("Endocide", {"client": "testclient", **inp})[-1]
    return summary, tools._run_matter_steps("Endocide", {"client": "testclient", **inp})


def test_alley_reads_and_updates(make_client):
    make_client(case_type="Criminal Defense")
    summary, result = _update(steps=["open", "deadlines"], status="done")
    assert "Test Client" in summary and "Check off: Conflict check" in summary
    assert result.startswith("Saved. 2 of 10 done.") and "Still open: Private client contact made" in result
    _update(steps=["offers"], status="doesnt_apply")
    got = _read("testclient")
    assert got["progress"] == "2 of 9 done" and got["checklist"] == "criminal"
    assert [s["step"] for s in got["steps"] if s["status"] == "done"] == ["open", "deadlines"]
    _update(steps=["open"], status="not_done")
    assert _read("testclient")["progress"] == "1 of 9 done"


def test_alley_adds_to_a_note_and_never_replaces_it(make_client):
    make_client(case_type="Criminal Defense")
    m = mc.view("testclient")["matter"]
    mc.set_step("testclient", m, "criminal", "contact", "Endocide", note="My own note")
    _update(steps=["contact"], note="Left a voicemail")
    item = next(s for s in _read("testclient")["steps"] if s["step"] == "contact")
    assert item["note"] == "My own note\nLeft a voicemail" and item["status"] == "not_done"
    with pytest.raises(tools.ToolError):
        _update(steps=["contact"], note="x" * 995)


def test_alley_picks_a_list(make_client):
    make_client(case_type="DeFi / Crypto Law")
    assert _read("testclient")["checklist"] == "none chosen"
    with pytest.raises(tools.ToolError):
        _update(steps=["holdings"], status="done")
    summary, result = _update(checklist="crypto_trust", steps=["holdings"], status="done", note="Two wallets")
    assert "Use the crypto trust checklist" in summary and result.startswith("Saved. 1 of 10 done.")
    _update(checklist="estate")
    assert _read("testclient")["checklist"] == "estate"


@pytest.mark.parametrize("inp", [
    {}, {"steps": []}, {"steps": ["open"]}, {"steps": ["holdings"], "status": "done"}, {"status": "done"},
    {"steps": ["open"], "status": "finished"}, {"steps": ["open", "contact"], "note": "both"},
    {"checklist": "divorce", "steps": ["open"], "status": "done"}, {"checklist": "criminal"},
])
def test_alley_is_told_what_is_wrong(make_client, inp):
    make_client(case_type="Criminal Defense")
    with pytest.raises(tools.ToolError):
        _update(**inp)


def test_alley_looks_across_clients_without_writing(make_client):
    make_client(case_type="Criminal Defense")
    make_client("two", client_name="Second Person", case_type="Family Law — Divorce")
    _update(steps=["open"], status="done")
    before = storage.client_revs()
    got = _read()
    assert storage.client_revs() == before
    (row,) = got["clients"]
    assert row["client"] == "Test Client" and row["progress"] == "1 of 10 done" and "open" not in row["not_done"]
    assert got["no_checklist_chosen"] == ["Second Person"] and got["step_labels"]["criminal"]["preserve"]


def test_alley_changes_wait_for_confirmation_and_reach_open_pages(make_client):
    from services import audit, live
    make_client(case_type="Criminal Defense")
    assert tools.is_action("update_matter_checklist") and not tools.is_action("get_matter_checklist")
    mc.view("testclient")
    attorney, client = live.client_rev("testclient"), live.client_rev("testclient", client_view=True)
    _update(steps=["open"], status="done")
    assert live.client_rev("testclient") != attorney
    assert live.client_rev("testclient", client_view=True) == client        # nothing for the client to notice
    assert any(e["action"] == "matter_checklist" for e in audit.for_client("testclient"))
