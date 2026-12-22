"""Discovery review: only findings whose quote is on the page reach the report."""

import json
import re
import types

import pytest

import shared
from services import assistant_tools as tools
from services import client_files, discovery_review as dr, doc_index, draft_versions
from services.docx_writer import layout

ME, U, CAT = "Endocide", "jdoe", "Warrants & Discovery"
FILES = {
    "requests.pdf": ["Interrogatory No. 1: State when the stop began.\nRequest for Production 2: Produce all body cam video."],
    "answers.pdf": ["Answer to Interrogatory No. 1: The stop began at 1:10 AM on November 2, 2026."],
    "citation.pdf": ["", "Officer Ana Diaz issued this citation at 1:40 AM, 11/02/2026, after the\nstop be-\ngan."],
}


class FakeClaude:
    """Answers the reading step with `read`, the comparison with `compare`."""

    def __init__(self, read, compare):
        self.read, self.compare, self.calls = read, compare, []
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(stream=self.stream))

    def stream(self, **kw):
        step = "compare" if "matches" in kw["output_config"]["format"]["schema"]["properties"] else "read"
        self.calls.append((step, kw["messages"][0]["content"]))
        answer = getattr(self, step)
        answer = answer(kw["messages"][0]["content"]) if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        stop, data = answer if isinstance(answer, tuple) else ("end_turn", answer)
        msg = types.SimpleNamespace(stop_reason=stop, usage=types.SimpleNamespace(input_tokens=1, output_tokens=1),
                                    content=[types.SimpleNamespace(type="text", text=json.dumps(data))])

        class _S:
            def __enter__(self):
                return types.SimpleNamespace(get_final_message=lambda: msg)

            def __exit__(self, *a):
                return False
        return _S()

    def count(self, step):
        return sum(s == step for s, _ in self.calls)


def _ids(content):
    return {name: i for i, name in re.findall(r"\[document (D\d+): [^/\]]+/([^\]]+)\]", content)}


def _read(content):
    d = _ids(content)
    out = {k: [] for k in dr.KINDS}
    if "requests.pdf" in d:
        out["requests"] = [
            {"label": "Interrogatory No. 1", "asks": "When the stop began.", "doc": d["requests.pdf"], "page": 1,
             "quote": "State when the stop began."},
            {"label": "Request for Production 2", "asks": "Body cam video.", "doc": d["requests.pdf"], "page": 1,
             "quote": "Produce all body cam video"}]
    if "answers.pdf" in d:
        out["responses"] = [{"label": "Interrogatory No. 1", "status": "answered", "says": "Gives the time.",
                             "doc": d["answers.pdf"], "page": 1, "quote": "The stop began at 1:10 AM"}]
        out["events"] += [{"date": "2026-11-02", "time": "1:10 AM", "what": "Stop began.", "doc": d["answers.pdf"],
                           "page": 1, "quote": "stop began at 1:10 AM on November 2, 2026"}]
    if "citation.pdf" in d:
        out["events"] += [
            {"date": "2026-11-02", "time": "1:40 AM", "what": "Citation issued.", "doc": d["citation.pdf"],
             "page": 1, "quote": "issued this citation at 1:40 AM"},                       # wrong page: really 2
            {"date": "2026-11-02", "time": "", "what": "INVENTED", "doc": d["citation.pdf"], "page": 2,
             "quote": "the driver confessed"},
            {"date": "", "time": "", "what": "INVENTED TOO", "doc": "D99", "page": 1, "quote": "anything at all"}]
        out["people"] = [{"name": "Ana Diaz", "role": "officer", "doc": d["citation.pdf"], "page": 2,
                          "quote": "Officer Ana Diaz"}]
    return out


COMPARE = {
    "matches": [{"request": "R1", "responses": ["A1"], "status": "answered", "note": ""},
                {"request": "R2", "responses": ["A77"], "status": "answered", "note": "Nothing produced."},
                {"request": "X9", "responses": [], "status": "answered", "note": ""}],
    "conflicts": [{"items": ["E1", "E2"], "difference": "The time differs by thirty minutes.", "innocent_explanation": ""},
                  {"items": ["E1", "E44"], "difference": "MADE UP", "innocent_explanation": ""}],
    "missing": [{"items": ["R2"], "what": "Body cam video"}, {"items": ["Z1"], "what": "MADE UP"}],
    "follow_up": [{"items": ["E1", "E2"], "question": "Which time does the CAD log show?"}]}


@pytest.fixture
def case(make_client, patch_dirs, monkeypatch):
    make_client(U, client_name="Jane Doe")
    monkeypatch.setattr(shared, "ANTHROPIC_API_KEY", "sk-test", raising=False)
    monkeypatch.setattr(shared, "DISCOVERY_REVIEW_MODEL", "claude-opus-5-5")
    monkeypatch.setattr(doc_index, "extract_pages", lambda p, raw=None: FILES.get(p.name, ["Some other text."]))
    for name in FILES:
        client_files.write(U, CAT, name, name.encode())
    client_files.write(U, CAT, "answers copy.pdf", b"answers.pdf")          # identical bytes
    fake = FakeClaude(_read, COMPARE)
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: fake)
    return fake


def _run():
    files = tools._prep_discovery_review(ME, {"client": U})[1]
    dr.start(U, ME, files, wait=True)
    s = dr.status(U)
    text = draft_versions._load(U)[-1]["text"] if s["status"] == "done" else ""
    return s, text



def test_only_verified_findings_are_reported(case):
    s, text = _run()
    assert s["status"] == "done" and s["left_out_unverified"] == 2
    assert "INVENTED" not in text and "MADE UP" not in text
    assert "2 findings were left out" in text
    assert "citation at 1:40 AM\u201d (citation.pdf p. 2)" in text      # page corrected


def test_requests_conflicts_and_missing_evidence(case):
    s, text = _run()
    opened = text.split("OPEN OR INCOMPLETE ITEMS")[1].split("ANSWERED ITEMS")[0]
    assert "Request for Production 2" in opened and "no response found" in opened       # its "answer" did not exist
    assert "Interrogatory No. 1" not in opened and s["open_requests"] == 1
    assert "thirty minutes" in text and s["possible_conflicts"] == 1
    assert "Body cam video See:" in text and "CAD log" in text


def test_a_request_the_comparison_skipped_is_flagged(case):
    case.compare = {**COMPARE, "matches": []}
    s, text = _run()
    assert s["open_requests"] == 2 and "not compared, check it yourself" in text


def test_coverage_is_honest(case):
    s, text = _run()
    assert "citation.pdf, pages 1 (no text yet" in text and s["documents_not_fully_read"] == 1
    assert s["duplicates"] == 1 and "is identical to" in text
    assert sum("1:10 AM" in c for step, c in case.calls if step == "read") == 1            # the copy wasn't sent


def test_a_failed_batch_is_listed_as_not_reviewed(case, monkeypatch):
    monkeypatch.setattr(dr, "BATCH_CHARS", 90)
    case.read = lambda c: RuntimeError("down") if "citation.pdf" in c else _read(c)
    s, text = _run()
    assert s["status"] == "done"
    assert "Not reviewed because the AI step failed: Warrants & Discovery/citation.pdf, pages 2" in text


def test_a_cut_off_answer_is_read_in_smaller_parts(case):
    case.read = lambda c: ("max_tokens", {}) if c.count("[document") > 1 else _read(c)
    s, text = _run()
    assert s["status"] == "done" and "AI step failed" not in text and "1:40 AM" in text


def test_an_outage_stops_early_and_saves_nothing(case, monkeypatch):
    monkeypatch.setattr(dr, "BATCH_CHARS", 30)
    case.read = RuntimeError("secret detail")
    s, _ = _run()
    assert s["status"] == "failed" and "secret" not in json.dumps(s)
    assert case.count("read") == 4                                       # two batches, two tries each
    assert not (shared.CLIENT_FILES_DIR / U / "documents" / "Drafts").exists()


def test_a_failed_comparison_still_gives_the_timeline(case):
    case.compare = RuntimeError("down")
    s, text = _run()
    assert s["status"] == "done" and s["compared"] is False
    assert "comparison step failed" in text and "TIMELINE" in text and "POSSIBLE CONFLICTS" not in text


def test_report_is_laid_out_as_a_memo_not_a_filing(case):
    _, text = _run()
    kinds = {k for _, k in layout("CIRCUIT COURT\n" + text)}
    assert kinds == {"heading", "letter"}


def test_document_text_stays_out_of_the_state_file(case):
    _run()
    assert "1:10" not in json.dumps(dr.status(U))
    assert b"Jane" not in dr._path(U).read_bytes()


def test_a_restart_shows_as_interrupted(case):
    dr._save(U, {"id": "gone", "status": "running", "documents": []})
    assert dr.status(U)["status"] == "interrupted"
    assert _run()[0]["status"] == "done"                                 # and it can be run again


def test_one_review_at_a_time(case):
    dr._save(U, {"id": "live", "status": "running"})
    dr._running.add("live")
    try:
        with pytest.raises(tools.ToolError, match="already running"):
            tools._prep_discovery_review(ME, {"client": U})
        with pytest.raises(dr.ReviewError):
            dr.start(U, ME, [])
    finally:
        dr._running.discard("live")


def test_the_card_shows_scope_and_cost_and_needs_approval(case):
    assert tools.is_action("review_discovery")
    card = tools.prepare_action(ME, "review_discovery", {"client": U})
    assert "3 pages in 3 documents" in card["summary"] and "about $0.25" in card["summary"]
    assert "Identical copies skipped: 1" in card["summary"]
    assert case.calls == []                                              # nothing spent before approval


def test_choosing_documents(case, make_client):
    client_files.write(U, "Motions", "served.pdf", b"x")
    card = tools.prepare_action(ME, "review_discovery", {"client": U, "documents": [CAT, "Motions/served.pdf"]})
    assert "Motions/served.pdf" in card["summary"]
    for bad in ({"documents": "x"}, {"documents": ["nope.pdf"]}, {"documents": ["Research"]}, {"documents": [1]}):
        with pytest.raises(tools.ToolError):
            tools.prepare_action(ME, "review_discovery", {"client": U, **bad})
    make_client("theirs", assigned_attorney="SophiaH")
    with pytest.raises(tools.ToolError):
        tools.prepare_action(ME, "review_discovery", {"client": "theirs"})
    with pytest.raises(tools.ToolError):
        tools.get_discovery_review(ME, "theirs")


def test_status_tool(case):
    assert json.loads(tools.get_discovery_review(ME, U))["status"] == "none"
    _run()
    out = json.loads(tools.get_discovery_review(ME, U))
    assert out["status"] == "done" and out["report"].startswith("Drafts/DRAFT_Discovery_Review_")
    assert json.loads(tools.read_draft(ME, U, out["report"]))["untrusted_draft_text"].startswith("DISCOVERY REVIEW")


def test_squash_matches_across_line_breaks_and_quote_styles():
    assert dr._squash("the stop be-\ngan \u201cthen\u201d") == dr._squash('the  stop began "then"')


def test_same_day_events_are_in_clock_order():
    times = ["11:15 PM", "a little before 10:30 PM", "", "9:05 a.m.", "12:10 AM", "1430 hours", "12:30 pm"]
    assert sorted(times, key=dr._minutes) == ["12:10 AM", "9:05 a.m.", "12:30 pm", "1430 hours",
                                              "a little before 10:30 PM", "11:15 PM", ""]


def test_internal_ids_become_sources(case):
    case.compare = {**COMPARE, "matches": [{"request": "R1", "responses": ["A1"], "status": "incomplete",
                                            "note": "Conflicts with the citation (E1, E2). See Exhibit (E9)."}]}
    _, text = _run()
    assert "with the citation (answers.pdf p. 1; citation.pdf p. 2). See Exhibit (E9)." in text


def test_the_folder_is_named_when_two_files_share_a_name(case):
    client_files.write(U, "Motions", "citation.pdf", b"another")
    files = tools._prep_discovery_review(ME, {"client": U, "documents": [CAT, "Motions"]})[1]
    p = dr.plan(files)
    d = next(d for d in p["docs"] if d["name"] == f"{CAT}/citation.pdf")
    kept, _ = dr.verify(p["docs"], {"people": [{"name": "Ana Diaz", "role": "officer", "doc": d["id"], "page": 2,
                                                "quote": "Officer Ana Diaz"}]})
    assert kept["people"][0]["source"] == f"{CAT}/citation.pdf p. 2"
