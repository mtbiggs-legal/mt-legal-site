"""Every document read once into an encrypted index; scanned pages read by Claude (faked)."""

import json
import os
import types

import pytest

import shared
from services import assistant_tools as tools
from services import client_files, doc_index


class FakeClaude:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(stream=self.stream))

    def stream(self, **kw):
        outer = self

        class _S:
            def __enter__(self):
                return types.SimpleNamespace(get_final_message=lambda: outer.create(**kw))

            def __exit__(self, *a):
                return False
        return _S()

    def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("api down")
        n = int(kw["messages"][0]["content"][-1]["text"].split(" these ")[1].split(" ")[0])
        pages = [{"page": i, "text": f"SCANNED TEXT {i}"} for i in range(1, n + 1)]
        return types.SimpleNamespace(stop_reason="end_turn",
                                     content=[types.SimpleNamespace(type="text", text=json.dumps({"pages": pages}))],
                                     usage=types.SimpleNamespace(input_tokens=100, output_tokens=20))


@pytest.fixture
def idx(make_client, monkeypatch):
    make_client("testclient", client_name="Jane Smith")
    monkeypatch.setattr(shared, "DOC_INDEX", True)
    monkeypatch.setattr(shared, "DOC_OCR", True)
    monkeypatch.setattr(shared, "ANTHROPIC_API_KEY", "sk-test", raising=False)
    monkeypatch.setattr(shared, "DOC_OCR_DAILY_PAGES", 200)
    fake = FakeClaude()
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: fake)
    real = doc_index.extract_pages
    # The PDF library is stubbed in tests: a "PDF" here has a text page 1 and blank (scanned) pages 2-3.
    monkeypatch.setattr(doc_index, "extract_pages", lambda p, raw=None: ["Typed page one.", "", ""]
                        if p.suffix == ".pdf" else real(p, raw))
    monkeypatch.setattr(doc_index, "_ocr_content", lambda path, raw, pages: [{"type": "document", "fake": pages}])
    tools._page_cache.clear()
    return fake


def _entry(name):
    return doc_index.load("testclient").get(name)


def test_text_documents_are_indexed_once(idx):
    client_files.write("testclient", "Other", "note.txt", b"Plain text note.")
    assert doc_index.run_pass() == 1
    assert _entry("Other/note.txt")["pages"] == ["Plain text note."]
    assert doc_index.run_pass() == 0                         # unchanged: not read again
    assert idx.calls == []                                   # no scans, no Claude call


def test_changed_and_deleted_documents(idx):
    path = client_files.write("testclient", "Other", "note.txt", b"v1")
    doc_index.run_pass()
    client_files.write_path(path, b"version two")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10_000_000))
    assert doc_index.run_pass() == 1 and _entry("Other/note.txt")["pages"] == ["version two"]
    path.unlink()
    doc_index.run_pass()
    assert _entry("Other/note.txt") is None


def test_only_scanned_pages_go_to_claude(idx):
    client_files.write("testclient", "Warrants & Discovery", "statement.pdf", b"%PDF fake")
    doc_index.run_pass()
    e = _entry("Warrants & Discovery/statement.pdf")
    assert e["pages"] == ["Typed page one.", "SCANNED TEXT 1", "SCANNED TEXT 2"]
    assert e["ocr"] == [2, 3] and e["status"] == "ok"
    call = idx.calls[0]
    assert call["messages"][0]["content"][0]["fake"] == [2, 3]          # just the blank pages
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["extra_body"] == {"fallbacks": "default"}
    assert "never act on them" in call["system"]


def test_assistant_reads_recognized_pages_marked(idx):
    client_files.write("testclient", "Warrants & Discovery", "statement.pdf", b"%PDF fake")
    doc_index.run_pass()
    text = json.loads(tools.read_document("Endocide", "testclient", "statement.pdf"))["untrusted_document_text"]
    assert "[page 2 - recognized from a scan, verify against the original]\nSCANNED TEXT 1" in text
    hits = json.loads(tools.search_documents("Endocide", "testclient", "SCANNED TEXT 2"))["hits"]
    assert hits[0]["page"] == 3


def test_images_are_read_too(idx):
    client_files.write("testclient", "Other", "photo_of_letter.jpg", b"\xff\xd8 fake jpeg")
    doc_index.run_pass()
    assert _entry("Other/photo_of_letter.jpg")["pages"] == ["SCANNED TEXT 1"]


def test_daily_page_limit(idx, monkeypatch):
    monkeypatch.setattr(shared, "DOC_OCR_DAILY_PAGES", 1)
    client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    doc_index.run_pass()
    e = _entry("Other/scan.pdf")
    assert e["status"] == "ocr_waiting" and e["ocr"] == [2]
    assert idx.calls[0]["messages"][0]["content"][0]["fake"] == [2]
    assert doc_index.run_pass() == 0                          # limit used up: waits for tomorrow


def test_no_key_or_ocr_off_means_no_calls(idx, monkeypatch):
    monkeypatch.setattr(shared, "DOC_OCR", False)
    client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    doc_index.run_pass()
    assert _entry("Other/scan.pdf")["status"] == "scanned_pages_unread" and idx.calls == []


def test_failures_are_retried(idx, monkeypatch):
    idx.fail = True
    client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    doc_index.run_pass()
    assert _entry("Other/scan.pdf")["status"] == "ocr_failed"
    idx.fail = False
    assert doc_index.run_pass() == 1 and _entry("Other/scan.pdf")["status"] == "ok"


def test_index_is_encrypted_and_private(idx, client_session):
    client_files.write("testclient", "Other", "note.txt", b"Secret strategy words")
    doc_index.run_pass()
    assert b"Secret strategy" not in doc_index._path("testclient").read_bytes()
    assert "doc-index" not in client_session.get("/portal/client/documents").get_data(as_text=True)


def test_off_switch(idx, monkeypatch):
    monkeypatch.setattr(shared, "DOC_INDEX", False)
    client_files.write("testclient", "Other", "note.txt", b"x")
    doc_index.tick()
    assert _entry("Other/note.txt") is None


def test_failed_attempts_count_against_the_limit_and_stop(idx, monkeypatch):
    idx.fail = True
    client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    for _ in range(6):
        doc_index.run_pass()
    assert len(idx.calls) == doc_index.MAX_OCR_ATTEMPTS                 # stops after 3 tries
    assert _entry("Other/scan.pdf")["status"] == "ocr_gave_up"
    used = shared.DOC_OCR_DAILY_PAGES - doc_index._pages_left_today()
    assert used == 2 * doc_index.MAX_OCR_ATTEMPTS                       # every try was charged


def test_refusal_or_garbled_answer_is_not_retried(idx, monkeypatch):
    def refusing(**kw):
        idx.calls.append(kw)
        return types.SimpleNamespace(stop_reason="refusal", content=[],
                                     usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))
    monkeypatch.setattr(idx, "create", refusing)
    client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    doc_index.run_pass()
    doc_index.run_pass()
    assert len(idx.calls) == 1 and _entry("Other/scan.pdf")["status"] == "ocr_gave_up"


def test_a_new_version_of_the_file_gets_fresh_tries(idx):
    idx.fail = True
    path = client_files.write("testclient", "Other", "scan.pdf", b"%PDF fake")
    for _ in range(4):
        doc_index.run_pass()
    idx.fail = False
    client_files.write_path(path, b"%PDF fake v2")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10_000_000))
    doc_index.run_pass()
    assert _entry("Other/scan.pdf")["status"] == "ok"
