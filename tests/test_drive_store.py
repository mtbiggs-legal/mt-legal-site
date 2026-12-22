"""Google Drive as the master copy of client documents (with a fake Drive)."""

import hashlib
import itertools
import json
import sys
import types

import pytest

import shared
from services import client_files, document_recovery, drive_store, storage

SD = "shared-drive-1"


class _Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeDrive:
    """Enough of Drive v3 for drive_store: files, folders, trash, change feed."""

    def __init__(self):
        self.items = {}
        self.log = []                       # change feed: list of file ids
        self.ids = (f"id{n}" for n in itertools.count(1))
        self.fail_create = False
        self.can_add = True

    def drives(self):
        return types.SimpleNamespace(get=lambda driveId, fields: _Call(
            lambda: {"name": "MT Legal Clients", "capabilities": {"canAddChildren": self.can_add}}))

    # helpers
    def _touch(self, fid):
        self.log.append(fid)

    def _meta(self, fid):
        f = self.items[fid]
        out = {k: f[k] for k in ("id", "name", "mimeType", "parents", "trashed")}
        if "data" in f:
            out["md5Checksum"] = hashlib.md5(f["data"]).hexdigest()
            out["size"] = str(len(f["data"]))
        out["modifiedTime"] = f"t{len(self.log)}"
        return out

    def add(self, name, parent, data=b"", mime="application/pdf"):
        """A file made in Drive (e.g. on the Mac)."""
        fid = next(self.ids)
        self.items[fid] = {"id": fid, "name": name, "mimeType": mime, "parents": [parent],
                           "trashed": False, "data": data}
        self._touch(fid)
        return fid

    def folder_named(self, name):
        return next(f["id"] for f in self.items.values()
                    if f["mimeType"] == drive_store.FOLDER and f["name"] == name)

    def file_named(self, name):
        return next(f for f in self.items.values() if f["name"] == name and not f["trashed"])

    # API surface
    def files(self):
        return self

    def changes(self):
        return _Changes(self)

    def create(self, body, media_body=None, fields=None, **kw):
        def run():
            if self.fail_create:
                raise RuntimeError("google down")
            fid = next(self.ids)
            item = {"id": fid, "name": body["name"], "parents": body.get("parents", []),
                    "mimeType": body.get("mimeType", "application/octet-stream"), "trashed": False}
            if media_body is not None:
                item["data"] = media_body.getbytes(0, media_body.size())
            self.items[fid] = item
            self._touch(fid)
            return self._meta(fid)
        return _Call(run)

    def update(self, fileId, body=None, media_body=None, fields=None, **kw):
        def run():
            item = self.items[fileId]
            if body:
                item.update(body)
            if media_body is not None:
                item["data"] = media_body.getbytes(0, media_body.size())
            self._touch(fileId)
            return self._meta(fileId)
        return _Call(run)

    def get(self, fileId, fields=None, **kw):
        return _Call(lambda: self._meta(fileId))

    def get_media(self, fileId, **kw):
        return _Call(lambda: self.items[fileId]["data"])

    def export(self, fileId, mimeType):
        return _Call(lambda: b"exported:" + self.items[fileId]["name"].encode())


class _Changes:
    def __init__(self, drive):
        self.d = drive

    def getStartPageToken(self, **kw):
        return _Call(lambda: {"startPageToken": str(len(self.d.log))})

    def list(self, pageToken, **kw):
        def run():
            start = int(pageToken)
            fids = self.d.log[start:]
            seen, changes = set(), []
            for fid in reversed(fids):              # latest state per file, like Drive
                if fid in seen:
                    continue
                seen.add(fid)
                changes.append({"fileId": fid, "removed": False, "file": self.d._meta(fid)})
            return {"changes": list(reversed(changes)), "newStartPageToken": str(len(self.d.log))}
        return _Call(run)


class Media:
    """Stand-in for googleapiclient's MediaIoBaseUpload (stubbed in tests)."""
    def __init__(self, data, *a):
        self.data = data

    def size(self):
        return len(self.data)

    def getbytes(self, start, length):
        return self.data[start:start + length]


@pytest.fixture
def drive(patch_dirs, monkeypatch, make_client):
    monkeypatch.setattr(drive_store, "_media", Media)
    monkeypatch.setattr(shared, "DRIVE_STORAGE", True)
    monkeypatch.setattr(shared, "DRIVE_SHARED_DRIVE_ID", SD)
    monkeypatch.setattr(shared, "DRIVE_SERVICE_ACCOUNT_JSON", '{"type": "service_account"}')
    fake = FakeDrive()
    monkeypatch.setattr(drive_store, "_service", lambda: fake)
    make_client("u1", client_name="Jane Smith")
    drive_store.pull(fake)                         # take the change-feed position
    return fake


def _cache(category, name):
    return shared.CLIENT_FILES_DIR / "u1" / "documents" / category / name


def _activity(text):
    return any(text in a.get("description", "") for a in storage.load_client("u1").get("activity_log", []))


def test_portal_documents_go_to_drive_readable(drive):
    client_files.write("u1", "Other", "letter.pdf", b"%PDF hello")
    assert drive_store.queue_length() == 1
    assert drive_store.push(drive) == 1
    f = drive.file_named("letter.pdf")
    assert f["data"] == b"%PDF hello"                             # readable in Drive
    other = drive.items[f["parents"][0]]
    assert other["name"] == "Other"
    assert drive.items[other["parents"][0]]["name"] == "Jane Smith (u1)"
    assert drive.items[other["parents"][0]]["parents"] == [SD]
    assert _cache("Other", "letter.pdf").read_bytes().startswith(client_files.MAGIC)   # cache still encrypted
    assert drive_store.queue_length() == 0


def test_own_uploads_are_not_pulled_back_or_resent(drive):
    client_files.write("u1", "Other", "letter.pdf", b"one")
    drive_store.push(drive)
    before = len(drive.log)
    drive_store.pull(drive)
    client_files.write_path(_cache("Other", "letter.pdf"), b"one")   # same bytes again
    drive_store.push(drive)
    assert len(drive.log) == before                               # nothing re-uploaded
    assert not _activity("added in Google Drive")


def test_files_added_on_the_mac_appear_in_the_portal(drive):
    client_files.write("u1", "Other", "seed.txt", b"x")
    drive_store.push(drive)
    drive.add("police report.pdf", drive.folder_named("Other"), b"%PDF report")
    drive_store.pull(drive)
    path = _cache("Other", "police_report.pdf")
    assert client_files.read_bytes(path) == b"%PDF report"
    assert path.read_bytes().startswith(client_files.MAGIC)
    assert _activity("added in Google Drive")
    assert drive_store.queue_length() == 0                        # not echoed back


def test_category_folder_made_on_the_mac_is_adopted(drive):
    client_files.write("u1", "Other", "seed.txt", b"x")
    drive_store.push(drive)
    client_folder = drive.folder_named("Jane Smith (u1)")
    motions = drive.add("Motions", client_folder, mime=drive_store.FOLDER)
    drive.items[motions].pop("data")
    drive.add("draft motion.pdf", motions, b"%PDF m")
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Motions", "draft_motion.pdf")) == b"%PDF m"


def test_edits_renames_and_trash_in_drive(drive):
    client_files.write("u1", "Other", "notes.txt", b"v1")
    drive_store.push(drive)
    fid = drive.file_named("notes.txt")["id"]
    drive.update(fid, media_body=_media(b"v2")).execute()
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"v2"
    drive.update(fid, body={"name": "notes final.txt"}).execute()
    drive_store.pull(drive)
    assert not _cache("Other", "notes.txt").exists()
    assert client_files.read_bytes(_cache("Other", "notes_final.txt")) == b"v2"
    drive.update(fid, body={"trashed": True}).execute()
    drive_store.pull(drive)
    assert not _cache("Other", "notes_final.txt").exists()
    kept = document_recovery.items("u1")
    assert len(kept) == 1                                          # kept, not destroyed


def test_deleting_in_the_portal_trashes_in_drive(drive):
    client_files.write("u1", "Other", "old.pdf", b"x")
    drive_store.push(drive)
    client_files.delete(_cache("Other", "old.pdf"))
    drive_store.push(drive)
    assert drive.items[next(i for i, f in drive.items.items() if f["name"] == "old.pdf")]["trashed"]


def test_restored_document_goes_back_to_drive(drive):
    client_files.write("u1", "Other", "old.pdf", b"x")
    drive_store.push(drive)
    client_files.delete(_cache("Other", "old.pdf"))
    drive_store.push(drive)
    document_recovery.restore("u1", document_recovery.items("u1")[0]["id"])
    drive_store.push(drive)
    drive_store.pull(drive)
    assert drive.file_named("old.pdf")["data"] == b"x"
    assert client_files.read_bytes(_cache("Other", "old.pdf")) == b"x"


def test_restore_before_the_delete_reaches_drive(drive):
    client_files.write("u1", "Other", "old.pdf", b"x")
    drive_store.push(drive)
    client_files.delete(_cache("Other", "old.pdf"))
    document_recovery.restore("u1", document_recovery.items("u1")[0]["id"])
    drive_store.push(drive)
    drive_store.pull(drive)
    assert len([f for f in drive.items.values() if f["name"] == "old.pdf" and not f["trashed"]]) == 1
    assert _cache("Other", "old.pdf").exists()


def test_same_file_changed_on_both_sides_keeps_both(drive):
    client_files.write("u1", "Other", "brief.docx", b"original")
    drive_store.push(drive)
    fid = drive.file_named("brief.docx")["id"]
    drive.update(fid, media_body=_media(b"mac edit")).execute()     # edited on the Mac
    client_files.write_path(_cache("Other", "brief.docx"), b"portal edit")
    drive_store.push(drive)
    assert drive.items[fid]["data"] == b"mac edit"                  # Mac's version not overwritten
    assert drive.file_named("brief (portal copy).docx")["data"] == b"portal edit"
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "brief.docx")) == b"mac edit"
    assert client_files.read_bytes(_cache("Other", "brief_portal_copy.docx")) == b"portal edit"


def test_google_docs_are_exported_as_word(drive):
    client_files.write("u1", "Other", "seed.txt", b"x")
    drive_store.push(drive)
    drive.add("Timeline", drive.folder_named("Other"), b"", mime="application/vnd.google-apps.document")
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "Timeline.docx")) == b"exported:Timeline"


def test_failed_uploads_stay_queued(drive):
    drive.fail_create = True
    client_files.write("u1", "Other", "a.pdf", b"x")
    assert drive_store.push(drive) == 0 and drive_store.queue_length() == 1
    drive.fail_create = False
    assert drive_store.push(drive) == 1 and drive_store.queue_length() == 0


def test_files_outside_client_folders_are_counted_not_imported(drive):
    drive.add("stray.pdf", SD, b"x")
    drive_store.pull(drive)
    assert drive_store.status()["unknown"] >= 1


def test_off_by_default_nothing_queued(patch_dirs, make_client):
    make_client("u1")
    client_files.write("u1", "Other", "a.pdf", b"x")
    assert not drive_store.enabled() and drive_store.status()["queued"] == 0


def test_routes_need_an_attorney(attorney_session, client_session, drive):
    assert attorney_session.get("/portal/attorney/drive/status").get_json()["enabled"]
    assert client_session.get("/portal/attorney/drive/status").status_code in (302, 401, 403, 404)


def test_migration_dry_run_and_apply(drive, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("drive_migrate", shared.BASE_DIR / "scripts" / "drive_migrate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _cache("Other", "x").parent.mkdir(parents=True, exist_ok=True)
    storage._atomic_write(_cache("Other", "existing.pdf"), client_files.encrypt(b"old file"))
    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "1 document(s)" in out and 'Connected to "MT Legal Clients"' in out and not drive.items
    drive.can_add = False                                    # stops before sending anything
    assert mod.main(["--apply"]) == 1 and drive_store.queue_length() == 0 and not drive.items
    drive.can_add = True
    assert drive_store.queue_length() == 0
    assert mod.main(["--apply"]) == 0
    assert drive.file_named("existing.pdf")["data"] == b"old file"


def test_tokens_keep_their_granted_scopes():
    from services import gcal
    assert gcal.granted_scopes({"scopes": ["a", "b"]}) == ["a", "b"]
    assert gcal.granted_scopes({"scopes": "a b"}) == ["a", "b"]
    assert gcal.granted_scopes({}) == list(shared.CALENDAR_SCOPES)


def _media(data):
    return Media(data)


def test_needs_the_service_account(patch_dirs, monkeypatch):
    monkeypatch.setattr(shared, "DRIVE_STORAGE", True)
    monkeypatch.setattr(shared, "DRIVE_SHARED_DRIVE_ID", SD)
    monkeypatch.setattr(shared, "DRIVE_SERVICE_ACCOUNT_JSON", "")
    assert not drive_store.enabled()                         # never falls back to the attorney's sign-in
    monkeypatch.setattr(shared, "DRIVE_SERVICE_ACCOUNT_JSON", "not json")
    with pytest.raises(drive_store.DriveError):
        drive_store._service()


# ── Keyless sign-in (Render's identity, no downloaded key) ───────────────────

ROBOT = "mt-legal-drive@example.iam.gserviceaccount.com"


@pytest.fixture
def keyless(patch_dirs, monkeypatch, tmp_path):
    """Render's credential file, and a stand-in for Google's library."""
    def config(email=ROBOT, **extra):
        path = tmp_path / "render-google.json"
        path.write_text(json.dumps({"type": "external_account", "service_account_impersonation_url":
            f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{email}:generateAccessToken",
            **extra}), encoding="utf-8")
        monkeypatch.setattr(shared, "GOOGLE_APPLICATION_CREDENTIALS", str(path))
    made = []

    class Credentials:
        @classmethod
        def from_info(cls, info, scopes):
            made.append((info, scopes))
            c = cls()
            c.service_account_email = info["service_account_impersonation_url"].rsplit("/", 1)[1].split(":")[0]
            return c

    monkeypatch.setitem(sys.modules, "google.auth.identity_pool", types.SimpleNamespace(Credentials=Credentials))
    from services import gcal
    monkeypatch.setattr(gcal, "build_service", lambda name, version, creds: creds)
    monkeypatch.setattr(shared, "DRIVE_STORAGE", True)
    monkeypatch.setattr(shared, "DRIVE_SHARED_DRIVE_ID", SD)
    monkeypatch.setattr(shared, "DRIVE_SERVICE_ACCOUNT_JSON", "")
    monkeypatch.setattr(shared, "GCP_WORKLOAD_IDENTITY_PROVIDER", "projects/1/providers/render")
    monkeypatch.setattr(shared, "GCP_SERVICE_ACCOUNT_EMAIL", ROBOT)
    config()
    return types.SimpleNamespace(config=config, made=made)


def test_keyless_signs_in_as_the_service_account(keyless):
    assert drive_store.enabled()
    assert drive_store._service().service_account_email == ROBOT
    assert keyless.made[0][1] == drive_store.SCOPES


@pytest.mark.parametrize("missing", ["GCP_WORKLOAD_IDENTITY_PROVIDER", "GCP_SERVICE_ACCOUNT_EMAIL"])
def test_keyless_needs_both_settings(keyless, monkeypatch, missing):
    monkeypatch.setattr(shared, missing, "")
    assert not drive_store.enabled()


def test_keyless_refuses_another_account(keyless):
    keyless.config(email="someone-else@example.iam.gserviceaccount.com")
    with pytest.raises(drive_store.DriveError, match="GCP_SERVICE_ACCOUNT_EMAIL"):
        drive_store._service()


def test_keyless_without_renders_file_says_so(keyless, monkeypatch, tmp_path):
    for value in ("", str(tmp_path / "gone.json")):
        monkeypatch.setattr(shared, "GOOGLE_APPLICATION_CREDENTIALS", value)
        with pytest.raises(drive_store.DriveError, match="Render"):
            drive_store._service()


def test_keyless_accepts_only_renders_kind_of_file(keyless):
    for extra in ({"type": "authorized_user"}, {"credential_source": {"executable": {"command": "x"}}}):
        keyless.config(**extra)
        with pytest.raises(drive_store.DriveError):
            drive_store._service()
    assert not keyless.made


def test_refused_sign_in_is_explained(drive, monkeypatch):
    class RefreshError(Exception):
        pass

    def refuse():
        raise RefreshError("token details")
    monkeypatch.setattr(drive_store, "_service", refuse)
    drive_store.tick()
    error = drive_store.status()["error"]
    assert "sign-in" in error and "token details" not in error


def test_check_reports_the_drive_and_what_is_wrong(drive, monkeypatch):
    assert drive_store.check(drive) == "MT Legal Clients"
    drive.can_add = False
    with pytest.raises(drive_store.DriveError, match="Content manager"):
        drive_store.check(drive)

    class NotFound(Exception):
        status_code = 404
        resp = types.SimpleNamespace(status=404)

    def missing(**kw):
        raise NotFound()
    monkeypatch.setattr(drive, "drives", lambda: types.SimpleNamespace(get=missing))
    with pytest.raises(drive_store.DriveError, match="member"):
        drive_store.check(drive)


def test_attorney_sign_in_stays_narrow():
    assert "https://www.googleapis.com/auth/drive" not in shared.CALENDAR_SCOPES


def test_clash_is_logged_without_the_file_name(drive, caplog):
    client_files.write("u1", "Other", "secret-matter.docx", b"a")
    drive_store.push(drive)
    fid = drive.file_named("secret-matter.docx")["id"]
    drive.update(fid, media_body=_media(b"mac")).execute()
    client_files.write_path(_cache("Other", "secret-matter.docx"), b"portal")
    drive_store.push(drive)
    assert "secret-matter" not in caplog.text
    assert _activity("portal copy")


# ── Nothing lost when a sync step fails or two edits overlap ─────────────────

def _seed(drive, name="notes.txt", data=b"v1"):
    client_files.write("u1", "Other", name, data)
    drive_store.push(drive)
    drive_store.pull(drive)
    return drive.file_named(name)["id"]


def _break_downloads(monkeypatch, drive, *broken):
    real = drive.get_media

    def get_media(fileId, **kw):
        if fileId in broken:
            def boom():
                raise RuntimeError("google down")
            return _Call(boom)
        return real(fileId, **kw)
    monkeypatch.setattr(drive, "get_media", get_media)
    return lambda: monkeypatch.setattr(drive, "get_media", real)


def test_a_failed_download_is_retried_and_does_not_block_others(drive, monkeypatch):
    fid = _seed(drive)
    drive.update(fid, media_body=_media(b"v2")).execute()
    drive.add("second.txt", drive.folder_named("Other"), b"other file")
    fix = _break_downloads(monkeypatch, drive, fid)
    drive_store.tick()
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"v1"
    assert client_files.read_bytes(_cache("Other", "second.txt")) == b"other file"
    assert drive_store.status()["retrying"] == 1 and "retry" in drive_store.status()["error"]
    fix()
    drive_store.pull(drive)                                   # no new change in Drive
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"v2"
    assert drive_store.status()["retrying"] == 0


def test_a_file_deleted_for_good_leaves_the_retry_list(drive, monkeypatch):
    fid = _seed(drive)
    drive.update(fid, media_body=_media(b"v2")).execute()
    _break_downloads(monkeypatch, drive, fid)
    drive_store.pull(drive)

    class Gone(Exception):
        resp = type("R", (), {"status": 404})()

    def gone():
        raise Gone()
    monkeypatch.setattr(drive, "get", lambda fileId, **kw: _Call(gone))
    drive_store.pull(drive)
    assert drive_store.status()["retrying"] == 0
    assert not _cache("Other", "notes.txt").exists()
    assert len(document_recovery.items("u1")) == 1


def test_oversized_drive_file_is_reported_not_retried(drive, monkeypatch):
    _seed(drive)
    monkeypatch.setattr(drive_store, "MAX_BYTES", 5)
    drive.add("body cam.mp4", drive.folder_named("Other"), b"123456789")
    drive_store.pull(drive)
    assert _activity("too large") and drive_store.status()["retrying"] == 0


def test_missing_portal_copy_never_trashes_the_drive_file(drive):
    fid = _seed(drive)
    client_files.write_path(_cache("Other", "notes.txt"), b"v2")
    _cache("Other", "notes.txt").unlink()                     # lost, not deleted by anyone
    drive_store.push(drive)
    assert not drive.items[fid]["trashed"]
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"v1"     # restored from Drive


def test_portal_delete_keeps_a_newer_drive_edit(drive):
    fid = _seed(drive)
    drive.update(fid, media_body=_media(b"mac edit")).execute()
    client_files.delete(_cache("Other", "notes.txt"))
    drive_store.push(drive)
    assert not drive.items[fid]["trashed"] and _activity("not deleted")
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"mac edit"


def test_google_docs_can_still_be_deleted_from_the_portal(drive, monkeypatch):
    _seed(drive)
    fid = drive.add("Timeline", drive.folder_named("Other"), b"",
                    mime="application/vnd.google-apps.document")
    real = drive._meta

    def meta(i):                                              # Google Docs have no checksum
        out = real(i)
        if out["mimeType"].startswith("application/vnd.google-apps."):
            out.pop("md5Checksum", None)
        return out
    monkeypatch.setattr(drive, "_meta", meta)
    drive_store.pull(drive)
    client_files.delete(_cache("Other", "Timeline.docx"))
    drive_store.push(drive)
    assert drive.items[fid]["trashed"]


def test_portal_edit_during_a_download_is_not_overwritten(drive, monkeypatch):
    fid = _seed(drive)
    drive.update(fid, media_body=_media(b"mac edit")).execute()
    real, fired = drive.get_media, []

    def get_media(fileId, **kw):
        if not fired:
            fired.append(1)
            client_files.write_path(_cache("Other", "notes.txt"), b"portal edit")
        return real(fileId, **kw)
    monkeypatch.setattr(drive, "get_media", get_media)
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"portal edit"
    drive_store.push(drive)
    drive_store.pull(drive)
    assert client_files.read_bytes(_cache("Other", "notes.txt")) == b"mac edit"
    assert client_files.read_bytes(_cache("Other", "notes_portal_copy.txt")) == b"portal edit"


def test_second_save_during_an_upload_is_still_sent(drive, monkeypatch):
    fid = _seed(drive)
    monkeypatch.setattr(drive_store, "_now", lambda: "2026-01-01T00:00:00")   # all in one second
    client_files.write_path(_cache("Other", "notes.txt"), b"v2")
    real, fired = drive.update, []

    def update(fileId, **kw):
        if not fired:
            fired.append(1)
            client_files.write_path(_cache("Other", "notes.txt"), b"v3")
        return real(fileId, **kw)
    monkeypatch.setattr(drive, "update", update)
    drive_store.push(drive)
    assert drive_store.queue_length() == 1
    drive_store.push(drive)
    assert drive.items[fid]["data"] == b"v3"
