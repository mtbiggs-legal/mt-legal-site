"""Removed documents: kept, listed, restored, and deleted for good only on request."""

import pytest

import shared
from services import client_files, document_recovery, storage

U = "testclient"


@pytest.fixture
def doc(make_client, patch_dirs):
    make_client()
    return client_files.write(U, "Motions", "motion.pdf", b"signed motion")


def _delete(session, name="motion.pdf", category="Motions"):
    return session.post("/portal/attorney/delete-document",
                        json={"username": U, "category": category, "filename": name})


def _removed(session):
    return session.get(f"/portal/attorney/removed-documents/{U}").get_json()["items"]


def _post(session, action, item, username=U):
    return session.post(f"/portal/attorney/{action}-document", json={"username": username, "id": item})


def test_delete_then_restore(doc, attorney_session):
    before = doc.stat().st_mtime_ns
    assert _delete(attorney_session).status_code == 200
    assert not doc.exists()
    [item] = _removed(attorney_session)
    assert (item["category"], item["filename"], item["by"]) == ("Motions", "motion.pdf", "Endocide")
    listed = attorney_session.get(f"/portal/attorney/documents/{U}").get_json()["files"]
    assert not any(listed.values())
    r = _post(attorney_session, "restore", item["id"]).get_json()
    assert r["success"] and r["filename"] == "motion.pdf"
    assert client_files.read_bytes(doc) == b"signed motion"
    assert doc.stat().st_mtime_ns == before           # so scans aren't read again
    assert _removed(attorney_session) == []
    kinds = [e["action_type"] for e in storage.load_client(U)["activity_log"]]
    assert kinds[-2:] == ["document_delete", "document_restore"]


def test_restore_never_replaces_a_newer_file(doc, attorney_session):
    _delete(attorney_session)
    client_files.write(U, "Motions", "motion.pdf", b"newer")
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "restore", item["id"]).get_json()["filename"] == "motion_2.pdf"
    assert client_files.read_bytes(doc) == b"newer"
    assert client_files.read_bytes(doc.with_name("motion_2.pdf")) == b"signed motion"


def test_same_name_removed_twice_keeps_both(doc, attorney_session):
    _delete(attorney_session)
    client_files.write(U, "Motions", "motion.pdf", b"second")
    _delete(attorney_session)
    assert len(_removed(attorney_session)) == 2


def test_nothing_readable_is_left_on_disk(doc, attorney_session):
    doc.write_bytes(b"an old plaintext file")          # from before encryption
    _delete(attorney_session)
    folder = shared.CLIENT_FILES_DIR / U / ".removed"
    blobs = [f.read_bytes() for f in folder.iterdir()]
    assert len(blobs) == 2 and not any(b"plaintext" in b or b"motion" in b for b in blobs)
    _post(attorney_session, "restore", _removed(attorney_session)[0]["id"])
    assert client_files.read_bytes(doc) == b"an old plaintext file"


def test_delete_forever(doc, attorney_session):
    _delete(attorney_session)
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]
    assert list((shared.CLIENT_FILES_DIR / U / ".removed").iterdir()) == []
    assert _post(attorney_session, "restore", item["id"]).status_code == 404


def test_failed_removal_leaves_the_document(doc, attorney_session, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(storage, "write_encrypted_json", full)
    assert _delete(attorney_session).status_code == 500
    assert client_files.read_bytes(doc) == b"signed motion"


@pytest.mark.parametrize("bad", ["../motion", "", None, 5, ["x"], "20261221000000000000-zzzzzzzz"])
def test_bad_ids(doc, attorney_session, bad):
    assert _post(attorney_session, "restore", bad).status_code in (400, 404)
    assert _post(attorney_session, "purge", bad).status_code in (400, 404)
    assert doc.exists()


def test_another_clients_item_cannot_be_used(doc, make_client, attorney_session):
    make_client("second")
    _delete(attorney_session)
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "restore", item["id"], "second").status_code == 404
    assert _post(attorney_session, "purge", item["id"], "second").status_code == 404
    assert len(_removed(attorney_session)) == 1


def test_only_the_assigned_attorney(doc, other_attorney_session):
    client_files.delete(doc)
    item = document_recovery.items(U)[0]["id"]
    assert other_attorney_session.get(f"/portal/attorney/removed-documents/{U}").status_code == 404
    assert _post(other_attorney_session, "restore", item).status_code == 404
    assert _post(other_attorney_session, "purge", item).status_code == 404


def test_clients_cannot_reach_it(doc, client_session):
    client_files.delete(doc)
    item = document_recovery.items(U)[0]["id"]
    assert client_session.get(f"/portal/attorney/removed-documents/{U}").status_code in (302, 401, 403, 404)
    assert _post(client_session, "restore", item).status_code in (302, 401, 403, 404)
    assert document_recovery.items(U)


def test_the_mac_export_leaves_them_out(doc):
    import io
    import zipfile
    from services import client_export
    client_files.delete(doc)
    buf = io.BytesIO()
    client_export.build_zip(buf)
    assert not any(n.endswith("motion.pdf") for n in zipfile.ZipFile(buf).namelist())


def _private(name):
    return storage.read_encrypted_json(shared.CLIENT_FILES_DIR / U / ".private" / name)


def test_delete_forever_erases_every_copy_of_the_text(doc, attorney_session):
    import json
    from services import assistant_tools, doc_index, doc_review
    text = "A confidential draft paragraph that must not survive deletion."
    saved = json.loads(assistant_tools.save_draft_document("Endocide", U, "Letter", text))
    name = saved["filename"]
    key = f"Drafts/{name}"
    storage.write_encrypted_json(doc_index._path(U), {key: {"sig": "1:1", "pages": [text]}})
    storage.write_encrypted_json(doc_review._path(U), {key: {"sig": "1:1", "summary": text}})
    _delete(attorney_session, name, "Drafts")
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]
    for f in ("drafts.json", "doc-index.json", "doc-reviews.json"):
        assert "confidential" not in json.dumps(_private(f))
    assert _private("drafts.json")[0]["version"] == 1


def test_delete_forever_keeps_a_newer_files_index(doc, attorney_session):
    from services import doc_index
    _delete(attorney_session)
    new = client_files.write(U, "Motions", "motion.pdf", b"newer")
    entry = {"sig": doc_index.signature(new), "pages": ["newer"]}
    storage.write_encrypted_json(doc_index._path(U), {"Motions/motion.pdf": entry})
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]
    assert _private("doc-index.json") == {"Motions/motion.pdf": entry}


def test_delete_forever_stops_if_the_history_is_unreadable(doc, attorney_session):
    import json
    from services import assistant_tools, draft_versions
    saved = json.loads(assistant_tools.save_draft_document("Endocide", U, "Letter", "x" * 60))
    _delete(attorney_session, saved["filename"], "Drafts")
    draft_versions._path(U).write_bytes(b"damaged")
    [item] = _removed(attorney_session)
    assert "error" in _post(attorney_session, "purge", item["id"]).get_json()
    assert len(_removed(attorney_session)) == 1


def test_errors_do_not_log_file_names(doc, attorney_session, monkeypatch, caplog):
    def locked(*a, **k):
        raise PermissionError(13, "denied", str(doc))
    monkeypatch.setattr(document_recovery, "keep", locked)
    assert _delete(attorney_session).status_code == 500
    assert "PermissionError" in caplog.text and "motion.pdf" not in caplog.text


@pytest.mark.parametrize("name", ["doc-index.json", "doc-reviews.json"])
def test_delete_forever_stops_if_a_text_store_is_unreadable(doc, attorney_session, name):
    _delete(attorney_session)
    p = shared.CLIENT_FILES_DIR / U / ".private" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"damaged")
    [item] = _removed(attorney_session)
    assert "nothing was deleted" in _post(attorney_session, "purge", item["id"]).get_json()["error"]
    assert len(_removed(attorney_session)) == 1 and p.read_bytes() == b"damaged"


def test_a_draft_moved_to_another_folder_is_erased_too(doc, attorney_session):
    import json
    from services import assistant_tools
    saved = json.loads(assistant_tools.save_draft_document("Endocide", U, "Letter", "confidential " * 9))
    src = doc.parent.parent / "Drafts" / saved["filename"]
    src.replace(doc.parent / "Final.docx")                      # as a move in Drive does
    _delete(attorney_session, "Final.docx")
    [item] = _removed(attorney_session)
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]
    assert _private("drafts.json")[0]["text"] == ""


def test_text_read_after_removal_is_not_saved(doc, attorney_session):
    from services import doc_review
    _delete(attorney_session)
    doc_review._save_entry(U, "Motions/motion.pdf", {"summary": "late"})
    assert doc_review.load(U) == {}


def test_a_draft_edited_and_moved_is_erased_but_others_are_kept(doc, attorney_session):
    import json
    from services import assistant_tools
    save = lambda t: json.loads(assistant_tools.save_draft_document("Endocide", U, t, f"{t} confidential " * 5))["filename"]
    moved, kept, removed = save("Moved"), save("Kept"), save("Removed")
    drafts = doc.parent.parent / "Drafts"
    client_files.write_path(drafts / moved, b"edited in Word")
    (drafts / moved).replace(doc.parent / "Final.docx")
    _delete(attorney_session, removed, "Drafts")
    _delete(attorney_session, "Final.docx")
    item = next(i for i in _removed(attorney_session) if i["filename"] == "Final.docx")
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]
    text = {r["filename"]: bool(r["text"]) for r in _private("drafts.json")}
    assert text == {moved: False, kept: True, removed: True}


def test_delete_forever_waits_for_a_running_discovery_review(doc, attorney_session):
    from services import discovery_review
    _delete(attorney_session)
    [item] = _removed(attorney_session)
    discovery_review._save(U, {"id": "live", "status": "running"})
    discovery_review._running.add("live")
    try:
        assert "review is running" in _post(attorney_session, "purge", item["id"]).get_json()["error"]
        assert len(_removed(attorney_session)) == 1
    finally:
        discovery_review._running.discard("live")
    assert _post(attorney_session, "purge", item["id"]).get_json()["success"]    # interrupted reviews don't block
