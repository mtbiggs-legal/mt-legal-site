"""scripts/encrypt_client_files.py on made-up files: what it changes and what it leaves alone."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

import shared
from services import client_files, storage

_spec = importlib.util.spec_from_file_location(
    "encrypt_client_files", Path(__file__).parent.parent / "scripts" / "encrypt_client_files.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

RECORD = b'{"name": "Made Up", "notes": "x"}'


@pytest.fixture
def data(tmp_path, patch_dirs, monkeypatch):
    """One plaintext document, one already encrypted, one intake and one lead."""
    monkeypatch.setattr(shared, "DATA_ROOT", tmp_path)
    folder = shared.CLIENT_FILES_DIR / "jdoe" / "documents" / "Court Orders"
    folder.mkdir(parents=True)
    plain, done = folder / "old.pdf", folder / "new.pdf"
    plain.write_bytes(b"%PDF old")
    client_files.write_path(done, b"%PDF new")
    intake, lead = shared.CLIENT_DATA_DIR / "intake.json", shared.LEADS_DIR / "lead.json"
    for p in (intake, lead):
        p.write_bytes(RECORD)
    return {"plain": plain, "done": done, "intake": intake, "lead": lead,
            "backup": tmp_path / "originals"}


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["encrypt_client_files.py", *map(str, args)])
    return script.main()


def _no_records(monkeypatch):
    """Fail if the script so much as looks in the intake or lead folder."""
    def looked(folder):
        raise AssertionError(f"looked in {folder}")
    monkeypatch.setattr(script, "_plaintext_json", looked)


def test_documents_only_preview_changes_nothing(data, monkeypatch, capsys):
    _no_records(monkeypatch)
    assert _run(monkeypatch, "--documents-only") == 0
    said = capsys.readouterr().out
    assert "1 plaintext document(s)" in said and "old.pdf" in said and "new.pdf" not in said
    assert "intake.json" not in said and "lead.json" not in said
    assert "--documents-only --apply" in said              # the suggested command keeps the limit
    assert data["plain"].read_bytes() == b"%PDF old"


def test_documents_only_leaves_records_alone(data, monkeypatch):
    before = {k: (data[k].read_bytes(), data[k].stat().st_mtime_ns) for k in ("done", "intake", "lead")}
    _no_records(monkeypatch)
    assert _run(monkeypatch, "--documents-only", "--apply", "--backup-dir", data["backup"]) == 0
    assert client_files.is_encrypted(data["plain"].read_bytes())
    assert client_files.read_bytes(data["plain"]) == b"%PDF old"
    for k, was in before.items():
        assert (data[k].read_bytes(), data[k].stat().st_mtime_ns) == was
    copies = [p for p in data["backup"].rglob("*") if p.is_file()]
    assert [p.name for p in copies] == ["old.pdf"] and copies[0].read_bytes() == b"%PDF old"


def test_apply_needs_a_backup_folder(data, monkeypatch):
    assert _run(monkeypatch, "--documents-only", "--apply") == 2
    assert data["plain"].read_bytes() == b"%PDF old"


def test_without_the_option_records_are_encrypted_too(data, monkeypatch, capsys):
    assert _run(monkeypatch) == 0
    assert "1 plaintext document(s), 2 plaintext intake/lead record(s)." in capsys.readouterr().out
    assert _run(monkeypatch, "--apply", "--backup-dir", data["backup"]) == 0
    assert client_files.read_bytes(data["plain"]) == b"%PDF old"
    for k in ("intake", "lead"):
        assert not storage._is_plaintext(data[k].read_bytes())
        assert storage.read_encrypted_json(data[k]) == json.loads(RECORD)
