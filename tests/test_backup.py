"""Backups: round trip, tampering, wrong keys, the check, the download."""

import importlib.util
import io
import json
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import shared
from conftest import put_record
from services import backup, briefing, client_files, db, storage

_spec = importlib.util.spec_from_file_location(
    "backup_data", Path(__file__).parent.parent / "scripts" / "backup_data.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


@pytest.fixture
def server(tmp_path, patch_dirs, monkeypatch):
    """A data disk with a client, a document and a folder nobody told the backup about."""
    root = tmp_path / "disk"
    root.mkdir()
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(shared, "DATA_ROOT", root)
    monkeypatch.setattr(shared, "DB_PATH", root / "db" / "mt-legal.db")
    monkeypatch.setattr(shared, "CLIENT_FILES_DIR", root / "client-files")
    monkeypatch.setattr(shared, "FIRM_SETTINGS_DIR", root / "firm-settings")
    put_record({"username": "jdoe", "client_name": "Jane Doe"})
    client_files.write("jdoe", "Court Orders", "order.txt", b"the order")
    for name in ("brand-new/x.json", "locks/l", "lost+found/y", "client-files/half.tmp"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("{}")
    yield root
    db.close_all()


def _data_key():
    import os
    return os.environ["DATA_ENCRYPTION_KEY"]


def _backup_key():
    import os
    return os.environ["BACKUP_ENCRYPTION_KEY"]


def test_round_trip(server, tmp_path):
    bak = backup.create(tmp_path / "out")
    assert b"jdoe" not in bak.read_bytes() and [p.name for p in bak.parent.iterdir()] == [bak.name]
    to = tmp_path / "restored"
    assert backup.restore(bak, to) == 3
    assert {p.relative_to(to).as_posix() for p in to.rglob("*") if p.is_file()} == {
        "db/mt-legal.db", "client-files/jdoe/documents/Court Orders/order.txt", "brand-new/x.json"}
    assert client_files.read_bytes(to / "client-files/jdoe/documents/Court Orders/order.txt") == b"the order"


def test_a_project_folder_gives_only_its_data(server, tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "BASE_DIR", server)
    (server / ".env").write_text("SECRET=1")
    names = {p.relative_to(server).as_posix() for p in backup._sources(server)}
    assert names == {"client-files/jdoe/documents/Court Orders/order.txt"}


def test_old_backups_still_restore(server, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("client-accounts/c1.json", b"record")
    old = tmp_path / "old.bak"
    old.write_bytes(Fernet(_backup_key().encode()).encrypt(buf.getvalue()))
    assert backup.restore(old, tmp_path / "r") == 1


def test_a_large_backup_uses_little_memory(server, tmp_path):
    import os
    import tracemalloc
    (server / "client-files" / "big.bin").write_bytes(os.urandom(25_000_000))
    tracemalloc.start()
    try:
        backup.create(tmp_path / "out")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 12_000_000


def test_damage_and_wrong_keys_are_caught(server, tmp_path):
    bak = backup.create(tmp_path / "out")
    raw = bak.read_bytes()
    flipped = bytearray(raw)
    flipped[len(raw) // 2] ^= 1
    for n, bad in enumerate((bytes(flipped), raw[:-40], raw[:20], b"", raw + b"x")):
        (tmp_path / "bad.bak").write_bytes(bad)
        with pytest.raises(backup.BackupError):
            backup.restore(tmp_path / "bad.bak", tmp_path / f"r{n}")
    with pytest.raises(backup.BackupError, match="wrong"):
        backup.restore(bak, tmp_path / "r", Fernet.generate_key().decode())
    with pytest.raises(backup.BackupError, match="not a valid"):
        backup.restore(bak, tmp_path / "r", "nonsense")


def test_restore_refuses_a_used_folder_and_unsafe_paths(server, tmp_path):
    bak = backup.create(tmp_path / "out")
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "a").write_text("x")
    with pytest.raises(backup.BackupError, match="not empty"):
        backup.restore(bak, tmp_path / "used")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.txt", b"x")
    (tmp_path / "evil.bak").write_bytes(Fernet(_backup_key().encode()).encrypt(buf.getvalue()))
    with pytest.raises(backup.BackupError, match="Unsafe"):
        backup.restore(tmp_path / "evil.bak", tmp_path / "r")
    assert not (tmp_path / "evil.txt").exists()


def test_where_a_backup_may_go_and_that_it_needs_a_key(server, tmp_path, monkeypatch):
    for bad in (shared.BASE_DIR / "backups", server / "backups"):
        with pytest.raises(SystemExit):
            backup.create(bad)
    monkeypatch.delenv("BACKUP_ENCRYPTION_KEY")
    with pytest.raises(backup.BackupError):
        backup.create(tmp_path / "out")


def test_check_reads_everything(server, tmp_path):
    bak = backup.create(tmp_path / "out")
    r = backup.check(bak, _backup_key(), _data_key())
    assert (r["clients"], r["documents"], r["files"], r["problems"]) == (1, 1, 3, [])
    r = backup.check(bak, _backup_key(), Fernet.generate_key().decode())
    assert r["clients"] == 0 and any("jdoe" in p for p in r["problems"]) and len(r["problems"]) >= 2


def test_the_check_command_asks_for_the_keys(server, tmp_path, monkeypatch, capsys):
    bak = backup.create(tmp_path / "out")
    answers = iter([_backup_key(), "\x16" + _data_key() + " "])
    monkeypatch.setattr(script.getpass, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(sys, "argv", ["backup_data.py", "check", str(bak)])
    assert script.main() == 0
    out = capsys.readouterr().out
    assert "GOOD" in out and "1 client records" in out and _data_key() not in out


def test_download(server, tmp_path, attorney_session):
    assert attorney_session.get("/portal/attorney/backup/status").get_json() == {
        "configured": True, "last_download": "", "size": 0}
    r = attorney_session.post("/portal/attorney/backup/download")
    assert r.status_code == 200 and ".bak" in r.headers["Content-Disposition"]
    (tmp_path / "got.bak").write_bytes(r.data)
    r.close()
    assert backup.check(tmp_path / "got.bak", _backup_key(), _data_key())["problems"] == []
    assert backup.status()["last_download"] and not backup._busy.locked()
    assert "backup_download" in [r["action"] for r in db.conn().execute("SELECT action FROM audit_log")]


def test_an_abandoned_download_isnt_counted_and_frees_the_next(server, attorney_session):
    r = attorney_session.post("/portal/attorney/backup/download", buffered=False)
    r.close()
    assert not backup._busy.locked() and backup.status()["last_download"] == ""


def test_download_refusals(server, attorney_session, monkeypatch):
    with backup._busy:
        assert attorney_session.post("/portal/attorney/backup/download").status_code == 409
    monkeypatch.setattr(backup, "write", lambda fh: 1 / 0)
    assert attorney_session.post("/portal/attorney/backup/download").status_code == 500
    assert not backup._busy.locked()
    monkeypatch.delenv("BACKUP_ENCRYPTION_KEY")
    assert attorney_session.get("/portal/attorney/backup/status").get_json()["configured"] is False


def test_a_failure_after_the_backup_is_made_frees_the_next(server, attorney_session, monkeypatch):
    from blueprints import backup as routes
    made = []
    real = backup.prepare
    monkeypatch.setattr(backup, "prepare", lambda: made.append(real()) or made[0])
    monkeypatch.setattr(routes.audit, "record", lambda *a, **k: 1 / 0)
    try:
        attorney_session.post("/portal/attorney/backup/download")
    except ZeroDivisionError:
        pass
    assert made and not made[0].exists() and not backup._busy.locked()


def test_only_the_attorney(server, client_session, client):
    for who in (client_session, client):
        assert who.post("/portal/attorney/backup/download").status_code in (302, 401, 403, 404)


def test_briefing_reminder(server, monkeypatch):
    also = lambda: " ".join(dict(briefing.build()["sections"]).get("Also", []))
    assert "No backup has been downloaded" in also()
    when = lambda d: storage.write_json(backup._state_path(), {
        "last_download": (datetime.now() - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%S"), "size": 1})
    when(2)
    assert "backup" not in also()
    when(9)
    assert "9 days ago" in also()


# ── The Mac's one-file check (scripts/mac/check_backup.py) ──

_mac_spec = importlib.util.spec_from_file_location(
    "check_backup", Path(__file__).parent.parent / "scripts" / "mac" / "check_backup.py")
mac = importlib.util.module_from_spec(_mac_spec)
_mac_spec.loader.exec_module(mac)


def test_the_mac_check_agrees_with_the_portal(server, tmp_path, monkeypatch):
    big = bytes(range(256)) * 12000                         # over two pieces of the file
    client_files.write("jdoe", "Court Orders", "big.bin", big)
    bak = backup.create(tmp_path / "out")
    good = backup.check(bak, _backup_key(), _data_key())
    assert mac.check(bak, _backup_key(), _data_key()) == good
    assert good["clients"] == 1 and good["documents"] == 2 and not good["problems"]
    other = Fernet.generate_key().decode()
    assert mac.check(bak, _backup_key(), other)["problems"]
    with pytest.raises(mac.CheckError):
        mac.check(bak, other, _data_key())
    raw = bak.read_bytes()
    for bad in (raw[:-1], raw[:len(raw) // 2], raw + b"x", raw[:100] + bytes([raw[100] ^ 1]) + raw[101:], b"nope"):
        bak.write_bytes(bad)
        with pytest.raises(mac.CheckError):
            mac.check(bak, _backup_key(), _data_key())


def test_the_mac_check_finds_the_newest_download(server, tmp_path, monkeypatch, capsys):
    import os
    downloads = tmp_path / "Downloads"
    bak = backup.create(downloads)
    old = downloads / "mt-legal-20200101-0000.bak"
    old.write_bytes(b"old")
    os.utime(old, (1, 1))
    monkeypatch.setattr(mac.Path, "home", lambda: tmp_path)
    keys = [_backup_key(), _data_key()]
    monkeypatch.setattr(mac.getpass, "getpass", lambda prompt: keys.pop(0) + "\x16")
    assert mac.main([]) == 0
    said = capsys.readouterr().out
    assert bak.name in said and "GOOD" in said
    assert mac.main([str(tmp_path / "gone.bak")]) == 1
