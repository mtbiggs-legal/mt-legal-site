"""services/storage.py — encrypted client records, per-client locks, and the
small JSON stores (token usage, page visits).

Client records live in the database (services/db.py, table `clients`), each
encrypted on its own with DATA_ENCRYPTION_KEY. Writes run in a database
transaction, so a read-modify-write can't lose a concurrent change.
_read_record/_write_record remain for the other encrypted files (ledgers).

Configuration (data folders, rates) is read as shared.<NAME> at call time."""

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

import shared

log = logging.getLogger(__name__)


# ── Client file I/O helpers ───────────────────────────────────────────────────

_client_locks: dict = {}
_client_locks_mutex = threading.Lock()


# LOCK-ORDER INVARIANT: never take a billing ledger lock, call any billing.*
# function, or call save_client() while holding a client lock. billing.py may
# take a client lock (via load_client) while holding a ledger lock — never the
# reverse — so the two can't deadlock.
def _get_client_lock(username: str) -> threading.Lock:
    with _client_locks_mutex:
        if username not in _client_locks:
            _client_locks[username] = threading.Lock()
        return _client_locks[username]


def require_outside_dir(path, root) -> None:
    """Exit unless `path` is outside `root` (e.g. a backup must not land in the
    OneDrive-synced project folder)."""
    path = Path(path).resolve()
    root = Path(root).resolve()
    if path == root or root in path.parents:
        raise SystemExit(f"Refusing: {path} is inside the project folder, "
                         "which OneDrive syncs. Choose a folder outside it.")


class RecordDecryptError(Exception):
    """A client record exists but cannot be decrypted with DATA_ENCRYPTION_KEY."""


_fernet_cache = None


def _fernet() -> Fernet:
    """Return the Fernet cipher for client records. Loaded lazily so a missing
    key is reported by check_startup_config(), not as an import traceback."""
    global _fernet_cache
    if _fernet_cache is None:
        key = os.getenv("DATA_ENCRYPTION_KEY", "").strip()
        if not key:
            raise RuntimeError(
                "DATA_ENCRYPTION_KEY is not set. Run: python scripts/generate_data_key.py"
            )
        try:
            _fernet_cache = Fernet(key.encode())
        except ValueError as exc:
            raise RuntimeError(
                "DATA_ENCRYPTION_KEY is malformed — regenerate with "
                "python scripts/generate_data_key.py"
            ) from exc
    return _fernet_cache


def _is_plaintext(raw: bytes) -> bool:
    """True for a legacy plaintext JSON record (tolerating a UTF-8 BOM)."""
    return raw.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{")


def _read_record(path: Path) -> dict:
    """Read a client account file. Plaintext JSON (legacy) and Fernet tokens
    are both accepted so records can be migrated gradually."""
    raw = path.read_bytes()
    if _is_plaintext(raw):
        return json.loads(raw.decode("utf-8-sig"))
    try:
        return json.loads(_fernet().decrypt(raw).decode("utf-8"))
    except InvalidToken as exc:
        raise RecordDecryptError(path.stem) from exc


def _write_record(path: Path, data: dict) -> None:
    """Encrypt and write a client account file atomically."""
    _atomic_write(path, _fernet().encrypt(json.dumps(data, indent=2).encode("utf-8")))


def _atomic_write(path: Path, payload: bytes) -> None:
    """Write `payload` to a temp file, fsync it, then swap it into place.

    On Windows os.replace fails with PermissionError while another handle
    (OneDrive sync, antivirus, a concurrent all_clients() read) has the target
    open, so retry with exponential backoff before giving up."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    delay = 0.05
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.0)


# ── Plain JSON files (leads, history, settings, logs) ─────────────────────────
# Every unencrypted JSON store goes through these two, so reads tolerate a
# missing or damaged file the same way everywhere and writes are always atomic.

def read_json(path: Path, default=None):
    """Return the parsed contents of `path`, or `default` when the file is
    missing or unreadable (an unreadable file is reported on stderr)."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        print(f"[warn] {path.name} unreadable - using defaults", file=sys.stderr)
        return default


def write_json(path: Path, data, indent: int | None = 2, ensure_ascii: bool = True) -> None:
    """Write `data` as JSON to `path` atomically, creating the folder if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(data, indent=indent, ensure_ascii=ensure_ascii).encode("utf-8"))


def write_encrypted_json(path: Path, data) -> None:
    """Encrypt `data` as JSON with DATA_ENCRYPTION_KEY and write it atomically.
    For anything holding client or prospect details (intakes, leads)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, _fernet().encrypt(json.dumps(data, indent=2).encode("utf-8")))


def read_encrypted_json(path: Path, default=None):
    """Read a file written by write_encrypted_json (or a legacy plaintext JSON
    file). Returns `default` when missing or unreadable."""
    if not path.exists():
        return default
    try:
        raw = path.read_bytes()
        if _is_plaintext(raw):
            return json.loads(raw.decode("utf-8-sig"))
        return json.loads(_fernet().decrypt(raw).decode("utf-8"))
    except Exception:
        print(f"[warn] {path.name} unreadable - using defaults", file=sys.stderr)
        return default


def encrypt_bytes(payload: bytes) -> bytes:
    return _fernet().encrypt(payload)


def decrypt_bytes(payload: bytes) -> bytes:
    return _fernet().decrypt(payload)


_CLIENT_LIST_DEFAULTS = ("co_counsel", "access_log", "opposing_parties",
                         "related_parties", "conflict_checks")


def _apply_client_defaults(data: dict) -> dict:
    """Fill in fields older records predate. Shared by load_client and
    update_client_atomic so both return the same shape."""
    data.setdefault("hours_paid", 0)
    data.setdefault("payments", [])
    data.setdefault("legal_issue_summary", "")
    data.setdefault("activity_log", [])
    data.setdefault("billing_log", [])
    data.setdefault("esignature", None)
    for field in _CLIENT_LIST_DEFAULTS:
        data.setdefault(field, [])
    data.setdefault("billing_seen_at", "")
    data.setdefault("case_dates", {})
    data.setdefault("case_dates_history", [])
    return data


def _encrypt_record(data: dict) -> bytes:
    return _fernet().encrypt(json.dumps(data).encode("utf-8"))


def _decrypt_record(blob: bytes, username: str) -> dict:
    try:
        return json.loads(_fernet().decrypt(bytes(blob)).decode("utf-8"))
    except InvalidToken as exc:
        raise RecordDecryptError(username) from exc


def _db_get(c, username: str):
    row = c.execute("SELECT data FROM clients WHERE username = ?", (username,)).fetchone()
    return _decrypt_record(row["data"], username) if row else None


def _db_put(c, data: dict) -> None:
    """Insert or replace a record inside the caller's transaction; bumps its rev."""
    c.execute(
        "INSERT INTO clients(username, data, assigned_attorney, archived) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(username) DO UPDATE SET data = excluded.data, "
        "assigned_attorney = excluded.assigned_attorney, archived = excluded.archived, "
        "rev = clients.rev + 1, updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')",
        (data["username"], _encrypt_record(data), data.get("assigned_attorney") or "",
         1 if data.get("archived") else 0))


def _valid_username(username) -> bool:
    return bool(username) and safe_username(username) == username


def client_exists(username: str) -> bool:
    from services import db
    if not _valid_username(username):
        return False
    return db.conn().execute("SELECT 1 FROM clients WHERE username = ?",
                             (username,)).fetchone() is not None


def all_usernames() -> list:
    from services import db
    return [r["username"] for r in db.conn().execute("SELECT username FROM clients ORDER BY username")]


def client_revs() -> dict:
    """username -> revision; changes on every write (live updates use it)."""
    from services import db
    return {r["username"]: r["rev"] for r in db.conn().execute("SELECT username, rev FROM clients")}


def load_client(username: str):
    # Reject anything that isn't a plain account name.
    from services import db
    if not _valid_username(username):
        return None
    data = _db_get(db.conn(), username)
    return _apply_client_defaults(data) if data is not None else None


def _mark_flat_fee_time(client: dict) -> None:
    """Under a flat fee, stamp newly logged time as private (not billable) so
    it is tracked for the attorney but never billed. Runs on every save, so
    every code path that appends to billing_log is covered."""
    fee = client.get("flat_fee")
    if not isinstance(fee, dict) or not fee.get("amount"):
        return
    try:
        start = max(0, int(fee.get("from_entry") or 0))
    except (TypeError, ValueError):
        start = 0
    for entry in (client.get("billing_log") or [])[start:]:
        if isinstance(entry, dict) and "billable" not in entry:
            entry["billable"] = False


def save_client(data: dict):
    from services import db
    username = data["username"]
    if not _valid_username(username):
        raise ValueError(f"Refusing to save client with unsafe username: {username!r}")
    _mark_flat_fee_time(data)
    with _get_client_lock(username), db.transaction() as c:
        _db_put(c, data)
    # Outside the client lock — see the LOCK-ORDER INVARIANT above _get_client_lock.
    _after_save(username)


def _after_save(username: str) -> None:
    from services import billing, felony
    billing.after_client_save(username)
    felony.after_client_save(username)


def all_clients(skipped: list | None = None):
    from services import db
    clients = []
    for row in db.conn().execute("SELECT username, data FROM clients ORDER BY username"):
        try:
            clients.append(_decrypt_record(row["data"], row["username"]))
        except RecordDecryptError:
            print(f"[warn] could not decrypt client record: {row['username']}", file=sys.stderr)
            if skipped is not None:
                skipped.append(row["username"])
    return clients


def safe_username(username: str) -> str:
    """Strip a username down to characters that cannot escape a directory.

    Every path built from a request-supplied username must go through this —
    otherwise a value like '..\\..\\etc' walks out of CLIENT_FILES_DIR.
    Returns "" when nothing usable remains, which callers must treat as invalid.
    """
    return "".join(c for c in (username or "").strip() if c.isalnum() or c in "_-")


def _client_docs_dir(username, category=None):
    base = shared.CLIENT_FILES_DIR / safe_username(username) / "documents"
    if category:
        d = base / category
        d.mkdir(parents=True, exist_ok=True)
        return d
    base.mkdir(parents=True, exist_ok=True)
    return base


def recalc_hours(client: dict) -> float:
    """Recompute hours_billed from the billing log — the single source of truth.

    Every code path that appends to billing_log must call this instead of
    incrementing hours_billed in place, or the two drift apart.
    """
    total = round(sum(float(e.get("hours", 0) or 0) for e in client.get("billing_log", [])), 2)
    client["hours_billed"] = total
    return total


# ── Activity log ──────────────────────────────────────────────────────────────

def _log_activity(username: str, action_type: str, description: str):
    """Append a timestamped activity entry to the client's activity_log. Silent on error."""
    entry = {
        "timestamp":   datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "action_type": action_type,
        "description": description,
    }
    try:
        update_client_atomic(username, lambda c: c.setdefault("activity_log", []).append(entry))
    except Exception:
        log.warning("Could not log activity for %s", username, exc_info=True)


# ── Atomic record updates ─────────────────────────────────────────────────────

def update_client_field_atomic(username: str, field: str, value) -> None:
    """Set one top-level field without clobbering concurrent writes."""
    from services import db
    if not _valid_username(username):
        return
    with _get_client_lock(username), db.transaction() as c:
        record = _db_get(c, username)
        if record is None:
            return
        record[field] = value
        _db_put(c, record)


def update_client_atomic(username: str, mutate, run_hooks: bool = True):
    """Re-read the client record inside a transaction, apply `mutate(client)`
    in place, and write it back — then run the save hooks outside it, exactly
    like save_client().

    Use this instead of load_client() ... save_client() whenever the gap
    between the two would be long enough for something else to write the
    same record in between (an AI call, a second request).

    `mutate` receives the freshly-read, defaulted client dict and changes it
    in place; its return value is ignored. Returns the saved client, or None
    if the record does not exist.

    `run_hooks=False` is for a caller holding the billing ledger lock, which
    the hooks take themselves; it must call _after_save() once it lets go.
    """
    from services import db
    if not _valid_username(username):
        return None
    with _get_client_lock(username), db.transaction() as c:
        client = _db_get(c, username)
        if client is None:
            return None
        client = _apply_client_defaults(client)
        mutate(client)
        _mark_flat_fee_time(client)
        _db_put(c, client)
    # Outside the client lock — see the LOCK-ORDER INVARIANT above _get_client_lock.
    if run_hooks:
        _after_save(username)
    return client


# ── Token usage logger ────────────────────────────────────────────────────────

_token_usage_mutex = threading.Lock()


# Keep the per-user log bounded so the file stays small and fast to read.
_TOKEN_LOG_MAX_ENTRIES = 2000


def _log_token_usage(username: str, label: str, usage):
    """Append one AI call to the user's aggregate token-usage file.

    Writes TOKEN_USAGE_DIR/<username>.json in the shape the attorney portal's
    token-usage view reads: running totals plus a timestamped log.
    """
    uname = safe_username(username) or "unknown"
    try:
        entry = {
            "timestamp":     datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "label":         label,
            "input_tokens":  getattr(usage, "input_tokens",  0) or 0,
            "output_tokens": getattr(usage, "output_tokens", 0) or 0,
        }
        path = shared.TOKEN_USAGE_DIR / f"{uname}.json"
        with _token_usage_mutex:
            data = read_json(path) or {"total_input_tokens": 0, "total_output_tokens": 0, "log": []}
            data.setdefault("log", []).append(entry)
            data["log"] = data["log"][-_TOKEN_LOG_MAX_ENTRIES:]
            data["total_input_tokens"]  = data.get("total_input_tokens",  0) + entry["input_tokens"]
            data["total_output_tokens"] = data.get("total_output_tokens", 0) + entry["output_tokens"]
            write_json(path, data)
    except Exception:
        log.warning("Ignored error in storage", exc_info=True)


# ── Payment helper ────────────────────────────────────────────────────────────

def _apply_payment(username, amount_paid, method, reference):
    """Credit a payment to a client. Idempotent on `reference`.

    Both the provider webhook and the browser redirect can report the same
    payment, so a reference that is already recorded is silently ignored.
    Amounts are kept in whole cents (amount_cents); `amount` stays for older
    readers.
    """
    from services import db
    if not _valid_username(username):
        return False
    cents = to_cents(amount_paid)
    # Load, duplicate check, credit and save are one transaction, so the
    # webhook and the browser redirect can't both credit the same reference.
    with _get_client_lock(username), db.transaction() as c:
        client = _db_get(c, username)
        if client is None:
            return False
        payments = client.setdefault("payments", [])
        if reference and any(p.get("reference") == reference for p in payments):
            return False
        payments.append({
            "date":         datetime.now().strftime("%Y-%m-%d"),
            "amount":       cents / 100,
            "amount_cents": cents,
            "method":       method,
            "reference":    reference,
        })
        # Keep the payment ledger and the attorney's client notes in sync.
        # This shares the payment transaction and duplicate check above, so a
        # webhook plus browser confirmation creates only one payment note.
        client.setdefault("billing_log", []).append({
            "date":     datetime.now().strftime("%Y-%m-%d"),
            "hours":    0,
            "note":     f"Payment processed: ${cents / 100:.2f} via {method.title()}.",
            "type":     "payment",
            "category": "Payment",
        })
        rate_cents = to_cents(shared.HOURLY_RATE)
        client["hours_paid"] = round(sum(payment_cents(p) for p in payments) / rate_cents, 2) \
            if rate_cents else 0
        _db_put(c, client)
    _log_activity(username, "payment_received",
                  f"Payment received: ${cents / 100:.2f} via {method} (ref: {reference})")
    return True


# ── Money ─────────────────────────────────────────────────────────────────────
# Sums of money are done in whole cents; floats only for display.

def to_cents(amount) -> int:
    from decimal import Decimal, ROUND_HALF_UP
    return int((Decimal(str(amount or 0)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def payment_cents(p: dict) -> int:
    if isinstance(p.get("amount_cents"), int):
        return p["amount_cents"]
    return to_cents(p.get("amount", 0))


# ── Page-visit tracker ────────────────────────────────────────────────────────

def _page_visits_path() -> Path:
    return shared.DATA_ROOT / "page-visits.json"


def _load_page_visits():
    return read_json(_page_visits_path(), {})


def _save_page_visits(data: dict):
    try:
        write_json(_page_visits_path(), data, indent=None)
    except Exception:
        log.warning("Ignored error in storage", exc_info=True)
