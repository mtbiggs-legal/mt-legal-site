"""Assistant document tools (list, read by page, search, packets) and private tasks."""

import json

import pytest

from services import assistant_tools as tools
from services import case_tasks, client_files, storage


@pytest.fixture
def docs(make_client, monkeypatch):
    make_client("testclient", client_name="Jane Smith")
    client_files.write("testclient", "Warrants & Discovery", "incident_report.txt",
                       b"Officer Lane reported the stop at 21:42 near Example Avenue.")
    client_files.write("testclient", "Warrants & Discovery", "affidavit.txt",
                       b"Detective Bell described the stop at 21:55.")
    client_files.write("testclient", "Drafts", "DRAFT_memo.txt", b"private draft text")
    # PDFs: the PDF library is stubbed in tests, so give pages directly.
    client_files.write("testclient", "Court Orders", "notice.pdf", b"%PDF fake")
    from services import doc_index
    real = doc_index.extract_pages
    monkeypatch.setattr(doc_index, "extract_pages", lambda p, raw=None: ["Hearing on Jan 5 in Room 2.", "",
                        "Counsel must attend."] if p.suffix == ".pdf" else real(p, raw))
    tools._page_cache.clear()


def _j(s):
    return json.loads(s)


def test_list_documents_marks_what_the_client_sees(docs):
    rows = {r["document"]: r for r in _j(tools.list_documents("Endocide", "testclient"))["documents"]}
    assert rows["Drafts/DRAFT_memo.txt"]["client_can_see"] is False
    assert rows["Warrants & Discovery/affidavit.txt"]["client_can_see"] is True
    assert set(_j(tools.list_documents("Endocide", "testclient", "Drafts"))["documents"][0]) >= {"document", "kb"}


def test_read_document_by_page_with_scanned_pages_flagged(docs):
    out = _j(tools.read_document("Endocide", "testclient", "notice.pdf"))
    assert out["pages_total"] == 3 and "[page 1]\nHearing on Jan 5" in out["untrusted_document_text"]
    assert out["untrusted_document_text"].startswith(tools.UNTRUSTED_NOTE)
    assert out["pages_without_text"] == [2] and "scanned" in out["note"]
    one = _j(tools.read_document("Endocide", "testclient", "Court Orders/notice.pdf", start_page=3, end_page=3))
    assert one["untrusted_document_text"] == tools.UNTRUSTED_NOTE + "[page 3]\nCounsel must attend."


def test_long_documents_are_read_in_chunks(docs, monkeypatch):
    monkeypatch.setattr(tools, "READ_CHUNK", 40)
    n = len(tools.UNTRUSTED_NOTE)
    first = _j(tools.read_document("Endocide", "testclient", "incident_report.txt"))
    assert len(first["untrusted_document_text"]) == n + 40 and first["next_offset"] == 40
    rest = _j(tools.read_document("Endocide", "testclient", "incident_report.txt", offset=40))
    assert (first["untrusted_document_text"][n:] + rest["untrusted_document_text"][n:]).endswith("Example Avenue.")


def test_search_finds_phrases_and_all_words(docs):
    hits = _j(tools.search_documents("Endocide", "testclient", "21:55"))["hits"]
    assert hits == [{"document": "Warrants & Discovery/affidavit.txt", "page": 1,
                     "untrusted_snippet": "Detective Bell described the stop at 21:55."}]
    both = _j(tools.search_documents("Endocide", "testclient", "stop Lane"))["hits"]
    assert [h["document"] for h in both] == ["Warrants & Discovery/incident_report.txt"]


def test_ambiguous_or_missing_documents(docs):
    with pytest.raises(tools.ToolError, match="Several documents"):
        tools.read_document("Endocide", "testclient", ".txt")
    with pytest.raises(tools.ToolError, match="No document"):
        tools.read_document("Endocide", "testclient", "nothing-like-this")


def test_other_attorneys_clients_are_unreachable(docs):
    with pytest.raises(tools.ToolError):
        tools.read_document("SophiaH", "testclient", "affidavit")


def test_page_ranges():
    assert tools._page_list("1-3,5", 6) == [1, 2, 3, 5]
    assert tools._page_list("", 2) == [1, 2]
    with pytest.raises(tools.ToolError):
        tools._page_list("4-9", 5)


def test_tasks_are_private_and_show_in_attention_items(docs):
    from datetime import date, timedelta
    soon = (date.today() + timedelta(days=2)).isoformat()
    assert tools.is_action("add_task")                           # waits for the attorney
    added = _j(tools._run_add_task("Endocide", {"client": "testclient", "task": "Get the body cam", "due": soon}))
    assert added["added"] and added["due"] == soon
    assert _j(tools.list_tasks("Endocide"))["tasks"][0]["task"] == "Get the body cam"
    assert "Get the body cam" in tools.get_attention_items("Endocide")
    assert tools.is_action("complete_task")                      # waits for the attorney
    tools._run_complete_task("Endocide", {"client": "testclient", "task_id": added["id"]})
    assert _j(tools.list_tasks("Endocide", "testclient"))["tasks"] == []
    # Stored encrypted, outside the record and the documents folders.
    path = case_tasks._path("testclient")
    assert b"body cam" not in path.read_bytes()
    assert "body cam" not in json.dumps(storage.load_client("testclient"))
    assert "Get the body cam" not in str(tools.list_documents("Endocide", "testclient"))


def test_task_input_checked(docs):
    with pytest.raises(tools.ToolError):
        tools._prep_add_task("Endocide", {"client": "testclient", "task": ""})
    with pytest.raises(tools.ToolError):
        tools._prep_add_task("Endocide", {"client": "testclient", "task": "x", "due": "next week"})


def test_tasks_never_reach_the_client_portal(client_session, docs):
    tools._run_add_task("Endocide", {"client": "testclient", "task": "Private strategy note"})
    for path in ("/client-portal", "/portal/client/documents"):
        assert "Private strategy note" not in client_session.get(path).get_data(as_text=True)


def test_new_tools_are_offered_to_the_model():
    names = {d["name"] for d in tools.tool_definitions()}
    assert {"list_documents", "read_document", "search_documents", "build_pdf_packet",
            "list_tasks", "add_task", "complete_task"} <= names
    assert not any(tools.is_action(n) for n in ("read_document", "build_pdf_packet"))
