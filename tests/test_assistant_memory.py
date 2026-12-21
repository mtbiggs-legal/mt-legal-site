"""Assistant memory: saved chats survive a restart, client facts, firm preferences."""

import json

import pytest

import shared
from services import assistant, assistant_memory as memory, assistant_tools as tools
from tests.test_assistant import _resp, _script, _tool, clients  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _fresh():
    assistant._conversations.clear()
    yield
    assistant._conversations.clear()


def _restart():
    """What a redeploy does to the in-memory chats."""
    assistant._conversations.clear()


# ── Saved chats ──────────────────────────────────────────────────────────────

def test_chat_survives_a_restart(attorney_session, clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "Hello."}))
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "Hi there"})
    _restart()
    h = attorney_session.get("/portal/attorney/assistant/history").get_json()
    assert [m["text"] for m in h["messages"]] == ["Hi there", "Hello."]


def test_saved_chat_is_encrypted(attorney_session, clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "Greer's court is Tuesday."}))
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "When is Greer's court?"})
    files = list((shared.FIRM_SETTINGS_DIR / "assistant-chats").glob("*.json"))
    assert len(files) == 1 and b"Greer" not in files[0].read_bytes()


def test_pending_confirmation_survives_a_restart(attorney_session, clients, monkeypatch):
    from services import storage
    _script(monkeypatch,
            _resp(_tool("log_time", {"client": "greer", "hours": 0.5, "note": "Call"}), stop="tool_use"),
            _resp({"type": "text", "text": "Logged."}))
    pend = attorney_session.post("/portal/attorney/assistant/message",
                                 json={"text": "Log half an hour"}).get_json()["pending"]
    _restart()
    r = attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: True}})
    assert r.get_json()["reply"] == "Logged."
    assert storage.load_client("tgreer")["billing_log"][-1]["note"] == "Call"


def test_recent_chats_list_and_reopen(attorney_session, clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "One."}), _resp({"type": "text", "text": "Two."}))
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "First question"})
    attorney_session.post("/portal/attorney/assistant/reset")
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "Second question"})
    chats = attorney_session.get("/portal/attorney/assistant/chats").get_json()["chats"]
    assert [c["title"] for c in chats] == ["Second question", "First question"]
    d = attorney_session.post("/portal/attorney/assistant/open", json={"id": chats[1]["id"]}).get_json()
    assert [m["text"] for m in d["messages"]] == ["First question", "One."]
    assert attorney_session.get("/portal/attorney/assistant/history").get_json()["messages"][0]["text"] \
        == "First question"


def test_delete_chat(attorney_session, clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "One."}))
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "Delete me"})
    cid = attorney_session.get("/portal/attorney/assistant/chats").get_json()["chats"][0]["id"]
    attorney_session.post("/portal/attorney/assistant/delete", json={"id": cid})
    assert attorney_session.get("/portal/attorney/assistant/chats").get_json()["chats"] == []
    assert attorney_session.get("/portal/attorney/assistant/history").get_json()["messages"] == []


def test_another_attorneys_chat_cannot_be_opened(clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "Private."}))
    conv = assistant.get_conversation("", "Endocide")
    assistant.send_message(conv, "Secret")
    _restart()
    assert memory.load_chat(conv["id"], "SophiaH") is None
    assert assistant.get_conversation(conv["id"], "SophiaH")["id"] != conv["id"]
    assert memory.list_chats("SophiaH") == []
    assistant.delete_conversation(conv["id"], "SophiaH")              # not hers: nothing deleted
    assert memory.load_chat(conv["id"], "Endocide") is not None


def test_chat_ids_cannot_reach_other_files():
    assert memory.load_chat("../../etc/passwd", "Endocide") is None
    assert memory._chat_path("../x") is None


def test_old_chats_expire(clients, monkeypatch):
    _script(monkeypatch, _resp({"type": "text", "text": "Old."}))
    conv = assistant.get_conversation("", "Endocide")
    assistant.send_message(conv, "Old chat")
    conv["updated"] -= (memory.CHAT_KEEP_DAYS + 1) * 86400
    memory.save_chat(conv)
    _restart()
    assert memory.load_chat(conv["id"], "Endocide") is None
    assert memory.list_chats("Endocide") == []
    assert not list((shared.FIRM_SETTINGS_DIR / "assistant-chats").glob("*.json"))


# ── Client facts ─────────────────────────────────────────────────────────────

def test_remember_fact_waits_for_confirmation_and_appears_in_details(attorney_session, clients, monkeypatch):
    _script(monkeypatch,
            _resp(_tool("remember_fact", {"client": "greer", "fact": "ADA on the case is Pat Lee."}),
                  stop="tool_use"),
            _resp({"type": "text", "text": "Saved."}))
    pend = attorney_session.post("/portal/attorney/assistant/message",
                                 json={"text": "Remember the ADA is Pat Lee"}).get_json()["pending"]
    assert "Pat Lee" in pend[0]["summary"] and memory.facts("tgreer") == []      # nothing yet
    attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: True}})
    details = json.loads(tools.get_client_details("Endocide", "greer"))
    assert [f["fact"] for f in details["remembered_facts"]] == ["ADA on the case is Pat Lee."]


def test_facts_are_private_encrypted_and_forgettable(clients):
    f = memory.add_fact("tgreer", "Prefers texts after 5pm", "Endocide")
    path = shared.CLIENT_FILES_DIR / "tgreer" / ".private" / "memory.json"
    assert b"texts" not in path.read_bytes()
    assert "Forget" in tools.prepare_action("Endocide", "forget_fact",
                                            {"client": "greer", "fact_id": f["id"]})["title"]
    tools.run_action("Endocide", "forget_fact", {"client": "greer", "fact_id": f["id"]})
    assert memory.facts("tgreer") == []


def test_cannot_remember_for_another_attorneys_client(clients):
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "remember_fact", {"client": "Not Mine", "fact": "x"})


def test_fact_text_limits(clients):
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "remember_fact", {"client": "greer", "fact": "  "})
    with pytest.raises(tools.ToolError):
        tools.prepare_action("Endocide", "remember_fact", {"client": "greer", "fact": "x" * 501})


# ── Preferences ──────────────────────────────────────────────────────────────

def test_saved_preference_reaches_the_instructions(clients):
    assert "saved preferences" not in assistant.system_prompt("Endocide")
    tools.run_action("Endocide", "save_preference", {"preference": "Sign letters 'Best regards'."})
    prompt = assistant.system_prompt("Endocide")
    assert "Sign letters 'Best regards'." in prompt
    pid = memory.preferences("Endocide")[0]["id"]
    assert f"[{pid}]" in prompt
    tools.run_action("Endocide", "forget_preference", {"preference_id": pid})
    assert "Best regards" not in assistant.system_prompt("Endocide")


def test_preferences_belong_to_one_attorney(clients):
    tools.run_action("Endocide", "save_preference", {"preference": "Always cc the paralegal."})
    pid = memory.preferences("Endocide")[0]["id"]
    assert "paralegal" not in assistant.system_prompt("SophiaH")       # never in another's prompt
    assert memory.preferences("SophiaH") == []
    with pytest.raises(tools.ToolError):                               # and she can't remove it
        tools.prepare_action("SophiaH", "forget_preference", {"preference_id": pid})
    assert memory.preferences("Endocide")[0]["id"] == pid


def test_the_prompt_sent_to_the_model_carries_only_my_preferences(attorney_session, clients, monkeypatch):
    memory.add_preference("SophiaH", "Write everything in French.")
    memory.add_preference("Endocide", "Lead with the court date.")
    calls = _script(monkeypatch, _resp({"type": "text", "text": "Ok."}))
    attorney_session.post("/portal/attorney/assistant/message", json={"text": "Hi"})
    system = calls[0]["system"][0]["text"]
    assert "Lead with the court date." in system and "French" not in system


def test_preference_needs_confirmation(attorney_session, clients, monkeypatch):
    _script(monkeypatch,
            _resp(_tool("save_preference", {"preference": "Always cc the paralegal."}), stop="tool_use"),
            _resp({"type": "text", "text": "Okay."}))
    pend = attorney_session.post("/portal/attorney/assistant/message",
                                 json={"text": "From now on cc the paralegal"}).get_json()["pending"]
    assert pend[0]["title"] == "Save preference" and memory.preferences("Endocide") == []
    attorney_session.post("/portal/attorney/assistant/confirm", json={"decisions": {pend[0]["id"]: False}})
    assert memory.preferences("Endocide") == []


def test_memory_routes_require_attorney(client, client_session):
    for c in (client, client_session):
        assert c.get("/portal/attorney/assistant/chats").status_code in (302, 401, 403, 404)
        assert c.post("/portal/attorney/assistant/open", json={"id": "x"}).status_code in (302, 401, 403, 404)
        assert c.post("/portal/attorney/assistant/delete", json={"id": "x"}).status_code in (302, 401, 403, 404)
