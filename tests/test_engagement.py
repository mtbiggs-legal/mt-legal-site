"""Engagement and non-engagement letters: wording, auto-draft, redraft, intake decline, assistant."""

import io
import re
import zipfile

import pytest

import shared
from services import client_files, engagement, engagement_letters as letters, intake_queue, storage
from services import assistant_tools as tools

CRIMINAL = dict(client_name="Jane Smith", email="jane@example.com", case_type="Criminal Defense",
                charges="DUI, first offense", court="Davidson County General Sessions Court", case_no="GS123")


@pytest.fixture(autouse=True)
def firm(monkeypatch):
    monkeypatch.setattr(shared, "ATTORNEY_BPR", "039446")
    monkeypatch.setattr(shared, "FIRM_ADDRESS", "611 Commerce Street, Suite 2611; Nashville, TN 37203")


def _drafts(username):
    folder = shared.CLIENT_FILES_DIR / username / "documents" / "Drafts"
    return sorted(p.name for p in folder.glob("*.docx")) if folder.exists() else []


def _xml(data, part="document"):
    return zipfile.ZipFile(io.BytesIO(data)).read(f"word/{part}.xml").decode("utf-8")


def _section(text, title):
    """The lines of one section of a letter, its title line first."""
    lines = text.split("\n")
    at = next(i for i, l in enumerate(lines) if l.startswith("**") and f"{title}.**" in l)
    stop = next(i for i, l in enumerate(lines) if i > at and (l == "Sincerely," or re.match(r"\*\*\d+\. ", l)))
    return lines[at:stop]


# ── Wording ──────────────────────────────────────────────────────────────────

def test_flat_fee_letter_is_filled_from_the_client():
    terms = engagement.clean_terms({"flat_full": "3000", "flat_split_total": "$3,500", "flat_first": "1750",
                                    "flat_second": "1750", "second_due": "December 15, 2026"})
    text = engagement.letter_text("flat_fee", CRIMINAL, terms)
    for s in ("Dear Jane:", "jane@example.com", "DUI, first offense",
              "Davidson County General Sessions Court, GS123", "A flat fee of $3,000, paid in full",
              "A flat fee of $3,500, paid in two installments: $1,750 before work begins, and $1,750 due on or "
              "before December 15, 2026", *letters.NONREFUNDABLE):
        assert s in text, s


def test_blank_amounts_stay_blank():
    text = engagement.letter_text("flat_fee", CRIMINAL, {})
    assert "A flat fee of [_____], paid in full" in text


@pytest.mark.parametrize("kind", ["hourly", "evergreen", "limited"])
def test_hourly_letters_hold_the_retainer_in_trust(kind):
    text = engagement.letter_text(kind, {"client_name": "Al", "case_type": "Estate Planning"},
                                  {"hourly_rate": "350", "retainer": "2500"})
    assert "$350" in text and "$2,500" in text and "IOLTA" in text
    assert "Re: " in text and "Estate Planning matter" in text


def test_limited_scope_shows_only_the_chosen_fee():
    flat = engagement.letter_text("limited", {"client_name": "Al"}, {"flat_full": "900"})
    assert "The fee is $900, a flat fee for the work described in Section 1, paid before work begins." in flat
    assert "Hourly:" not in flat and "IOLTA" not in flat
    both = engagement.letter_text("limited", {"client_name": "Al"}, {})
    assert "____ Hourly:" in both and "____ Flat fee:" in both


def test_non_engagement_letter():
    text = engagement.letter_text("non_engagement", engagement.intake_client(
        {"full_name": "Bob Lee", "email": "bob@example.com", "case_type": "Personal Injury"}))
    for s in ("Dear Bob:", "Re: Non-Engagement: Personal Injury matter", "has decided not to represent you",
              "No attorney-client relationship has been formed", "statutes of limitations",
              "consult another attorney right away", "No fee is owed"):
        assert s in text, s
    assert "CLIENT ACKNOWLEDGMENT" not in text and "1. " not in text


@pytest.mark.parametrize("bad", [{"flat_full": "abc"}, {"retainer": "-5"}, {"hourly_rate": "0"},
                                 {"flat_full": "99999999"}])
def test_bad_amounts_are_refused(bad):
    with pytest.raises(engagement.LetterError):
        engagement.clean_terms(bad)


def test_letters_print_on_the_letterhead():
    data = engagement.letter_docx("flat_fee", CRIMINAL, {})
    head = _xml(data, "header1")
    assert "611 Commerce Street, Suite 2611" in head and "Nashville, Tennessee 37203" in head and 'r:embed="rId1"' in head
    assert "Engagement letter · Page " in _xml(data, "footer1") and "<w:titlePg/>" in _xml(data)
    xml = _xml(data)
    assert '<w:rPr><w:b/></w:rPr><w:t xml:space="preserve">1. What we will do.</w:t>' in xml and "**" not in xml
    assert '<w:rPr><w:i/></w:rPr><w:t xml:space="preserve">I understand that the' in xml


@pytest.mark.parametrize("kind", [k for k in engagement.KINDS if k != "non_engagement"])
@pytest.mark.parametrize("terms", [{}, {"flat_full": "900", "matter": "your lease", "scope": "reading it; and calling the landlord"}])
def test_every_letter_follows_the_model(kind, terms):
    text = engagement.letter_text(kind, {**CIVIL, "conflict_checks": [{}]}, {**terms, "ai_use": True})
    titles = engagement.headings(kind, CIVIL, terms)
    assert titles[:2] == ["What we will do", "What this does not cover"] and titles[-2:] == ["Files", "Entire agreement"]
    numbers = [int(n) for n in re.findall(r"^\*\*(\d+)\. ", text, re.M)]
    assert numbers == list(range(1, len(titles) + 2)) and "{s:" not in text and "Section s" not in text
    # Each "Section N" points at the section it means.
    fee = next(i for i, t in enumerate(titles, 1) if "fee" in t.lower())
    assert f"fee in Section {fee}" in text.split("CLIENT ACKNOWLEDGMENT")[1]
    assert text.endswith("______________________________\tDate: ______________\nAl Vega")
    assert "Sincerely,\n______________________________\nMadison T. Biggs, Attorney at Law\nMT Legal\n" in text
    assert "/s/" not in text and "The Firm has checked for conflicts" in text


def test_conflicts_are_called_checked_only_when_they_were():
    assert "The Firm has checked" not in engagement.letter_text("hourly", CIVIL, {})
    assert "gave us: Acme LLC." in engagement.letter_text("hourly", CIVIL, {"conflicts": "Acme LLC."})


@pytest.mark.parametrize("name, first", [("Jane Q. Smith", "Jane"), ("Smith Holdings LLC", "Smith Holdings LLC"),
                                         ("Al and Bo Vega", "Al and Bo Vega"), ("Dr. Jane Smith", "Dr. Jane Smith"), ("Cher", "Cher")])
def test_the_greeting_uses_a_first_name_only_for_a_person(name, first):
    assert f"\nDear {first}:\n" in engagement.letter_text("hourly", {"client_name": name}, {})


def test_address_prints_on_its_own_lines():
    text = engagement.letter_text("hourly", CIVIL, {"address": "1 Main St; Nashville, Tennessee 37201"})
    assert "\nAl Vega\n1 Main St\nNashville, Tennessee 37201\nRe: " in text and "al@example.com" not in text


def test_the_files_own_words_cannot_break_the_layout():
    text = engagement.letter_text("limited", CIVIL, {"scope": "a **b** {s:fee}; and c", "flat_full": "5"})
    assert "• a b s:fee;" in text and "• c." in text


# ── Drafted when the file is opened ─────────────────────────────────────────

def test_create_client_drafts_the_letter(attorney_session):
    r = attorney_session.post("/portal/attorney/create-client",
                              json={"username": "newc", "client_name": "New C", "case_type": "Criminal Defense"})
    assert r.status_code == 200
    rec = storage.load_client("newc")["engagement_letter"]
    assert rec["kind"] == "flat_fee" and rec["by"] == "auto" and _drafts("newc") == [rec["filename"]]
    view = attorney_session.get("/portal/attorney/client/newc").get_json()["engagement"]
    assert view["draft"]["filename"] == rec["filename"] and view["kind"] == "flat_fee"
    assert view["defaults"]["hourly"]["hourly_rate"]


def test_civil_clients_get_the_hourly_letter(attorney_session):
    attorney_session.post("/portal/attorney/create-client",
                          json={"username": "civ", "client_name": "Civ", "case_type": "Civil Litigation"})
    rec = storage.load_client("civ")["engagement_letter"]
    assert rec["kind"] == "hourly" and rec["terms"]["hourly_rate"]


def test_approved_intake_drafts_the_letter(client, attorney_session):
    client.post("/intake/submit", json={"full_name": "Dana Cole", "email": "dana@example.com",
                                        "phone": "615-555-0101", "case_type": "Criminal Defense",
                                        "matter_description": "DUI arrest"})
    (entry,) = intake_queue.list_pending("Endocide")
    d = attorney_session.post("/portal/attorney/intakes/approve", json={"id": entry["id"]}).get_json()
    assert storage.load_client(d["username"])["engagement_letter"]["kind"] == "flat_fee"
    assert len(_drafts(d["username"])) == 1


def test_existing_clients_are_not_drafted_on_save(make_client):
    make_client("old", **CRIMINAL)
    storage.update_client_atomic("old", lambda c: c.update(next_meeting="x"))
    assert "engagement_letter" not in storage.load_client("old") and _drafts("old") == []


# ── Redraft with new amounts ─────────────────────────────────────────────────

def test_redraft_replaces_the_previous_draft(attorney_session, make_client):
    make_client("testclient", **CRIMINAL)
    engagement.draft("testclient")
    first = _drafts("testclient")
    d = attorney_session.post("/portal/attorney/engagement-letter", json={
        "username": "testclient", "kind": "flat_fee",
        "terms": {"flat_full": "2,500", "flat_split_total": "3000", "flat_first": "1500", "flat_second": "1500"}}
    ).get_json()
    assert d["success"] and d["engagement"]["terms"]["flat_full"] == "2500"
    assert d["engagement"]["draft"]["by"] == "Endocide"
    names = _drafts("testclient")
    assert len(names) == 1 and names != first
    data = client_files.read_bytes(shared.CLIENT_FILES_DIR / "testclient" / "documents" / "Drafts" / names[0])
    assert "A flat fee of $2,500, paid in full" in _xml(data)


def test_redraft_route_checks_input_and_access(attorney_session, other_attorney_session, make_client):
    make_client("testclient", **CRIMINAL)
    bad = attorney_session.post("/portal/attorney/engagement-letter",
                                json={"username": "testclient", "kind": "flat_fee", "terms": {"flat_full": "x"}})
    assert bad.status_code == 400
    assert attorney_session.post("/portal/attorney/engagement-letter",
                                 json={"username": "testclient", "kind": "nope"}).status_code == 400
    assert other_attorney_session.post("/portal/attorney/engagement-letter",
                                       json={"username": "testclient", "kind": "hourly"}).status_code == 404
    assert _drafts("testclient") == []


def test_letters_never_reach_the_client_portal(client_session, make_client):
    make_client("testclient", **CRIMINAL)
    engagement.draft("testclient")
    assert "Engagement" not in str(client_session.get("/portal/client/documents").get_json())


# ── Declined intakes ─────────────────────────────────────────────────────────

def test_declined_intake_non_engagement_letter(client, attorney_session):
    client.post("/intake/submit", json={"full_name": "Bob Lee", "email": "bob@example.com",
                                        "phone": "615-555-0102", "case_type": "Personal Injury",
                                        "matter_description": "Slip and fall"})
    (entry,) = intake_queue.list_pending("Endocide")
    url = f"/portal/attorney/intakes/{entry['id']}/non-engagement-letter"
    assert attorney_session.get(url).status_code == 404            # still pending
    attorney_session.post("/portal/attorney/intakes/decline", json={"id": entry["id"]})
    r = attorney_session.get(url)
    assert r.status_code == 200 and "Non_Engagement_Letter_Bob_Lee" in r.headers["Content-Disposition"]
    assert "Dear Bob:" in _xml(r.data)
    assert attorney_session.get("/portal/attorney/intakes/zz/non-engagement-letter").status_code == 404


def test_declined_intake_letter_is_only_for_its_attorney(make_client):
    entry = intake_queue.submit(intake_queue.clean_submission({"full_name": "Bob Lee"}))
    intake_queue.decline(entry["id"], entry["assigned_attorney"])
    assert intake_queue.declined_entry(entry["id"], entry["assigned_attorney"])
    assert intake_queue.declined_entry(entry["id"], "SomeoneElse") is None


# ── Assistant ────────────────────────────────────────────────────────────────

def test_assistant_letter_tool(make_client):
    make_client("testclient", **CRIMINAL)
    _, kind, terms, summary = tools._prep_letter("Endocide", {"client": "testclient", "flat_full": 3000})
    assert kind == "flat_fee" and "$3,000" in summary and "Draft the Flat-Fee" in summary
    out = tools._run_letter("Endocide", {"client": "testclient", "flat_full": 3000, "flat_split_total": 3500})
    assert "drafted" in out and "Drafts/" in out
    # A later change keeps the other amounts.
    tools._run_letter("Endocide", {"client": "testclient", "flat_full": 2800})
    rec = storage.load_client("testclient")["engagement_letter"]
    assert rec["terms"]["flat_full"] == "2800" and rec["terms"]["flat_split_total"] == "3500"
    assert len(_drafts("testclient")) == 1
    assert "engagement_letter" in tools.get_client_details("Endocide", "testclient")
    _, kind, _, _ = tools._prep_letter("Endocide", {"client": "testclient", "kind": "non_engagement"})
    assert kind == "non_engagement"
    with pytest.raises(tools.ToolError):
        tools._prep_letter("Endocide", {"client": "testclient", "kind": "bogus"})
    with pytest.raises(tools.ToolError):
        tools._prep_letter("Endocide", {"client": "testclient", "retainer": -1})


# ── Contingency (personal injury) ────────────────────────────────────────────

def test_contingency_letter_states_rpc_1_5_c_terms():
    terms = engagement.clean_terms({"pct_pre_suit": "33.33", "pct_suit": "40%", "pct_appeal": "45",
                                    "matter": "the collision on September 22, 2026"})
    text = engagement.letter_text("contingency", {"client_name": "Dee Carver", "case_type": "Personal Injury"}, terms)
    for s in ("33⅓% of the gross recovery if the matter is resolved before a lawsuit is filed",
              "40% of the gross recovery if the matter is resolved after a lawsuit is filed",
              "45% of the gross recovery if the matter is resolved after a notice of appeal",
              "after the contingency fee has been calculated on the gross recovery",
              "If there is no recovery, you will not owe the Firm for expenses",
              "written closing statement", "will not settle your claim without your consent",
              "T.C.A. § 29-26-120", "T.C.A. § 28-3-104"):
        assert s in text, s


def test_contingency_without_appeal_pct_excludes_appeals():
    text = engagement.letter_text("contingency", {"client_name": "Al"}, {"pct_pre_suit": "33.33", "pct_suit": "40"})
    assert "An appeal by either side is not covered by this agreement" in text


@pytest.mark.parametrize("bad", [{"pct_suit": "60"}, {"pct_pre_suit": "abc"}, {"pct_appeal": "0"}])
def test_bad_percentages_are_refused(bad):
    with pytest.raises(engagement.LetterError):
        engagement.clean_terms(bad)


def test_personal_injury_files_get_the_contingency_letter(attorney_session):
    attorney_session.post("/portal/attorney/create-client",
                          json={"username": "pi1", "client_name": "P I", "case_type": "Personal Injury"})
    rec = storage.load_client("pi1")["engagement_letter"]
    assert rec["kind"] == "contingency" and rec["terms"] == {"pct_pre_suit": "33.33", "pct_suit": "40"}


def test_assistant_contingency(make_client):
    make_client("testclient", client_name="Dee", case_type="Personal Injury")
    _, kind, terms, summary = tools._prep_letter("Endocide", {"client": "testclient", "pct_suit": 35})
    assert kind == "contingency" and terms["pct_suit"] == "35" and "35%" in summary and "33⅓%" in summary


# ── Payment options, the AI section and the attorney's own sections ──────────

CIVIL = {"client_name": "Al Vega", "email": "al@example.com", "case_type": "Civil"}
OPTIONS = ["$1,500 up front", "Option 2: $1,000 before the first appearance, then $500 at the next or final appearance.",
           "3) three payments of $500: on signing, in 30 days, and at the court date"]


def _limited(**terms):
    return engagement.letter_text("limited", CIVIL, engagement.clean_terms({"flat_full": "1500", "hourly_rate": "350", **terms}))


def test_payment_options_print_in_the_fee_section():
    text = _limited(payment_options=OPTIONS, matter="Defense of two actions")
    fee = "\n".join(_section(text, "The fee"))
    assert "____ Option 1: $1,500 up front." in fee
    assert "____ Option 2: $1,000 before the first appearance, then $500 at the next or final appearance." in fee
    assert "____ Option 3: three payments of $500: on signing" in fee
    assert "paid before work begins" not in fee and "each payment of it, is **earned by the Firm when it is paid and is nonrefundable**" in fee and "1.5(f)" in fee
    assert "Please initial ONE payment option:" in fee and "with defense of two actions." in text
    flat = engagement.letter_text("flat_fee", CRIMINAL, engagement.clean_terms({"flat_full": 1500, "payment_options": OPTIONS}))
    assert "____ Option 3:" in flat and "Option A" not in flat and "Option B" not in flat and "The flat fee is $1,500." in flat
    for s in letters.NONREFUNDABLE:
        assert s in flat
    with pytest.raises(engagement.LetterError):
        engagement.letter_text("hourly", CIVIL, {"payment_options": OPTIONS})


def test_text_that_is_too_long_is_refused_not_cut():
    long = "Appearing in court. " * 40
    assert long.strip().rstrip(".") in _limited(scope=long)
    for bad in ({"scope": "x" * 3001}, {"matter": "x" * 601}, {"payment_options": ["x" * 501, "y"]},
                {"payment_options": ["only one"]}, {"payment_options": "text"}, {"sections": [{"heading": "A", "text": "x" * 5001}]},
                {"sections": [{"heading": "", "text": "x"}]}, {"sections": [{"heading": "NOTE", "text": "/s/ Someone"}]}, {"sections": [{"heading": "NOTE", "text": "Hi\nSincerely,"}]},
                {"sections": ["x"]}):
        with pytest.raises(engagement.LetterError):
            engagement.clean_terms(bad)


def test_sections_are_added_extended_and_replaced():
    text = _limited(ai_use=True, sections=[
        {"heading": "Texting", "text": "I do not text about cases.\n\nCall instead."},
        {"heading": "costs", "text": "Parking is on me."},
        {"heading": "Ending the representation", "text": "Either of us may end this.", "mode": "replace"}])
    titles = re.findall(r"^\*\*\d+\. (.+?)\.\*\*", text, re.M)
    assert titles.index(engagement.AI_TITLE) < titles.index("Texting") < titles.index("Withdrawal")
    assert _section(text, "Texting")[0].endswith("Texting.** I do not text about cases.") and "Call instead." in _section(text, "Texting")
    costs = _section(text, "Expenses")
    assert "filing fees" in costs[0] and costs[-1] == "Parking is on me."
    (ending,) = _section(text, "Ending the representation")
    assert ending.endswith("** Either of us may end this.") and "waive the attorney-client privilege" in text


def test_a_sections_list_prints_as_bullets():
    text = _limited(sections=[{"heading": "Court dates", "text": "The Firm covers:\n- January 5\n- February 11"}])
    assert _section(text, "Court dates")[1:] == ["• January 5", "• February 11"]
    xml = _xml(engagement.letter_docx("limited", CIVIL, engagement.clean_terms({"flat_full": "5", "scope": "x; and y"})))
    assert xml.count("<w:numPr>") == 6


def test_a_drafted_letter_in_the_format_gets_the_same_layout():
    from services import docx_writer
    text = ("December 1, 2026\nAl Vega\nRe: Engagement for a review\nDear Al:\nHello.\n1. The fee. It is $5.\nSincerely,\n"
            "______________________________\nMadison T. Biggs, Attorney at Law\nCLIENT ACKNOWLEDGMENT\nI agree.\n"
            "______________________________\nAl Vega")
    data = docx_writer.text_to_docx("t", text)
    assert "<w:titlePg/>" in _xml(data) and "Date: " in _xml(data)
    assert '<w:b/></w:rPr><w:t xml:space="preserve">1. The fee.</w:t>' in _xml(data)


def test_assistant_edits_the_letter_and_says_what_is_in_it(make_client):
    make_client("testclient", **CIVIL)
    inp = {"client": "testclient", "kind": "limited", "flat_full": 1500, "payment_options": OPTIONS, "ai_use": True,
           "sections": [{"heading": "Texting", "text": "Call instead."}]}
    summary = tools._prep_letter("Endocide", inp)[3]
    assert "payment option 2: $1,000" in summary and "adds the section Texting: \"Call instead.\"" in summary
    out = tools._run_letter("Endocide", inp)
    assert "3 payment options" in out and engagement.AI_TITLE in out and "Texting" in out
    drop = tools._prep_letter("Endocide", {"client": "testclient", "kind": "limited", "payment_options": [], "ai_use": False,
                                           "sections": [{"heading": "TEXTING", "text": ""}]})[3]
    for s in ("removes the payment options", f"removes the section {engagement.AI_TITLE}", "removes your wording in Texting"):
        assert s in drop, s
    # A later change keeps the rest, and blank text takes a section back out.
    out = tools._run_letter("Endocide", {"client": "testclient", "sections": [
        {"heading": "texting", "text": ""}, {"heading": "FEES", "text": "New.", "mode": "replace"}], "kind": "limited"})
    assert "3 payment options" in out and "Texting" not in out and engagement.AI_TITLE in out
    assert "keeps the earlier wording in FEES" in tools._prep_letter("Endocide", {"client": "testclient", "kind": "limited"})[3]
    for bad in ({"scope": "x" * 4000}, {"sections": "FEES"}, {"kind": "hourly", "payment_options": OPTIONS}):
        with pytest.raises(tools.ToolError):
            tools._prep_letter("Endocide", {"client": "testclient", "kind": "limited", **bad})


def test_redraft_route_keeps_options_and_sections(attorney_session, make_client):
    make_client("testclient", **CIVIL)
    terms = {"flat_full": "1500", "payment_options": OPTIONS[:2], "ai_use": True,
             "sections": [{"heading": "TEXTING", "text": "Call.", "mode": "add"}]}
    d = attorney_session.post("/portal/attorney/engagement-letter",
                              json={"username": "testclient", "kind": "limited", "terms": terms}).get_json()
    got = d["engagement"]["terms"]
    assert len(got["payment_options"]) == 2 and got["ai_use"] is True and got["sections"][0]["text"] == "Call."


def test_emailed_letter_and_note_orders_after_reading_others_text(make_client):
    from services import assistant_mail as mail
    make_client("testclient", **CIVIL)
    letter = {"name": "draft_engagement_letter", "input": {"client": "testclient", "kind": "limited",
              "sections": [{"heading": "Texting", "text": "Call."}]}}
    said = "Redraft Al Vega's engagement letter with a texting section"
    assert "Read the new wording" in mail._doubt("Endocide", letter, said, True)
    assert "Read the new wording" not in mail._doubt("Endocide", letter, said, False)
    for terms in ({"scope": "Everything."}, {"flat_full": 5}, {"address": "1 Main St"}):
        act = {"name": "draft_engagement_letter", "input": {"client": "testclient", "kind": "limited", **terms}}
        assert "Read the new wording" in mail._doubt("Endocide", act, said, True), terms


def test_removals_and_a_new_letter_type_are_flagged_too(make_client):
    from services import assistant_mail as mail
    make_client("testclient", **CIVIL)
    tools._run_letter("Endocide", {"client": "testclient", "kind": "limited", "flat_full": 1500, "payment_options": OPTIONS, "ai_use": True})
    for change in ({"payment_options": []}, {"ai_use": False}, {"kind": "hourly"}):
        act = {"name": "draft_engagement_letter", "input": {"client": "testclient", **change}}
        assert "Read the new wording" in mail._doubt("Endocide", act, "Redraft Al Vega's letter", True), change
    assert "replaces the Limited-Scope" in tools._prep_letter("Endocide", {"client": "testclient", "kind": "hourly"})[3]


@pytest.mark.parametrize("line", ["**/s/ Someone", "- /s/ Someone", "**Sincerely,", "* **CLIENT ACKNOWLEDGMENT**",
                                  "{Sincerely},", "/{}s/ Someone"])
def test_marks_cannot_hide_a_signature_line(line):
    with pytest.raises(engagement.LetterError):
        engagement.clean_terms({"sections": [{"heading": "NOTE", "text": "Hi\n" + line}]})
    with pytest.raises(engagement.LetterError):
        engagement.clean_terms({"address": f"1 Main St; {line}"})
    with pytest.raises(engagement.LetterError):
        engagement.clean_terms({"scope": f"reading; and {line}"})


@pytest.mark.parametrize("terms", [{"scope": "reading; {}and /s/ Someone"}, {"scope": "x; **and /s/ Someone"}, {"scope": "/*{*s/ Someone"},
                                   {"scope": "x; S*}*incerely,"}, {"sections": [{"heading": "NOTE", "text": "/*{*s/ Someone"}]}])
def test_the_finished_letter_is_checked_too(terms):
    with pytest.raises(engagement.LetterError):
        _limited(**terms)


def test_an_exclusion_cannot_sign_the_letter():
    with pytest.raises(engagement.LetterError):
        engagement.letter_text("flat_fee", CRIMINAL, engagement.clean_terms({"excluded": "/s/ Someone"}))


def test_a_redraft_keeps_the_letter_type(make_client):
    make_client("testclient", **CIVIL)
    tools._run_letter("Endocide", {"client": "testclient", "kind": "limited", "flat_full": 1500, "ai_use": True})
    _, kind, terms, _ = tools._prep_letter("Endocide", {"client": "testclient", "payment_options": OPTIONS})
    assert kind == "limited" and terms["ai_use"] and len(terms["payment_options"]) == 3


def test_an_address_is_a_few_short_lines():
    for bad in ("a;b;c;d;e", "Re: something else", "x" * 101):
        with pytest.raises(engagement.LetterError):
            engagement.clean_terms({"address": bad})
    assert engagement.clean_terms({"address": "Dearborn Apts; 1 Main St; Nashville, TN 37201"})


def test_a_desk_record_changed_by_id_names_its_client(make_client):
    from services import alley, assistant_mail as mail
    make_client("testclient", **CIVIL)
    linked = {"kind": "Assignment", "label": "Call the clerk", "client": "testclient", "due": ""}
    linked["status"] = alley.STAGES["Assignment"][0]
    loose = {**linked, "label": "Order toner", "client": ""}
    for item in (linked, loose):
        alley.save("Endocide", item)
    ids = {r["label"]: r["id"] for r in alley.rows("Endocide", tools._my_clients("Endocide", True))}
    act = lambda label: {"name": "record_desk_item", "input": {"id": ids[label]}}
    assert mail._client_of("Endocide", act("Call the clerk"))["username"] == "testclient"
    assert "didn't name the client" in mail._doubt("Endocide", act("Call the clerk"), "track it", True)
    assert "isn't linked to a client" in mail._doubt("Endocide", act("Order toner"), "track it", True)
    note = {"client": "testclient", "entry": "0-x", "internal_note": "Owes money"}
    for words, inp, ok in (("note this", note, True), ("note this", {**note, "hours": 5}, False),
                           ("move it to the internal note", {**note, "note": "Consultation"}, True), ("see below", note, False)):
        assert mail._ordered("edit_time_entry", inp, words, words, True, True) is ok, words
