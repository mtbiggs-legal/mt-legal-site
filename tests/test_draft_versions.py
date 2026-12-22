"""Revising a saved draft: a new version each time, nothing lost."""

import json

import pytest

import shared
from services import assistant_tools as tools
from services import client_files, doc_index, document_recovery, draft_versions

ME, U = "Endocide", "testclient"
V1 = "MOTION TO CONTINUE\n\nThe defendant asks the Court to continue the hearing.\n\nSecond paragraph, long."
V2 = V1.replace(", long", "")


@pytest.fixture(autouse=True)
def _client(make_client, patch_dirs):
    make_client()


def _save(content=V1, title="Motion to Continue", **kw):
    return json.loads(tools.save_draft_document(ME, U, title, content, **kw))


def _read(name):
    return json.loads(tools.read_draft(ME, U, "Drafts/" + name))


def _path(name):
    return shared.CLIENT_FILES_DIR / U / "documents" / "Drafts" / name


def test_revision_is_a_new_file_and_the_first_is_untouched():
    a = _save()
    before = _path(a["filename"]).read_bytes()
    b = _save(V2, revision_of=a["revision_of"])
    assert b["version"] == 2 and "_v2_" in b["filename"]
    assert _path(a["filename"]).read_bytes() == before
    d = _read(b["filename"])
    assert d["untrusted_draft_text"] == V2 and [v["version"] for v in d["versions"]] == [1, 2]
    assert _read(a["filename"])["untrusted_draft_text"] == V1
    assert _save(V1, revision_of=b["revision_of"])["version"] == 3        # going back


def test_same_title_without_revision_is_a_separate_draft():
    a, b = _save(), _save()
    assert a["filename"] != b["filename"] and b["version"] == 1
    assert len(_read(b["filename"])["versions"]) == 1


def test_cannot_revise_over_a_newer_version():
    a = _save()
    b = _save(V2, revision_of=a["revision_of"])
    with pytest.raises(tools.ToolError, match=b["filename"]):
        _save(V2 + " x", revision_of=a["revision_of"])
    assert len(list(_path("").iterdir())) == 2


def test_word_edits_are_read_and_never_overwritten(monkeypatch):
    a = _save()
    client_files.write_path(_path(a["filename"]), b"edited in Word")
    with pytest.raises(tools.ToolError, match="edited after"):
        _save(V2, revision_of=a["revision_of"])
    monkeypatch.setattr(doc_index, "extract_pages", lambda p, raw=None: ["JANE DOE,\n)\nMy edit."])
    d = _read(a["filename"])
    assert d["edited_in_word"] and d["untrusted_draft_text"] == "JANE DOE,\nMy edit."
    assert _save(V2, revision_of=d["revision_of"])["version"] == 2


def test_a_draft_from_before_versions(monkeypatch):
    client_files.write(U, "Drafts", "DRAFT_Old.docx", b"old word file")
    monkeypatch.setattr(doc_index, "extract_pages", lambda p, raw=None: ["Old text."])
    d = _read("DRAFT_Old.docx")
    assert d["untrusted_draft_text"] == "Old text." and not d["edited_in_word"]
    b = _save(V2, revision_of=d["revision_of"])
    assert b["version"] == 2 and [v["version"] for v in _read(b["filename"])["versions"]] == [1, 2]


def test_removed_and_restored_version():
    a = _save()
    b = _save(V2, revision_of=a["revision_of"])
    client_files.delete(_path(b["filename"]))
    c = _save(V2 + " Again.", revision_of=a["revision_of"])    # version 1 is the latest left
    assert c["version"] == 3 and c["filename"] != b["filename"]
    document_recovery.restore(U, document_recovery.items(U)[0]["id"])
    assert [v["version"] for v in _read(c["filename"])["versions"]] == [1, 2, 3]


@pytest.mark.parametrize("bad", ["Drafts/none.docx@0123456789abcdef", "Drafts/../Motions/x.docx@0123456789abcdef",
                                 "Motions/x.docx@0123456789abcdef", "junk"])
def test_bad_revision_of(bad):
    with pytest.raises(tools.ToolError):
        _save(revision_of=bad)
    assert not _path("").exists() or not list(_path("").iterdir())


def test_another_clients_draft_cannot_be_revised(make_client):
    make_client("second", client_name="Second Person")
    a = _save()
    with pytest.raises(tools.ToolError):
        tools.save_draft_document(ME, "second", "X", V2, revision_of=a["revision_of"])
    make_client("theirs", client_name="Their Person", assigned_attorney="SophiaH")
    with pytest.raises(tools.ToolError):
        tools.read_draft(ME, "theirs", "Drafts/x.docx")


def test_engagement_letter_and_other_folders_are_refused(make_client):
    a = _save()
    client_files.write(U, "Motions", "filed.docx", b"x")
    with pytest.raises(tools.ToolError, match="read_document"):
        tools.read_draft(ME, U, "Motions/filed.docx")
    make_client(engagement_letter={"filename": a["filename"], "category": "Drafts"})
    with pytest.raises(tools.ToolError, match="draft_engagement_letter"):
        _save(V2, revision_of=a["revision_of"])


def test_unreadable_history_stops_the_save():
    a = _save()
    p = draft_versions._path(U)
    p.write_bytes(b"damaged")
    with pytest.raises(tools.ToolError):
        _save(V2, revision_of=a["revision_of"])
    assert p.read_bytes() == b"damaged"


def test_history_is_encrypted_and_text_is_not_logged():
    _save()
    assert b"continue the hearing" not in draft_versions._path(U).read_bytes()
