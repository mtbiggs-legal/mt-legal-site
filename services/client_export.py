"""services/client_export.py — the nightly export of every client's file to the
firm's Mac (docs/CLIENT_EXPORT_MAC.md).

The Mac signs a request with its own key; the server checks it against
CLIENT_EXPORT_PUBLIC_KEY, builds one zip with a folder per client and streams
it encrypted to the Mac's key (services/export_crypto.py). Nothing readable is
kept on the server: the zip is a temporary file deleted when the response ends.

Per client, `<Client name> (<username>)/`:
    Documents/<category>/...   decrypted copies of every stored document
    Notes.md                   summary, notes, and every time-entry note
    Time and billing.csv       the billing log
    Messages.txt               the portal message thread
    Case info.txt              case details, court settings, engagement letter

Read-only: it never changes a record, a matter or a document.
"""

import csv
import io
import re
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import shared
from services import client_files, court_settings, db, export_crypto, storage

MAX_SKEW = 300             # seconds a request's timestamp may differ from ours
NONCE_TTL = 600            # seconds a nonce is remembered (covers the skew both ways)
MIN_INTERVAL = 600         # seconds between exports

_lock = threading.Lock()
_seen_nonces: dict = {}    # nonce -> time seen
_last_export = [0.0]


class Refused(Exception):
    """A request that doesn't get an export. `status` is the HTTP status."""

    def __init__(self, reason: str, status: int = 404):
        super().__init__(reason)
        self.reason, self.status = reason, status


def enabled() -> bool:
    return bool((shared.CLIENT_EXPORT_PUBLIC_KEY or "").strip())


def check_request(timestamp: str, nonce: str, signature: str, now: float = None):
    """Return the Mac's agreement public key if the request is genuine, fresh
    and allowed now; raise Refused otherwise. Records the nonce and the export
    time only for a request that passes."""
    if not enabled():
        raise Refused("export not set up")
    sign_key, box_key = export_crypto.parse_public_setting(shared.CLIENT_EXPORT_PUBLIC_KEY)
    now = time.time() if now is None else now
    if not (timestamp or "").isdigit() or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", nonce or ""):
        raise Refused("malformed request")
    if not export_crypto.verify_request(sign_key, timestamp, nonce, signature):
        raise Refused("bad signature")
    if abs(now - int(timestamp)) > MAX_SKEW:
        raise Refused("stale timestamp")
    with _lock:
        for n, seen in list(_seen_nonces.items()):
            if now - seen > NONCE_TTL:
                del _seen_nonces[n]
        if nonce in _seen_nonces:
            raise Refused("replayed request")
        _seen_nonces[nonce] = now
        if now - _last_export[0] < MIN_INTERVAL:
            raise Refused("too soon after the last export", 429)
        _last_export[0] = now
    return box_key


def reset_state() -> None:
    """Forget nonces and the last export time (tests)."""
    with _lock:
        _seen_nonces.clear()
        _last_export[0] = 0.0


# ── What goes in each client's folder ────────────────────────────────────────

_UNSAFE = re.compile(r'[\x00-\x1f/\\:*?"<>|]+')


def folder_name(client: dict) -> str:
    username = storage.safe_username(client.get("username", "")) or "unknown"
    name = _UNSAFE.sub(" ", str(client.get("client_name") or "")).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return f"{name} ({username})" if name else username


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(_text(v) for v in value if _text(v))
    if isinstance(value, dict):
        return "; ".join(f"{k}: {_text(v)}" for k, v in value.items() if _text(v))
    return str(value).strip()


def _entries(client: dict, field: str) -> list:
    return [e for e in (client.get(field) or []) if e]


def notes_md(client: dict) -> str:
    out = [f"# Notes: {client.get('client_name') or client.get('username', '')}", ""]
    if client.get("legal_issue_summary"):
        out += ["## Summary", "", _text(client["legal_issue_summary"]), ""]
    if client.get("legal_issue"):
        out += ["## Legal issue (as first described)", "", _text(client["legal_issue"]), ""]
    for field, title in (("notes", "Notes"), ("time_logs", "Time-log notes")):
        items = _entries(client, field)
        if items:
            out += [f"## {title}", ""]
            for e in items:
                if isinstance(e, dict):
                    when = e.get("date") or e.get("timestamp") or e.get("at") or ""
                    body = e.get("text") or e.get("note") or e.get("description") or _text(e)
                    out.append(f"- **{_text(when)}** {_text(body)}" if when else f"- {_text(body)}")
                else:
                    out.append(f"- {_text(e)}")
            out.append("")
    log = [e for e in _entries(client, "billing_log") if isinstance(e, dict) and e.get("note")]
    if log:
        out += ["## Time entries", ""]
        for e in sorted(log, key=lambda e: str(e.get("date") or "")):
            hours = e.get("hours")
            out.append(f"- **{_text(e.get('date'))}** ({_text(hours)} h, "
                       f"{_text(e.get('category')) or 'Other'}) {_text(e.get('note'))}")
        out.append("")
    if len(out) == 2:
        out.append("No notes yet.")
    return "\n".join(out).rstrip() + "\n"


def _status(e: dict) -> str:
    if e.get("pending_review"):
        return "pending review"
    if e.get("rejected"):
        return "rejected"
    if e.get("reviewed_at"):
        return "approved"
    return ""


def _cell(value) -> str:
    """Text for a spreadsheet cell: words that start like a formula stay words."""
    s = _text(value)
    return "'" + s if s.lstrip(" ")[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") else s


def billing_csv(client: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Hours", "Category", "Note", "Billable", "Review status", "Logged automatically",
                "Internal note (not for the client)"])
    for e in _entries(client, "billing_log"):
        if not isinstance(e, dict):
            continue
        w.writerow([_text(e.get("date")), _text(e.get("hours")), _cell(e.get("category")),
                    _cell(e.get("note") or e.get("description")),
                    "no" if e.get("billable") is False else "yes", _status(e),
                    "yes" if e.get("auto") else "no", _cell(e.get("internal"))])
    return "﻿" + buf.getvalue()          # BOM so Numbers/Excel read UTF-8


def messages_txt(client: dict) -> str:
    msgs = [m for m in _entries(client, "messages") if isinstance(m, dict)]
    if not msgs:
        return "No messages.\n"
    out = []
    for m in msgs:
        out += [f"[{_text(m.get('date'))}] {_text(m.get('from')) or 'unknown'}:",
                _text(m.get("text")), ""]
    return "\n".join(out)


def _matters(username: str) -> list:
    """The client's matters, read without the syncing matters.list_for does."""
    from services import matters
    try:
        rows = db.conn().execute("SELECT * FROM matters WHERE client = ? ORDER BY opened_at, rowid",
                                 (username,)).fetchall()
        return [matters._row(r) for r in rows]
    except Exception:
        return []


def case_info_txt(client: dict) -> str:
    def line(label, value):
        v = _text(value)
        return [f"{label}: {v}"] if v else []

    out = [f"Client: {_text(client.get('client_name'))} ({_text(client.get('username'))})", ""]
    for label, key in (("Case type", "case_type"), ("Charges / claims", "charges"),
                       ("Charge level", "charge_level"), ("County", "county"), ("Court", "court"),
                       ("Courtroom", "courtroom"), ("Case no.", "case_no"),
                       ("Assigned attorney", "assigned_attorney"),
                       ("Opposing parties", "opposing_parties"), ("Phone", "phone"),
                       ("Email", "email"), ("Next meeting", "next_meeting"),
                       ("Status", "status"), ("Archived", "archived")):
        out += line(label, client.get(key))
    out += ["", "Court settings", "--------------"]
    setting = client.get("next_court_setting") or {}
    out += line("Next court date", client.get("next_court_date"))
    if isinstance(setting, dict) and setting:
        out += line("  Time", court_settings.time_label(setting.get("time")))
        out += line("  Setting", setting.get("setting_type"))
        out += line("  Courtroom", setting.get("courtroom"))
        out += line("  Confirmed", " ".join(filter(None, [_text(setting.get("confirmed_at")),
                                                          _text(setting.get("confirmed_by"))])))
    for h in _entries(client, "court_settings_history"):
        if isinstance(h, dict):
            prev = h.get("previous") or {}
            out.append(f"  Earlier: {_text(prev.get('date'))} {_text(prev.get('setting_type'))} "
                       f"(replaced {_text(h.get('replaced_at'))})".rstrip())
    dates = client.get("case_dates") or {}
    if isinstance(dates, dict) and dates:
        out += ["", "Case dates", "----------"]
        for k, v in dates.items():
            out.append(f"{k}: {_text(v)}")
    out += ["", "Engagement letter", "-----------------"]
    letter = client.get("engagement_letter")
    if isinstance(letter, dict) and letter:
        out += line("Letter", letter.get("title") or letter.get("kind"))
        out += line("Drafted", " ".join(filter(None, [_text(letter.get("at")), _text(letter.get("by"))])))
        out += line("File", "/".join(filter(None, [_text(letter.get("category")),
                                                   _text(letter.get("filename"))])))
    else:
        out.append("None drafted.")
    esign = client.get("esignature")
    if isinstance(esign, dict) and esign:
        out += line("E-signature", esign.get("status"))
    matters = _matters(client.get("username", ""))
    if matters:
        out += ["", "Matters", "-------"]
        for m in matters:
            closed = f", closed {m['closed_at']}" if m.get("closed_at") else ""
            out.append(f"- {_text(m.get('title'))} [{m.get('status')}] opened "
                       f"{_text(m.get('opened_at'))}{closed}"
                       + (f", case no. {_text(m.get('case_no'))}" if m.get("case_no") else ""))
    return "\n".join(out).rstrip() + "\n"


# ── The zip ──────────────────────────────────────────────────────────────────

def _add_documents(z: zipfile.ZipFile, base: str, username: str, problems: list) -> int:
    docs = shared.CLIENT_FILES_DIR / storage.safe_username(username) / "documents"
    for cat in shared.DOCS_CATEGORIES:                     # every category, even empty
        z.writestr(zipfile.ZipInfo(f"{base}/Documents/{cat}/"), b"")
    if not docs.is_dir():
        return 0
    n = 0
    for path in sorted(docs.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp") or path.name.startswith("."):
            continue
        rel = path.relative_to(docs).as_posix()
        try:
            z.writestr(f"{base}/Documents/{rel}", client_files.read_bytes(path))
            n += 1
        except Exception:
            problems.append(f"{username}: could not read Documents/{rel}")
    return n


def build_zip(dest) -> dict:
    """Write the export zip to `dest` (a path or a writable file object).
    Returns counts and any problems."""
    skipped, problems = [], []
    clients = storage.all_clients(skipped)
    problems += [f"{u}: client record could not be decrypted" for u in skipped]
    used, n_docs = set(), 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for client in clients:
            username = storage.safe_username(client.get("username", ""))
            if not username:
                continue
            base = folder_name(client)
            if base.lower() in used:                       # two clients with one name
                base = username
            used.add(base.lower())
            try:
                z.writestr(f"{base}/Notes.md", notes_md(client))
                z.writestr(f"{base}/Time and billing.csv", billing_csv(client))
                z.writestr(f"{base}/Messages.txt", messages_txt(client))
                z.writestr(f"{base}/Case info.txt", case_info_txt(client))
            except Exception:
                problems.append(f"{username}: could not write the summary files")
            n_docs += _add_documents(z, base, username, problems)
        summary = {"clients": len(clients), "documents": n_docs, "problems": problems,
                   "made_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        readme = [f"MT Legal client files, exported {summary['made_at']} (server time).",
                  f"{len(clients)} client(s), {n_docs} document(s).", "",
                  "This is a read-only copy. The portal is the original: make changes there;",
                  "this folder is replaced at the next export.", ""]
        if problems:
            readme += ["Not included:"] + [f"- {p}" for p in problems]
        z.writestr("README.txt", "\n".join(readme) + "\n")
    return summary


def export_stream(box_key, on_done=None):
    """Yield the export encrypted to `box_key`. The zip is encrypted as it is
    written, so the temporary file only ever holds ciphertext; it is removed
    when the generator finishes or is closed."""
    tmp = tempfile.NamedTemporaryFile(prefix="mtl-export-", suffix=".enc", delete=False)
    path = Path(tmp.name)
    try:
        with tmp:
            with export_crypto.EncryptingWriter(tmp, box_key) as enc:
                summary = build_zip(enc)
        if on_done:
            on_done(summary)
        with open(path, "rb") as fh:
            while True:
                block = fh.read(1 << 16)
                if not block:
                    return
                yield block
    finally:
        try:
            path.unlink()
        except OSError:
            pass
