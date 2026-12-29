"""Phase 5: restart-safe daily jobs, the overnight document review, the end-of-day summary."""

import json
import types
from datetime import date, datetime, timedelta

import pytest

import shared
from services import briefing, case_tasks, doc_index, doc_review, jobs


# ── The job runner ───────────────────────────────────────────────────────────

@pytest.fixture
def runner(monkeypatch):
    ran = []
    job = jobs.Job("test_job", "Test job", lambda: 6, lambda: ran.append(1) or {"done": 1})
    monkeypatch.setattr(jobs, "JOBS", [job])
    monkeypatch.setattr(shared, "JOBS_AUTO", True)
    jobs._running.clear()
    return job, ran


AT = lambda h, d=0: datetime.combine(date.today() + timedelta(days=d), datetime.min.time()).replace(hour=h)


def test_runs_once_a_day_after_its_hour(runner):
    job, ran = runner
    jobs.tick(AT(5))
    assert ran == []                                   # too early
    jobs.tick(AT(6))
    jobs.tick(AT(9))
    assert ran == [1]                                  # once today
    jobs.tick(AT(6, d=1))
    assert ran == [1, 1]                               # and again tomorrow


def test_a_job_missed_while_down_runs_after_a_restart(runner):
    job, ran = runner
    jobs.tick(AT(6, d=-1))                             # ran yesterday
    jobs._running.clear()                              # restart
    jobs.tick(AT(14))                                  # server back mid-afternoon
    assert ran == [1, 1]
    assert jobs.load_state()["test_job"]["last_date"] == date.today().isoformat()


def test_a_run_cut_off_by_a_restart_runs_again(runner):
    job, ran = runner
    jobs._update("test_job", running_since=AT(6).strftime("%Y-%m-%dT%H:%M:%S"))   # died mid-run
    jobs.tick(AT(7))
    assert ran == [1]


def test_failures_retry_at_most_three_times_a_day(runner, monkeypatch):
    job, _ = runner
    tries = []

    def boom():
        tries.append(1)
        raise RuntimeError("down")
    monkeypatch.setattr(job, "run", boom)
    for h in range(6, 12):
        jobs.tick(AT(h))
    assert len(tries) == jobs.MAX_TRIES
    st = jobs.status()[0]
    assert "RuntimeError" in st["last_error"] and st["last_finished"] == ""
    monkeypatch.setattr(job, "run", lambda: {"ok": 1})
    jobs.tick(AT(6, d=1))                              # a new day, a fresh start
    assert jobs.status()[0]["last_result"] == {"ok": 1}


def test_jobs_off(runner, monkeypatch):
    job, ran = runner
    monkeypatch.setattr(shared, "JOBS_AUTO", False)
    jobs.tick(AT(10))
    assert ran == []


def test_hour_minus_one_turns_a_job_off(runner, monkeypatch):
    job, ran = runner
    monkeypatch.setattr(job, "hour", lambda: -1)
    jobs.tick(AT(23))
    assert ran == [] and jobs.status()[0]["hour"] is None


def test_the_real_jobs_are_registered():
    assert {j.name for j in jobs.JOBS} == {"morning_brief", "court_reminders", "court_dates", "overnight_review", "daily_summary"}


# ── Overnight document review ────────────────────────────────────────────────

class FakeReviewer:
    def __init__(self, answer=None, stop="end_turn"):
        self.calls, self.stop = [], stop
        self.answer = answer or {"document_type": "Police report", "summary": "Stop on I-40 at 1:10 AM.",
                                 "key_dates": [{"date": "2026-11-02", "what": "Arrest", "page": 1}],
                                 "people": [{"name": "Officer Diaz", "role": "arresting officer"}],
                                 "issues": ["Report says 1:10 AM; citation says 1:40 AM."], "urgent": False}
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(stream=self.stream))

    def stream(self, **kw):
        outer = self

        class _S:
            def __enter__(self):
                outer.calls.append(kw)
                return types.SimpleNamespace(get_final_message=lambda: types.SimpleNamespace(
                    stop_reason=outer.stop, usage=types.SimpleNamespace(input_tokens=10, output_tokens=5),
                    content=[types.SimpleNamespace(type="text", text=json.dumps(outer.answer))]))

            def __exit__(self, *a):
                return False
        return _S()


@pytest.fixture
def reviewed(make_client, monkeypatch):
    make_client("jdoe", client_name="John Doe")
    monkeypatch.setattr(shared, "ANTHROPIC_API_KEY", "sk-test", raising=False)
    monkeypatch.setattr(shared, "DOC_INDEX", True)
    monkeypatch.setattr(shared, "DOC_REVIEW_HOUR", 2)
    monkeypatch.setattr(shared, "DOC_REVIEW_NIGHTLY_DOCS", 25)
    fake = FakeReviewer()
    monkeypatch.setattr(shared, "get_anthropic_client", lambda: fake)
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    from services import client_files
    sig = {n: doc_index.signature(client_files.write("jdoe", "Other", n, b"%PDF fake")) for n in ("report.pdf", "blank.pdf")}
    doc_index._save("jdoe", {
        "Other/report.pdf": {"sig": sig["report.pdf"], "pages": ["Officer Diaz stopped the car.", "Page two."],
                                 "status": "ok", "at": now},
        "Other/blank.pdf": {"sig": sig["blank.pdf"], "pages": ["", ""], "status": "ocr_gave_up", "at": now},
    })
    return fake


def test_review_summarizes_new_documents_once(reviewed):
    assert doc_review.run_nightly() == {"reviewed": 1, "failed": 0, "waiting": 0}
    r = doc_review.load("jdoe")["Other/report.pdf"]
    assert r["status"] == "ok" and r["people"][0]["name"] == "Officer Diaz"
    sent = reviewed.calls[0]["messages"][0]["content"]
    assert "<untrusted_document_text>" in sent and "[page 1]" in sent
    assert reviewed.calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert doc_review.run_nightly()["reviewed"] == 0           # not again
    assert len(reviewed.calls) == 1


def test_a_changed_document_is_reviewed_again(reviewed):
    doc_review.run_nightly()
    data = doc_index.load("jdoe")
    data["Other/report.pdf"]["sig"] = "9:999"
    doc_index._save("jdoe", data)
    assert doc_review.run_nightly()["reviewed"] == 1


def test_nightly_limit(reviewed, monkeypatch):
    monkeypatch.setattr(shared, "DOC_REVIEW_NIGHTLY_DOCS", 0)
    assert doc_review.run_nightly() == {"reviewed": 0, "failed": 0, "waiting": 1}
    assert reviewed.calls == []


def test_refusal_is_not_retried(reviewed):
    reviewed.stop = "refusal"
    doc_review.run_nightly()
    doc_review.run_nightly()
    assert len(reviewed.calls) == 1
    assert doc_review.load("jdoe")["Other/report.pdf"]["status"] == "gave_up"


def test_failures_stop_after_three_tries(reviewed, monkeypatch):
    def down(**kw):
        raise RuntimeError("api down")
    monkeypatch.setattr(reviewed.beta.messages, "stream", down)
    for _ in range(5):
        doc_review.run_nightly()
    assert doc_review.load("jdoe")["Other/report.pdf"]["tries"] == doc_review.MAX_TRIES


def test_reviews_are_encrypted_and_private(reviewed):
    doc_review.run_nightly()
    path = shared.CLIENT_FILES_DIR / "jdoe" / ".private" / "doc-reviews.json"
    assert b"Diaz" not in path.read_bytes()


def test_review_off_without_a_key(reviewed, monkeypatch):
    monkeypatch.setattr(shared, "ANTHROPIC_API_KEY", "", raising=False)
    assert doc_review.run_nightly() == {"skipped": "off"}


def test_assistant_sees_the_summary_marked_untrusted(reviewed):
    from services import assistant_tools as tools
    doc_review.run_nightly()
    rows = json.loads(tools.list_documents("Endocide", "jdoe"))["documents"]
    row = next(r for r in rows if r["document"] == "Other/report.pdf")
    assert row["untrusted_overnight_summary"]["type"] == "Police report"


def test_a_replaced_document_does_not_show_the_old_summary(reviewed):
    from services import assistant_tools as tools
    from services import client_files
    doc_review.run_nightly()
    client_files.write("jdoe", "Other", "report.pdf", b"%PDF a different document", overwrite=True)
    assert "Police report" not in tools.list_documents("Endocide", "jdoe")


# ── End-of-day summary ─────────────────────────────────────────────────────────

@pytest.fixture
def day(make_client, monkeypatch):
    today = date.today()
    make_client("tgreer", client_name="Travis Greer", county="Davidson", court="General Sessions",
                next_court_date=(today + timedelta(days=1)).isoformat(), last_communication=(today - timedelta(days=40)).isoformat(),
                messages=[{"from": "client", "date": "2026-12-19 18:00", "text": "Can we talk <b>Monday</b>?"},
                          {"from": "ai", "date": "2026-12-19 18:00", "text": "Your attorney will see this."}])
    case_tasks.add("tgreer", "Get the body cam", (today + timedelta(days=2)).isoformat(), "Endocide")
    monkeypatch.setattr(shared, "DAILY_SUMMARY_HOUR", 17)
    return today


def test_briefing_lists_the_day(day, reviewed):
    doc_review.run_nightly()
    b = briefing.build()
    heads = [h for h, _ in b["sections"]]
    assert heads[0].startswith("Tomorrow") and any("Travis Greer" in ln for ln in b["sections"][0][1])
    text = json.dumps(b["sections"])
    assert "Get the body cam" in text and "Can we talk" in text and "40 days since contact" in text
    assert "Police report" in text and "1:40 AM" in text                   # overnight review and its issue
    assert "blank.pdf" in text                                             # couldn't be read


def test_briefing_html_is_escaped(day):
    subject, text, body = briefing.render(briefing.build())
    assert "Daily summary" in subject and "1 tomorrow" in subject and "1 waiting" in subject
    assert "<b>Monday</b>" not in body and "&lt;b&gt;Monday&lt;/b&gt;" in body
    assert "<b>Monday</b>" in text                                         # plain text as written


def test_briefing_goes_to_the_firm_inbox_by_sendgrid(day, monkeypatch):
    from blueprints import email_service
    sent = []
    monkeypatch.setattr(email_service, "_api_key", lambda: "SG.test")
    monkeypatch.setattr(email_service, "_send", lambda to, name, subj, html, text, **k: sent.append(to) or True)
    out = briefing.send()
    assert out["sent"] and out["via"] == "sendgrid" and sent == [email_service._firm_email()]


def test_failed_send_raises_so_the_job_retries(day, monkeypatch):
    from blueprints import email_service
    monkeypatch.setattr(email_service, "_api_key", lambda: "SG.test")
    monkeypatch.setattr(email_service, "_send", lambda *a, **k: False)
    with pytest.raises(RuntimeError):
        briefing.send()


def test_briefing_uses_gmail_send_to_self_when_connected(day, monkeypatch):
    from services import gmail
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    sent = []
    monkeypatch.setattr(gmail, "get_service", lambda: "svc")
    monkeypatch.setattr(shared, "EMAIL_REVIEW_AUTO", False)
    monkeypatch.setattr(gmail, "send_to_self", lambda svc, subject, text, html: sent.append(subject))
    assert briefing.send()["via"] == "gmail" and sent[0].startswith("Daily summary")


def test_briefing_off(day, monkeypatch):
    monkeypatch.setattr(shared, "DAILY_SUMMARY_HOUR", -1)
    assert briefing.send() == {"skipped": "off"}


# ── Routes ───────────────────────────────────────────────────────────────────

def test_job_routes(attorney_session, monkeypatch):
    started = []
    monkeypatch.setattr(jobs, "run_job", lambda job, now=None: started.append(job.name))
    d = attorney_session.get("/portal/attorney/jobs/status").get_json()
    assert {j["name"] for j in d["jobs"]} == {"morning_brief", "court_reminders", "court_dates", "overnight_review", "daily_summary"}
    assert attorney_session.post("/portal/attorney/jobs/run", json={"name": "nope"}).status_code == 400
    assert attorney_session.post("/portal/attorney/jobs/run", json={"name": "daily_summary"}).get_json()["success"]


def test_job_routes_require_attorney(client, client_session):
    for c in (client, client_session):
        assert c.get("/portal/attorney/jobs/status").status_code in (302, 401, 403, 404)
        assert c.post("/portal/attorney/jobs/run", json={"name": "daily_summary"}).status_code in (302, 401, 403, 404)


def test_morning_delivery_once(day, monkeypatch):
    from services import gmail
    shared.GMAIL_TOKEN_FILE.write_text("{}")
    sent = []
    monkeypatch.setattr(gmail, "get_service", lambda: "svc")
    monkeypatch.setattr(gmail, "send_to_self", lambda svc, subject, text, html: sent.append(subject))
    monkeypatch.setattr(jobs, "JOBS", [jobs.find("morning_brief")])
    monkeypatch.setattr(shared, "JOBS_AUTO", True)
    for hour, minute in [(6,29),(6,30),(6,35),(11,0),(23,30)]:
        jobs.tick(datetime(2027,1,1,hour,minute))
    assert len(sent) == 1 and "Morning briefing" in sent[0]
    assert jobs.status()[0]["last_result"]["via"] == "gmail"
