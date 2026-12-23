"""The must-do checklist on each client's matters."""

import json

import pytest

import shared
from services import matter_checklists as mc, matters, storage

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
