"""billing.py — client billing statements, per-attorney thresholds, notices.

Statement state lives in a per-client encrypted ledger
(client-billing/<username>.json) that only this module writes, using locked
read-modify-write. Client-record saves never touch it, so a stale save can't
undo a statement or a sent notice. billing_log is append-only; the ledger
records how many leading entries are covered ("covered_through").

Flat fees: a client can be billed a flat fee instead of hourly
(client["flat_fee"]). The fee is earned on receipt and is added to the amount
due. Time logged while a flat fee is in place is stamped "billable": False by
storage on save: it is tracked for the attorney (to measure the fee against
the time spent) but is never billed or shown to the client.

LOCK-ORDER INVARIANT: a ledger lock may be held while briefly taking a client
lock (storage.load_client). Never take a ledger lock, call any billing function,
or call storage.save_client while holding a client lock.
"""

import json
import math
import sys
import threading
from datetime import datetime

import shared
from services import storage

DEFAULT_STATEMENT_THRESHOLD = 2000.0
MIN_THRESHOLD = 100.0
MAX_THRESHOLD = 100_000.0
MAX_FLAT_FEE = 100_000.0
FLAT_FEE_PLANS = {"full": "Paid in full up front", "half": "Half up front, half later"}
NOTICE_ASYNC = True
NOTICE_STALE_SECONDS = 900
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S"

_ledger_locks: dict = {}
_ledger_locks_mutex = threading.Lock()
_settings_lock = threading.Lock()


def _now() -> str:
    return datetime.now().strftime(_TS_FORMAT)


# ── Small JSON files (settings, migration flag) ──────────────────────────────

def _read_json(path) -> dict:
    data = storage.read_json(path, {})
    return data if isinstance(data, dict) else {}


_write_json = storage.write_json


# ── Thresholds ───────────────────────────────────────────────────────────────

def _settings_path():
    return shared.FIRM_SETTINGS_DIR / "attorney-settings.json"


def get_threshold(attorney) -> float:
    entry = _read_json(_settings_path()).get(attorney or "", {})
    try:
        value = float(entry.get("statement_threshold", DEFAULT_STATEMENT_THRESHOLD))
    except (TypeError, ValueError, AttributeError):
        return DEFAULT_STATEMENT_THRESHOLD
    if math.isfinite(value) and MIN_THRESHOLD <= value <= MAX_THRESHOLD:
        return value
    return DEFAULT_STATEMENT_THRESHOLD


def set_threshold(attorney: str, amount) -> float:
    try:
        value = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("Threshold must be between $100 and $100,000.")
    if not math.isfinite(value) or not (MIN_THRESHOLD <= value <= MAX_THRESHOLD):
        raise ValueError("Threshold must be between $100 and $100,000.")
    with _settings_lock:
        data = _read_json(_settings_path())
        data.setdefault(attorney, {})["statement_threshold"] = value
        _write_json(_settings_path(), data)
    return value


# ── Migration flag ───────────────────────────────────────────────────────────

def _migrations_path():
    return shared.FIRM_SETTINGS_DIR / "migrations.json"


def is_migrated() -> bool:
    return bool(_read_json(_migrations_path()).get("opening_statements"))


def mark_migrated() -> None:
    data = _read_json(_migrations_path())
    data["opening_statements"] = _now()
    _write_json(_migrations_path(), data)


# ── Ledger I/O ───────────────────────────────────────────────────────────────

def _ledger_lock(username: str) -> threading.Lock:
    with _ledger_locks_mutex:
        return _ledger_locks.setdefault(username, threading.Lock())


def _ledger_path(username: str):
    if not username or storage.safe_username(username) != username:
        raise ValueError("unsafe username")
    return shared.CLIENT_BILLING_DIR / f"{username}.json"


def _empty_ledger() -> dict:
    return {"covered_through": 0, "covered_fingerprint": None, "statements": []}


def _read_ledger(username: str) -> dict:
    path = _ledger_path(username)
    if not path.exists():
        return _empty_ledger()
    ledger = storage._read_record(path)
    for key, value in _empty_ledger().items():
        ledger.setdefault(key, value)
    return ledger


def _write_ledger(username: str, ledger: dict) -> None:
    shared.CLIENT_BILLING_DIR.mkdir(parents=True, exist_ok=True)
    storage._write_record(_ledger_path(username), ledger)


def load_ledger(username: str) -> dict:
    """Read-only snapshot of a client's ledger (empty if none)."""
    if not username or storage.safe_username(username) != username:
        return _empty_ledger()
    return _read_ledger(username)


# ── Money ────────────────────────────────────────────────────────────────────

def _hours(entries) -> float:
    return round(sum(float(e.get("hours", 0) or 0) for e in entries), 2)


def is_private(entry) -> bool:
    """Time logged under a flat fee: the attorney's own record, never billed."""
    return isinstance(entry, dict) and entry.get("billable") is False


def _billable(entries) -> list:
    return [e for e in entries if not is_private(e)]


def _fingerprint(entry: dict) -> list:
    return [entry.get("date", ""), float(entry.get("hours", 0) or 0),
            (entry.get("note") or "")[:40]]


def unbilled_entries(client: dict, ledger: dict) -> list:
    log = client.get("billing_log") or []
    return _billable(log[min(ledger["covered_through"], len(log)):])


def unbilled_amount(client: dict, ledger: dict) -> float:
    return round(_hours(unbilled_entries(client, ledger)) * shared.HOURLY_RATE, 2)


# Money: every sum below is done in whole cents (storage.to_cents) and only
# turned back into dollars at the end, so totals never drift by fractions of
# a cent. Statements and payments also store their amount in cents.

def _cents_of(obj: dict) -> int:
    return obj["amount_cents"] if isinstance(obj.get("amount_cents"), int)         else storage.to_cents(obj.get("amount", 0) or 0)


def statement_total(ledger: dict) -> float:
    return sum(_cents_of(s) for s in ledger["statements"]) / 100


# ── Automatic time entries ────────────────────────────────────────────────────
# Time the portal logs by itself (an AI reply to a client, a saved research
# memo, an upload, a scheduling-order review, opening a file) starts out
# unbilled and marked for review. Nothing reaches a statement until the
# attorney approves it in the Time tab. Approve before issuing a statement:
# a statement covers the log up to that point, so an entry approved after
# the statement that spans it stays unbilled.

def auto_entry(**fields) -> dict:
    import secrets
    return {**fields, "id": secrets.token_hex(5), "auto": True,
            "billable": False, "pending_review": True}


def review_auto_entry(username: str, entry_id: str, approve: bool, reviewer: str):
    """Approve (bill normally) or reject (keep unbilled) a pending automatic
    entry. Returns the updated entry, or None if there is no such pending entry."""
    done = {}

    def _apply(c):
        for e in c.get("billing_log") or []:
            if isinstance(e, dict) and e.get("id") == entry_id and e.get("pending_review"):
                e["pending_review"] = False
                e["reviewed_by"] = reviewer
                e["reviewed_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                if approve:
                    # Back to the default, so a flat fee still applies to it.
                    e.pop("billable", None)
                    fee = c.get("flat_fee")
                    if isinstance(fee, dict) and fee.get("amount"):
                        e["billable"] = False
                else:
                    e["rejected"] = True
                done["entry"] = dict(e)
                return
    storage.update_client_atomic(username, _apply)
    return done.get("entry")


# ── Editing entries ───────────────────────────────────────────────────────────

MAX_CATEGORY = 40
MAX_NOTE = 5000
MAX_ENTRY_HOURS = 1000.0


ON_STATEMENT = ("This time is already on a statement, so its date and hours can't change. "
                "You can still correct the category and description.")


class EntryChanged(Exception):
    """The entry isn't what the attorney was looking at any more."""


def _entry_fields(entry: dict) -> dict:
    return {"date": entry.get("date") or "", "hours": float(entry.get("hours", 0) or 0),
            "category": entry.get("category") or "", "note": entry.get("note") or "",
            # The attorney's own note under the entry: never on a statement or in the client portal.
            "internal": entry.get("internal") or ""}


def _clean_edit(changes: dict, old: dict) -> dict:
    """The new values, checked. A value that isn't changing is left alone."""
    new = dict(old)
    if "category" in changes:
        category = " ".join(str(changes["category"] or "").split())
        if category != old["category"]:
            if not category:
                raise ValueError("Choose or type a category.")
            if len(category) > MAX_CATEGORY:
                raise ValueError(f"Keep the category under {MAX_CATEGORY} characters.")
            new["category"] = category
    if "note" in changes:
        note = str(changes["note"] or "").strip()
        if note != old["note"].strip():
            if not note:
                raise ValueError("The description can't be empty.")
            if len(note) > MAX_NOTE:
                raise ValueError(f"Keep the description under {MAX_NOTE:,} characters.")
            new["note"] = note
    if "internal" in changes:
        internal = str(changes["internal"] or "").strip()
        if len(internal) > MAX_NOTE:
            raise ValueError(f"Keep the internal note under {MAX_NOTE:,} characters.")
        new["internal"] = internal
    if "date" in changes and str(changes["date"] or "") != old["date"]:
        try:
            new["date"] = datetime.strptime(str(changes["date"] or ""), "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            raise ValueError("Enter a valid date.")
    if "hours" in changes:
        try:
            hours = round(float(changes["hours"]), 2)
        except (TypeError, ValueError):
            raise ValueError("Hours must be a number.")
        if hours != old["hours"]:
            if not 0 <= hours <= MAX_ENTRY_HOURS:  # also refuses NaN
                raise ValueError("Hours must be zero or more.")
            new["hours"] = hours
    return new


def describe_edit(old: dict, new: dict) -> str:
    """What changed, for the access log."""
    return "; ".join("internal note changed" if k == "internal" else f"{k}: {str(old[k])[:80]} → {str(new[k])[:80]}"
                     for k in old if old[k] != new[k])


def edit_entry(username: str, index: int, was: dict, changes: dict, editor: str):
    """Correct one billing entry. `was` is the entry as the attorney saw it.

    Time already on a statement keeps its date and hours, so an issued total
    always matches its entries; its category and description can be corrected.
    The old values are kept on the entry ("edits"), never shown to the client.
    Returns (old, new) values, or None if there is no such client. Raises
    ValueError for a bad value and EntryChanged if the entry has moved on.
    """
    if not username or storage.safe_username(username) != username:
        return None
    done = {}
    with _ledger_lock(username):
        ledger = _read_ledger(username)
        covered = ledger["covered_through"]

        def _apply(c):
            log = c.get("billing_log") or []
            if not 0 <= index < len(log) or not isinstance(log[index], dict):
                raise EntryChanged()
            entry = log[index]
            old = _entry_fields(entry)
            try:
                if _entry_fields(was) != old:
                    raise EntryChanged()
            except (TypeError, ValueError):
                raise EntryChanged()
            new = _clean_edit(changes, old)
            if index < covered and not is_private(entry) and \
                    (new["date"], new["hours"]) != (old["date"], old["hours"]):
                raise ValueError(ON_STATEMENT)
            done["result"] = (old, new)
            if new == old:
                return
            if index == covered - 1 and ledger.get("covered_fingerprint") == _fingerprint(entry):
                done["refingerprint"] = True
            changed = {k: v for k, v in old.items() if new[k] != v}
            entry.update({k: new[k] for k in changed})
            entry.setdefault("edits", []).append({"at": _now(), "by": editor, "was": changed})
            if done.get("refingerprint"):
                done["fingerprint"] = _fingerprint(entry)
            storage.recalc_hours(c)

        # The save hooks take the ledger lock, so they run after it is released.
        if storage.update_client_atomic(username, _apply, run_hooks=False) is None:
            return None
        if "fingerprint" in done:
            ledger["covered_fingerprint"] = done["fingerprint"]
            _write_ledger(username, ledger)
    storage._after_save(username)
    return done["result"]


def billed_hours(ledger: dict) -> float:
    return round(sum(float(s.get("hours", 0)) for s in ledger["statements"]), 2)


def paid_total(client: dict) -> float:
    return sum(storage.payment_cents(p) for p in client.get("payments") or []) / 100


def amount_due(client: dict, ledger: dict) -> float:
    fee = flat_fee(client)
    owed = sum(_cents_of(s) for s in ledger["statements"]) +         (storage.to_cents(fee["amount"]) if fee else 0)
    paid = sum(storage.payment_cents(p) for p in client.get("payments") or [])
    return max(0, owed - paid) / 100


# ── Flat fees ────────────────────────────────────────────────────────────────

def flat_fee(client: dict):
    """The client's flat-fee arrangement, or None when billed hourly."""
    fee = (client or {}).get("flat_fee")
    if not isinstance(fee, dict):
        return None
    try:
        amount = float(fee.get("amount") or 0)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(amount) and amount > 0):
        return None
    return {**fee, "amount": round(amount, 2)}


def private_hours(client: dict) -> float:
    return _hours(e for e in client.get("billing_log") or [] if is_private(e))


def flat_fee_status(client: dict, ledger: dict, today: str = ""):
    """Fee, paid, remaining and payment status. Payments go to issued
    statements first; the rest counts toward the flat fee."""
    fee = flat_fee(client)
    if not fee:
        return None
    amount = fee["amount"]
    plan = fee.get("plan") if fee.get("plan") in FLAT_FEE_PLANS else "full"
    paid = round(min(amount, max(0.0, paid_total(client) - statement_total(ledger))), 2)
    remaining = round(amount - paid, 2)
    first = amount if plan == "full" else round(amount / 2, 2)
    if remaining <= 0:
        status = "paid"
    elif plan == "half" and paid >= first:
        status = "half_paid"
    elif paid > 0:
        status = "partial"
    else:
        status = "unpaid"
    due = fee.get("due_date") or ""
    today = today or datetime.now().strftime("%Y-%m-%d")
    return {
        "amount": amount, "plan": plan, "plan_label": FLAT_FEE_PLANS[plan],
        "first_payment": first, "due_date": due, "description": fee.get("description", ""),
        "set_at": fee.get("set_at", ""), "paid": paid, "remaining": remaining,
        "status": status, "overdue": remaining > 0 and bool(due) and due < today,
    }


def _valid_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise ValueError("Due date must be a date (YYYY-MM-DD).")


def set_flat_fee(username: str, amount, plan: str, due_date: str = "", description: str = "",
                 set_by: str = ""):
    """Put a client on a flat fee (or change it). The fee covers the matter:
    time not yet on a statement, and time logged from now on, is tracked
    privately. Returns the saved client, or None if not found.
    Raises ValueError for bad input."""
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("Flat fee must be a dollar amount.")
    if not (math.isfinite(amount) and 1 <= amount <= MAX_FLAT_FEE):
        raise ValueError(f"Flat fee must be between $1 and ${MAX_FLAT_FEE:,.0f}.")
    if plan not in FLAT_FEE_PLANS:
        raise ValueError("Payment plan must be full or half.")
    due_date = _valid_date(due_date)
    description = (description or "").strip()[:120]
    covered = load_ledger(username)["covered_through"] if storage.safe_username(username) == username else 0

    def mutate(client):
        old = client.get("flat_fee") if isinstance(client.get("flat_fee"), dict) else None
        verb = "updated" if old else "set"
        client["flat_fee"] = {
            "amount": amount, "plan": plan, "due_date": due_date, "description": description,
            "set_at": (old or {}).get("set_at") or _now(), "set_by": set_by,
            # Time already on a statement stays billed; everything after is private.
            "from_entry": (old or {}).get("from_entry", min(covered, len(client.get("billing_log") or []))),
        }
        client.setdefault("activity_log", []).append({
            "timestamp": _now(), "action_type": "flat_fee",
            "description": f"Flat fee {verb}: ${amount:,.2f} ({FLAT_FEE_PLANS[plan].lower()})",
        })
    return storage.update_client_atomic(username, mutate)


def clear_flat_fee(username: str):
    """Back to hourly billing. Time already logged under the flat fee stays private."""
    def mutate(client):
        if client.pop("flat_fee", None) is not None:
            client.setdefault("activity_log", []).append({
                "timestamp": _now(), "action_type": "flat_fee",
                "description": "Flat fee removed; billing is hourly again"})
    return storage.update_client_atomic(username, mutate)


# ── Issuing ──────────────────────────────────────────────────────────────────

def issue_statement(username: str, *, reason: str, issued_by: str, notify: bool,
                    only_if_over_threshold: bool = False):
    """Issue a statement for all unbilled entries. Returns the statement, or
    None when there's nothing (or nothing positive) to bill, or when
    only_if_over_threshold and the threshold isn't reached."""
    if not username or storage.safe_username(username) != username:
        return None
    with _ledger_lock(username):
        client = storage.load_client(username)
        if not client:
            return None
        ledger = _read_ledger(username)
        _check_fingerprint(username, client, ledger)
        log = client.get("billing_log") or []
        start = min(ledger["covered_through"], len(log))
        entries = _billable(log[start:])
        hours = _hours(entries)
        if not math.isfinite(hours):
            print(f"billing: non-finite hours for client {username!r}; no statement issued",
                  file=sys.stderr)
            return None
        if not entries or hours <= 0:
            return None
        rate = float(shared.HOURLY_RATE)
        amount_cents = storage.to_cents(storage.to_cents(rate) * hours / 100)
        amount = amount_cents / 100
        if only_if_over_threshold and amount < get_threshold(client.get("assigned_attorney")):
            return None
        number = max((s["number"] for s in ledger["statements"]), default=0) + 1
        dates = [e.get("date") for e in entries if e.get("date")]
        now = _now()
        statement = {
            "id": f"st_{number}", "number": number, "issued_at": now,
            "billed_through": max(dates) if dates else now[:10],
            "entries_from": start, "entries_to": len(log),
            "hours": hours, "rate": rate, "amount": amount, "amount_cents": amount_cents,
            "reason": reason, "issued_by": issued_by,
            "notice": {"status": "pending" if notify else "skipped",
                       "at": None, "error": "", "claimed_at": None},
        }
        ledger["statements"].append(statement)
        ledger["covered_through"] = len(log)
        ledger["covered_fingerprint"] = _fingerprint(log[-1])
        _write_ledger(username, ledger)
        return json.loads(json.dumps(statement))


def set_baseline(username: str) -> bool:
    """Mark every current entry as visible without issuing a statement
    (used by the migration for clients with no positive time)."""
    if not username or storage.safe_username(username) != username:
        return False
    with _ledger_lock(username):
        client = storage.load_client(username)
        if not client:
            return False
        ledger = _read_ledger(username)
        log = client.get("billing_log") or []
        if ledger["covered_through"] >= len(log):
            return False
        ledger["covered_through"] = len(log)
        ledger["covered_fingerprint"] = _fingerprint(log[-1]) if log else None
        _write_ledger(username, ledger)
        return True


# ── Views ────────────────────────────────────────────────────────────────────

_PUBLIC_STATEMENT_FIELDS = ("id", "number", "issued_at", "billed_through", "hours", "rate", "amount")


def billing_summary(client: dict, ledger: dict) -> dict:
    """Attorney-facing billing state."""
    unbilled = unbilled_entries(client, ledger)
    fee = flat_fee_status(client, ledger)
    tracked = private_hours(client)
    if fee:
        fee["tracked_hours"] = tracked
        fee["effective_rate"] = round(fee["amount"] / tracked, 2) if tracked else None
        fee["hourly_rate"] = shared.HOURLY_RATE
    return {
        "flat_fee":        fee,
        "unbilled_hours":  _hours(unbilled),
        "unbilled_amount": unbilled_amount(client, ledger),
        "threshold":       get_threshold(client.get("assigned_attorney")),
        "statement_total": statement_total(ledger),
        "paid":            paid_total(client),
        "amount_due":      amount_due(client, ledger),
        "billed_hours":    billed_hours(ledger),
        "covered_through": ledger["covered_through"],
        "statements":      [json.loads(json.dumps(s)) for s in reversed(ledger["statements"])],
    }


def client_billing_view(client: dict, ledger: dict) -> dict:
    """Client-safe billing data: statements and the entries they cover only."""
    log = client.get("billing_log") or []
    covered = min(ledger["covered_through"], len(log))
    statements = ledger["statements"]

    def statement_for(index):
        for s in statements:
            if s["entries_from"] <= index < s["entries_to"]:
                return s
        return None

    def entry_view(i, e):
        s = statement_for(i)
        hours = float(e.get("hours", 0) or 0)
        return {"date": e.get("date", ""), "hours": e.get("hours", 0), "note": e.get("note", ""),
                "category": e.get("category", ""),
                "statement_number": s["number"] if s else None,
                "amount": round(hours * float(s["rate"]), 2) if s else None}

    entries = [entry_view(i, e) for i, e in enumerate(log[:covered]) if not is_private(e)]
    latest = statements[-1] if statements else None
    return {
        "statements":      [{k: s[k] for k in _PUBLIC_STATEMENT_FIELDS} for s in reversed(statements)],
        "entries":         list(reversed(entries)),
        "payments":        [{"date": p.get("date", ""), "amount": p.get("amount", 0),
                             "method": p.get("method", "")}
                            for p in reversed(client.get("payments") or [])],
        "statement_total": statement_total(ledger),
        "paid":            paid_total(client),
        "amount_due":      amount_due(client, ledger),
        "billed_hours":    billed_hours(ledger),
        "has_new_statement": bool(latest) and latest["issued_at"] > (client.get("billing_seen_at") or ""),
        "latest_billed_through": latest["billed_through"] if latest else None,
        "hourly_rate":     shared.HOURLY_RATE,
        "flat_fee":        _client_fee_view(flat_fee_status(client, ledger)),
    }


def _client_fee_view(fee):
    if not fee:
        return None
    return {k: fee[k] for k in ("amount", "plan", "plan_label", "first_payment", "due_date",
                                "description", "paid", "remaining", "status", "overdue")}


# ── Notices ──────────────────────────────────────────────────────────────────

def _claimable(statement: dict) -> bool:
    notice = statement.get("notice") or {}
    if notice.get("status") == "pending":
        return True
    if notice.get("status") == "sending" and notice.get("claimed_at"):
        try:
            claimed = datetime.strptime(notice["claimed_at"], _TS_FORMAT)
        except ValueError:
            return True
        return (datetime.now() - claimed).total_seconds() > NOTICE_STALE_SECONDS
    return False


def send_pending_notices(username: str) -> None:
    """Claim pending notices under the ledger lock, send outside it, finalise."""
    if not username or storage.safe_username(username) != username:
        return
    with _ledger_lock(username):
        ledger = _read_ledger(username)
        claimed = []
        for statement in ledger["statements"]:
            if _claimable(statement):
                statement["notice"].update(status="sending", claimed_at=_now())
                claimed.append(json.loads(json.dumps(statement)))
        if not claimed:
            return
        _write_ledger(username, ledger)
    if NOTICE_ASYNC:
        threading.Thread(target=_deliver, args=(username, claimed), daemon=True).start()
    else:
        _deliver(username, claimed)


def _deliver(username: str, claimed: list) -> None:
    try:
        from blueprints import email_service
        client = storage.load_client(username) or {}
        email = (client.get("email") or "").strip()
        name = client.get("client_name") or username
        results = {}
        claims = {s["id"]: s["notice"].get("claimed_at") for s in claimed}
        for statement in claimed:
            if "@" not in email:
                results[statement["id"]] = ("no_email", "")
                continue
            try:
                outcome = email_service.send_statement_email(
                    name, email, statement["number"], statement["amount"],
                    statement["billed_through"])
            except Exception:
                outcome = "failed"
            results[statement["id"]] = {
                "sent": ("sent", ""),
                "not_configured": ("failed", "email not configured"),
            }.get(outcome, ("failed", "send failed"))
        with _ledger_lock(username):
            ledger = _read_ledger(username)
            for statement in ledger["statements"]:
                notice = statement["notice"]
                # Only finalise our own claim: a stale re-claim has a newer claimed_at.
                if (statement["id"] in results and notice.get("status") == "sending"
                        and notice.get("claimed_at") == claims[statement["id"]]):
                    status, error = results[statement["id"]]
                    statement["notice"].update(status=status, at=_now(), error=error)
            _write_ledger(username, ledger)
    except Exception as exc:
        print(f"[billing] notice delivery failed for {username}: {exc!r}", file=sys.stderr)


def request_resend(username: str, statement_id: str) -> bool:
    if not username or storage.safe_username(username) != username:
        return False
    with _ledger_lock(username):
        ledger = _read_ledger(username)
        for statement in ledger["statements"]:
            if statement["id"] != statement_id:
                continue
            status = statement["notice"].get("status")
            if status in ("failed", "no_email") or (status == "sending" and _claimable(statement)):
                statement["notice"].update(status="pending", error="", claimed_at=None)
                _write_ledger(username, ledger)
                return True
            return False
    return False


# ── The save hook ────────────────────────────────────────────────────────────

def _check_fingerprint(username: str, client: dict, ledger: dict) -> None:
    covered, fp = ledger["covered_through"], ledger.get("covered_fingerprint")
    log = client.get("billing_log") or []
    if covered and len(log) < covered:
        print(f"[billing] WARNING: billing_log for {username} is shorter than the billed "
              "range — a stale save may have dropped entries", file=sys.stderr)
    elif covered and fp is not None and _fingerprint(log[covered - 1]) != fp:
        print(f"[billing] WARNING: billing_log fingerprint mismatch for {username} — "
              "a stale save may have altered billed entries", file=sys.stderr)


def after_client_save(username: str) -> None:
    """Called by storage.save_client after it releases the client lock.
    Cost per save: the migration-flag read, then one locked load_client +
    ledger read in issue_statement (which also checks the fingerprint), then
    one locked ledger read in send_pending_notices — fine at this app's scale."""
    try:
        if not is_migrated():
            return
        issue_statement(username, reason="threshold", issued_by="system",
                        notify=True, only_if_over_threshold=True)
        send_pending_notices(username)
    except Exception as exc:
        print(f"[billing] after_client_save failed for {username}: {exc!r}", file=sys.stderr)
