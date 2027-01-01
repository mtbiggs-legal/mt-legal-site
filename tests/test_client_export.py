"""The nightly client-files export to the firm Mac: crypto, request checks, the
route, the per-client files, and the Mac-side unpack."""

import csv
import importlib.util
import io
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

import app as app_module
import shared
from conftest import put_record
from services import client_export, client_files, export_crypto

_spec = importlib.util.spec_from_file_location(
    "client_export_mac", Path(__file__).parent.parent / "scripts" / "client_export_mac.py")
mac = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mac)


@pytest.fixture
def key():
    return export_crypto.new_key_file()


@pytest.fixture
def enabled(key, monkeypatch):
    monkeypatch.setattr(shared, "CLIENT_EXPORT_PUBLIC_KEY", export_crypto.public_setting(key))
    client_export.reset_state()
    yield key
    client_export.reset_state()


@pytest.fixture(scope="module")
def portal_app():
    a = app_module.create_app("portal")
    a.config.update(TESTING=True, CSRF_ENABLED=False, RATE_LIMITS_ENABLED=False)
    return a


@pytest.fixture
def portal(portal_app, patch_dirs):
    with portal_app.test_client() as c:
        yield c


def _encrypt(data: bytes, key: dict, chunk_size=1000) -> bytes:
    _, box = export_crypto.parse_public_setting(export_crypto.public_setting(key))
    out = io.BytesIO()
    with export_crypto.EncryptingWriter(out, box, chunk_size=chunk_size) as w:
        w.write(data)
    return out.getvalue()


def _decrypt(raw: bytes, key: dict) -> bytes:
    out = io.BytesIO()
    export_crypto.decrypt_stream(io.BytesIO(raw).read, key, out)
    return out.getvalue()


def _headers(key, ts=None, nonce=None):
    ts = str(int(time.time())) if ts is None else ts
    nonce = nonce or os.urandom(18).hex()
    return {"X-Export-Timestamp": ts, "X-Export-Nonce": nonce,
            "X-Export-Signature": export_crypto.sign_request(key, ts, nonce)}


def _seed():
    put_record({
        "username": "jdoe", "client_name": "Jane Doe", "case_type": "DUI", "court": "General Sessions",
        "case_no": "24-CR-1", "charges": ["DUI 1st"], "next_court_date": "2027-01-10",
        "next_court_setting": {"time": "9:00 AM", "setting_type": "Arraignment"},
        "legal_issue_summary": "First-offense DUI.",
        "engagement_letter": {"title": "Engagement Letter", "category": "Drafts",
                              "filename": "DRAFT_Engagement.docx", "at": "2026-12-01T10:00:00"},
        "messages": [{"from": "client", "date": "2026-12-02", "text": "When is court?"}],
        "billing_log": [
            {"date": "2026-12-01", "hours": 1.5, "category": "Consult", "note": "Initial consult"},
            {"date": "2026-12-03", "hours": 0.1, "note": "Read notice", "auto": True,
             "billable": False, "pending_review": True},
            {"date": "2026-12-04", "hours": 0.2, "note": "Rejected one", "auto": True,
             "billable": False, "pending_review": False, "rejected": True,
             "reviewed_at": "2026-12-05T00:00:00"},
        ],
    })
    put_record({"username": "rroe", "client_name": "R/oe: \"Test\"", "billing_log": []})
    client_files.write("jdoe", "Drafts", "DRAFT_Engagement.docx", b"draft-bytes")
    client_files.write("jdoe", "Court Orders", "order.pdf", b"%PDF-order")


# ── Crypto ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("size", [0, 1, 999, 1000, 1001, 5000])
def test_stream_round_trip(key, size):
    data = os.urandom(size)
    raw = _encrypt(data, key)
    assert data not in raw or size < 16          # a byte or two turns up in random output by chance
    assert _decrypt(raw, key) == data


def test_wrong_key_truncation_and_tampering_fail(key):
    raw = _encrypt(os.urandom(3000), key)
    with pytest.raises(export_crypto.ExportCryptoError):
        _decrypt(raw, export_crypto.new_key_file())
    for cut in (len(raw) - 1, len(raw) - 1016 - 4):     # mid-chunk, and a whole last chunk
        with pytest.raises(export_crypto.ExportCryptoError):
            _decrypt(raw[:cut], key)
    bad = bytearray(raw)
    bad[-5] ^= 1
    with pytest.raises(export_crypto.ExportCryptoError):
        _decrypt(bytes(bad), key)
    with pytest.raises(export_crypto.ExportCryptoError):
        _decrypt(raw + b"x", key)


def test_signatures(key):
    sign, _ = export_crypto.parse_public_setting(export_crypto.public_setting(key))
    sig = export_crypto.sign_request(key, "100", "n" * 20)
    assert export_crypto.verify_request(sign, "100", "n" * 20, sig)
    assert not export_crypto.verify_request(sign, "101", "n" * 20, sig)
    other = export_crypto.sign_request(export_crypto.new_key_file(), "100", "n" * 20)
    assert not export_crypto.verify_request(sign, "100", "n" * 20, other)
    assert not export_crypto.verify_request(sign, "100", "n" * 20, "garbage!")


def test_bad_public_setting_is_a_startup_problem(tmp_path):
    from config import Settings
    s = Settings(env={"CLIENT_EXPORT_PUBLIC_KEY": "not-a-key"}, base_dir=tmp_path)
    assert any("CLIENT_EXPORT_PUBLIC_KEY" in p for p in s.problems)


# ── Request checks ───────────────────────────────────────────────────────────

def test_check_request(enabled):
    key = enabled
    h = _headers(key)
    args = (h["X-Export-Timestamp"], h["X-Export-Nonce"], h["X-Export-Signature"])
    assert client_export.check_request(*args) is not None
    with pytest.raises(client_export.Refused) as exc:          # same nonce again
        client_export.check_request(*args)
    assert exc.value.reason == "replayed request"
    h2 = _headers(key)
    with pytest.raises(client_export.Refused) as exc:          # within 10 minutes
        client_export.check_request(h2["X-Export-Timestamp"], h2["X-Export-Nonce"],
                                    h2["X-Export-Signature"])
    assert exc.value.status == 429


def test_check_request_refusals(enabled, monkeypatch):
    key = enabled
    old = _headers(key, ts=str(int(time.time()) - 3600))
    with pytest.raises(client_export.Refused, match="stale"):
        client_export.check_request(old["X-Export-Timestamp"], old["X-Export-Nonce"],
                                    old["X-Export-Signature"])
    forged = _headers(export_crypto.new_key_file())
    with pytest.raises(client_export.Refused, match="signature"):
        client_export.check_request(forged["X-Export-Timestamp"], forged["X-Export-Nonce"],
                                    forged["X-Export-Signature"])
    with pytest.raises(client_export.Refused, match="malformed"):
        client_export.check_request("abc", "short", "x")
    monkeypatch.setattr(shared, "CLIENT_EXPORT_PUBLIC_KEY", "")
    with pytest.raises(client_export.Refused, match="not set up"):
        client_export.check_request(*_headers(key).values())


# ── Per-client files ─────────────────────────────────────────────────────────

def test_folder_names():
    assert client_export.folder_name({"username": "jdoe", "client_name": "Jane Doe"}) == "Jane Doe (jdoe)"
    assert client_export.folder_name({"username": "x", "client_name": '../a/b:"c"'}) == "a b c (x)"
    assert client_export.folder_name({"username": "../evil", "client_name": ""}) == "evil"


def test_billing_csv_statuses():
    rows = list(csv.reader(io.StringIO(client_export.billing_csv({"billing_log": [
        {"date": "d1", "hours": 1, "note": "a", "internal": "=private"},
        {"date": "d2", "hours": 0.1, "note": "b", "auto": True, "billable": False, "pending_review": True},
        {"date": "d3", "hours": 0.1, "note": "c", "reviewed_at": "x"},
        {"date": "d4", "hours": 0.1, "note": "d", "rejected": True, "billable": False},
    ]}).lstrip("﻿"))))
    assert rows[0][:5] == ["Date", "Hours", "Category", "Note", "Billable"]
    assert rows[0][-1] == "Internal note (not for the client)" and "private" in rows[1][-1]
    assert [r[4:7] for r in rows[1:]] == [["yes", "", "no"], ["no", "pending review", "yes"],
                                          ["yes", "approved", "no"], ["no", "rejected", "no"]]


def test_text_files_tolerate_sparse_records():
    c = {"username": "u"}
    assert "No notes yet." in client_export.notes_md(c)
    assert client_export.messages_txt(c) == "No messages.\n"
    assert "None drafted." in client_export.case_info_txt(c)


# ── The route, end to end ────────────────────────────────────────────────────

def test_route_is_404_when_not_set_up(portal, monkeypatch, key):
    monkeypatch.setattr(shared, "CLIENT_EXPORT_PUBLIC_KEY", "")
    assert portal.post("/export/client-files", headers=_headers(key)).status_code == 404


def test_route_refuses_forged_request(portal, enabled):
    r = portal.post("/export/client-files", headers=_headers(export_crypto.new_key_file()))
    assert r.status_code == 404
    from services import audit
    assert any(e["action"] == "client_export_refused" for e in audit.recent())


def test_route_exports_every_client(portal, enabled):
    key = enabled
    _seed()
    r = portal.post("/export/client-files", headers=_headers(key))
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    raw = r.get_data()
    assert b"draft-bytes" not in raw and b"Jane Doe" not in raw
    z = zipfile.ZipFile(io.BytesIO(_decrypt(raw, key)))
    names = set(z.namelist())
    base = "Jane Doe (jdoe)"
    for f in ("Notes.md", "Time and billing.csv", "Messages.txt", "Case info.txt"):
        assert f"{base}/{f}" in names
    for cat in shared.DOCS_CATEGORIES:
        assert f"{base}/Documents/{cat}/" in names
    assert z.read(f"{base}/Documents/Drafts/DRAFT_Engagement.docx") == b"draft-bytes"
    assert z.read(f"{base}/Documents/Court Orders/order.pdf") == b"%PDF-order"
    notes = z.read(f"{base}/Notes.md").decode()
    assert "First-offense DUI." in notes and "Initial consult" in notes
    info = z.read(f"{base}/Case info.txt").decode()
    assert "24-CR-1" in info and "Arraignment" in info and "DRAFT_Engagement.docx" in info
    assert "When is court?" in z.read(f"{base}/Messages.txt").decode()
    assert any(n.startswith("R oe Test (rroe)/") for n in names)
    assert "2 client(s), 2 document(s)" in z.read("README.txt").decode()
    from services import audit
    assert any(e["action"] == "client_export" for e in audit.recent())
    # A second export straight away is refused.
    assert portal.post("/export/client-files", headers=_headers(key)).status_code == 429


def test_export_does_not_change_records(portal, enabled):
    _seed()
    from conftest import get_record
    before = get_record("jdoe")
    portal.post("/export/client-files", headers=_headers(enabled)).get_data()
    assert get_record("jdoe") == before


# ── Mac side ─────────────────────────────────────────────────────────────────

def test_mac_run_end_to_end(portal, enabled, tmp_path, monkeypatch):
    key = enabled
    _seed()
    key_file = tmp_path / "keydir" / "key.json"
    key_file.parent.mkdir()
    key_file.write_text(__import__("json").dumps(key))
    if os.name != "nt":
        os.chmod(key_file, 0o600)

    class FakeResp:
        def __init__(self, r):
            self.status_code, self.raw = r.status_code, io.BytesIO(r.get_data())

        def raise_for_status(self):
            assert self.status_code == 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    import requests
    monkeypatch.setattr(requests, "post", lambda url, headers, **kw: FakeResp(
        portal.post(url.replace("https://portal.example", ""), headers=headers)))
    dest = tmp_path / "MT Legal Clients"
    (dest / "Old Client (old)").mkdir(parents=True)
    n = mac.run("https://portal.example", dest, key_file)
    assert n >= 10
    assert (dest / "Jane Doe (jdoe)" / "Documents" / "Drafts" / "DRAFT_Engagement.docx").read_bytes() == b"draft-bytes"
    assert not (dest / "Old Client (old)").exists()            # full replace
    assert not dest.with_name(dest.name + ".previous").exists()
    assert not dest.with_name(dest.name + ".incoming").exists()
    if os.name != "nt":
        mode = (dest / "Jane Doe (jdoe)" / "Notes.md").stat().st_mode & 0o777
        assert mode == 0o400


def test_mac_unpack_refuses_unsafe_paths_and_keeps_old_copy(tmp_path):
    dest = tmp_path / "MT Legal Clients"
    (dest / "keep").mkdir(parents=True)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../escape.txt", b"x")
    with pytest.raises(SystemExit):
        mac.unpack(bad, dest)
    assert (dest / "keep").is_dir() and not (tmp_path / "escape.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_mac_refuses_key_readable_by_others(tmp_path, key):
    f = tmp_path / "key.json"
    f.write_text(__import__("json").dumps(key))
    os.chmod(f, 0o644)
    with pytest.raises(SystemExit):
        mac.load_key(f)


def test_mac_init_prints_matching_setting(tmp_path, capsys):
    f = tmp_path / "k" / "key.json"
    setting = mac.init(f)
    assert export_crypto.public_setting(export_crypto.load_key_file(f.read_text())) == setting
    assert mac.init(f) == setting                                # keeps the existing key


def test_billing_csv_keeps_formulas_as_words():
    rows = list(csv.reader(io.StringIO(client_export.billing_csv({"billing_log": [
        {"date": "d1", "hours": 1, "category": "@a", "note": "+1 call", "internal": " =private"}]}))))
    assert [rows[1][i] for i in (2, 3, 7)] == ["'@a", "'+1 call", "'=private"] and rows[1][1] == "1"
