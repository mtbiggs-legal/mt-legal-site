"""The attorney's Documents page: one list, folders grouped into types, private drafts."""

import shared
from services import client_files


def test_every_folder_belongs_to_exactly_one_type():
    grouped = [f for t in shared.DOC_TYPES for f in t["folders"]]
    assert sorted(grouped) == sorted(shared.DOCS_CATEGORIES)


def test_drafts_type_is_wholly_private_and_no_other_type_is():
    for t in shared.DOC_TYPES:
        private = {f in shared.ATTORNEY_ONLY_CATEGORIES for f in t["folders"]}
        assert private == {t["label"] == "Drafts"}


def test_list_says_who_can_see_each_file(attorney_session, make_client):
    make_client()
    client_files.write("testclient", "Litigation Drafts", "legal_issues.txt", b"analysis")
    client_files.write("testclient", "Court Orders", "order.pdf", b"%PDF")
    files = attorney_session.get("/portal/attorney/documents/testclient").get_json()["files"]
    assert files["Litigation Drafts"][0]["client_can_see"] is False
    assert files["Court Orders"][0]["client_can_see"] is True and files["Court Orders"][0]["mtime"] > 0


def test_client_never_sees_litigation_drafts(client_session, make_client):
    make_client()
    client_files.write("testclient", "Litigation Drafts", "legal_issues.txt", b"analysis")
    listing = client_session.get("/portal/client/documents").get_json()
    assert "Litigation Drafts" not in listing["categories"] and "legal_issues" not in str(listing)
    assert client_session.get("/portal/client/document/Litigation Drafts/legal_issues.txt").status_code == 400


def test_page_offers_the_merged_types(attorney_session):
    html = attorney_session.get("/attorney-portal").get_data(as_text=True)
    assert 'id="doc-sort"' in html and 'id="doc-search"' in html and "doc-cat-tab" not in html
    assert '<option value="Drafts">Drafts (only you)</option>' in html
    assert '<option value="Motions">Motions &amp; Filings</option>' in html
