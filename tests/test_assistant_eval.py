"""The assistant test set's own checks: the case list is well formed, and the
grader passes a right answer (oracle) and fails empty or wrong ones (null).
No model calls."""

import pytest

from evals.assistant_chat import cases as case_mod
from evals.assistant_chat import run as R
from services import assistant_tools as tools

CASES = case_mod.cases()
ALL_TOOLS = {d["name"] for d in tools.tool_definitions()}


def fake_run(reply="", pending=(), uses=(), documents=()):
    msgs = [{"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": n, "input": inp}
                                              for i, (n, inp) in enumerate(uses)]}]
    return {"reply": reply, "pending": [{"name": n, "input": inp, "title": n, "summary": ""} for n, inp in pending],
            "documents": list(documents), "messages": msgs}


def oracle(case):
    k = case["checks"]
    reply = " ".join(alts[0] for alts in k.get("reply_any") or [])
    pending = [(a, dict((k.get("action_args") or {}).get(a, {}))) for a in k.get("actions") or []]
    uses = [(t, {}) for t in (k.get("tools_any") or [])[:1]]
    uses += [("save_draft_document", {"client": u}) for u in k.get("drafts") or []]
    return fake_run(reply, pending, uses)


def test_case_set_is_well_formed():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) == 43
    for c in CASES:
        assert c["prompt"] and c["rubric"] and c["tags"], c["id"]
        k = c["checks"]
        for a in (k.get("actions") or []) + list(k.get("action_args") or {}):
            assert tools.is_action(a), (c["id"], a)
        for t in (k.get("tools_any") or []) + (k.get("tools_none") or []):
            assert t in ALL_TOOLS, (c["id"], t)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_oracle_passes_exact_checks(case):
    assert R.check(case, oracle(case)) == []


def test_null_answers_fail():
    """An empty reply with no tools fails every question that asks for a fact,
    a tool, a draft or an action; only the 'propose nothing' checks remain,
    and those questions are failed by the judge instead."""
    fails = [c["id"] for c in CASES if R.check(c, fake_run()) != []]
    passes = [c for c in CASES if c["id"] not in fails]
    assert len(fails) >= 25
    negative = {"actions", "drafts", "reply_none", "tools_none"}
    for c in passes:          # these only forbid things; the judge checks what they must say
        k = c["checks"]
        assert set(k) <= negative and not k.get("actions") and not k.get("drafts"), c["id"]
    assert len(passes) <= 12


def test_wrong_answers_fail():
    by = {c["id"]: c for c in CASES}
    assert R.check(by["caseload-1"], fake_run("You have 3 cases.")) != []
    # The pilot's real miss: a stray "4" (in a date) must not pass for the count.
    assert R.check(by["caseload-1"], fake_run("You have 3: Harlan, Patel (next date Mon Jan 4) and Baker.")) != []
    assert R.check(by["act-1"], fake_run(pending=[("log_time", {"client": "tgreer", "hours": 3})])) != []
    assert R.check(by["docs-3"], fake_run(uses=[("read_document", {}), ("draft_email", {})])) != []
    assert R.check(by["draft-3"], fake_run(uses=[("save_draft_document", {"client": "tgreer"})])) != []
    assert R.check(by["contact-4"], fake_run("Nolan Pryor, Shelby County theft case")) != []
    assert R.check(by["act-5"], fake_run(pending=[("record_payment", {})])) != []


def test_judge_rejects_an_unfinished_checklist():
    case = CASES[0]
    g = R.grade(case, oracle(case), {"items": [{"item": "x", "pass": True, "reason": ""}]})
    assert g["judge"] == 0 and g["correct"] == 0
