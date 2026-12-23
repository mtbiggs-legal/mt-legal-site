"""services/daily_picture.py — what the records add up to, for the assistant and briefing.

- timeline(): one client's history in date order, from the portal's records.
- trends(): hours, billing, payments, new clients and leads by month.
- duplicate_time(): time entries that look logged twice.
- court_checks(): court dates with no notice on file, and court dates that
  passed with nothing new set.

Everything is counted by code from the client records; Claude isn't called. The
last two are leads to check, never conclusions: nothing here changes a record.
"""

import re
from collections import Counter
from datetime import date, timedelta
from difflib import SequenceMatcher

import shared
from services import billing, caseload, court_settings, doc_index, storage
from services.scheduling_orders import CASE_DATE_LABELS

NOTICE_DAYS = 30        # look this far ahead for court dates with no notice
PASSED_DAYS = 60        # and this far back for ones with nothing new set
SIMILAR = 0.75          # how alike two notes must be
# Where a court's notice would be filed. The other folders hold papers the portal or the firm
# made (intake forms, client profiles, research memos, drafts), which repeat the date in the
# record: they are no proof of a setting.
NOTICE_FOLDERS = ("Court Orders", "Scheduling Orders", "Warrants & Discovery", "Other")


def _day(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _dicts(client: dict, field: str) -> list:
    rows = client.get(field)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _name(client: dict) -> str:
    return client.get("client_name") or client.get("username", "")


def _number(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ── One client's timeline ────────────────────────────────────────────────────

# Logged as activity too, but taken from the record itself (or not case history).
_SKIP_ACTIVITY = {"message_sent", "time_logged", "payment_received", "filing_filed",
                  "password_changed", "password_reset_requested"}
_FROM = {"client": "Message from the client", "attorney": "Message to the client",
         "ai": "Automatic reply to the client"}


def timeline(client: dict, start: date, end: date, limit: int = 150) -> dict:
    today, events = date.today(), []

    def add(when, kind, what="", **more):
        d = _day(when)
        if d and start <= d <= end:
            at = str(when)[11:16]
            events.append({"date": d.isoformat(), **({"time": at} if at else {}), "type": kind,
                           **({"what": what} if what else {}), **({"upcoming": True} if d > today else {}), **more})

    for a in _dicts(client, "activity_log"):
        if a.get("action_type") not in _SKIP_ACTIVITY:
            add(a.get("timestamp"), str(a.get("action_type") or "activity").replace("_", " ").capitalize(),
                untrusted_note=str(a.get("description") or "")[:300])
    for m in _dicts(client, "messages"):
        add(m.get("date"), _FROM.get(m.get("from"), "Message"), untrusted_message=str(m.get("text") or "")[:300])
    for e in _dicts(client, "billing_log"):
        state = " (automatic, waiting for approval)" if e.get("pending_review") else \
            " (automatic, rejected)" if e.get("rejected") else ""
        add(e.get("date"), "Time entry", f"{_number(e.get('hours')):g} hr{state}",
            untrusted_note=str(e.get("note") or "")[:200])
    for p in _dicts(client, "payments"):
        add(p.get("date"), "Payment", f"${storage.payment_cents(p) / 100:,.2f} {p.get('method') or ''}".strip())
    for s in billing.load_ledger(client["username"])["statements"]:
        add(s.get("issued_at"), "Statement issued", f"No. {s.get('number')}, ${billing._cents_of(s) / 100:,.2f}")
    for f in _dicts(client, "filings"):
        add(f.get("filed_at"), "Filed", str(f.get("title") or ""))
        if f.get("hearing_date") != client.get("next_court_date"):
            add(f.get("hearing_date"), "Hearing", str(f.get("hearing_label") or ""))
    for h in _dicts(client, "court_settings_history"):
        prev = h.get("previous") if isinstance(h.get("previous"), dict) else {}
        changed, was = _day(h.get("replaced_at")), _day(prev.get("date"))
        if was and prev.get("date") != client.get("next_court_date"):
            moved = f"; changed on {changed.isoformat()}" if changed and changed < was else ""
            add(prev["date"], "Court date", (prev.get("setting_type") or "Setting") + moved)
    setting = client.get("next_court_setting") if isinstance(client.get("next_court_setting"), dict) else {}
    for case in caseload.cases_for(client, include_closed=True):
        same = setting.get("date") == case["next_court_date"]
        what = [setting.get("setting_type") if same else "", court_settings.time_label(setting.get("time")) if same else "",
                case["court"], case["case_no"] and f"No. {case['case_no']}"]
        add(case["next_court_date"], "Court date", ", ".join(x for x in what if x))
    dates = client.get("case_dates") if isinstance(client.get("case_dates"), dict) else {}
    for kind, entry in dates.items():
        if isinstance(entry, dict):
            add(entry.get("date"), "Case deadline", CASE_DATE_LABELS.get(kind, kind))

    events.sort(key=lambda e: (e["date"], e.get("time", "")))
    # Over the limit, the oldest go: what is coming up always stays.
    shown = events[-limit:]
    return {"from": start.isoformat(), "to": end.isoformat(), "count": len(events),
            "older_not_shown": len(events) - len(shown), "events": shown}


# ── Practice trends ──────────────────────────────────────────────────────────

def _first_entry(client: dict) -> str:
    """The earliest date in the client's file. Records don't store an opened date."""
    days = [_day(r.get(k)) for field, k in (("activity_log", "timestamp"), ("billing_log", "date"),
                                            ("messages", "date"), ("payments", "date"))
            for r in _dicts(client, field)]
    return min((d.isoformat() for d in days if d), default="")


def trends(clients: list, leads: list, months: int = 6, today: date | None = None) -> dict:
    """The last `months` full months plus this one so far. `clients` includes archived ones."""
    today = today or date.today()
    keys, y, m = [], today.year, today.month
    for _ in range(months + 1):
        keys.append(f"{y}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    fields = ("hours_logged", "billable_hours", "billed_cents", "paid_cents", "new_clients", "new_leads")
    rows = {k: dict.fromkeys(fields, 0) for k in keys}
    undated, first = Counter(), []

    def count(when, field, amount, what=""):
        d = _day(when)
        if d and d.isoformat()[:7] in rows:
            rows[d.isoformat()[:7]][field] += amount
        elif not d and what:
            undated[what] += 1

    for c in clients:
        for e in _dicts(c, "billing_log"):
            if e.get("rejected"):
                continue
            count(e.get("date"), "hours_logged", _number(e.get("hours")), "time entries")
            if not billing.is_private(e):
                count(e.get("date"), "billable_hours", _number(e.get("hours")))
        for s in billing.load_ledger(c["username"])["statements"]:
            count(s.get("issued_at"), "billed_cents", billing._cents_of(s))
        for p in _dicts(c, "payments"):
            count(p.get("date"), "paid_cents", storage.payment_cents(p), "payments")
        opened = _first_entry(c)
        count(opened, "new_clients", 1, "clients")
        if opened:
            first.append(opened)
    for lead in leads:
        count(lead.get("timestamp"), "new_leads", 1, "leads")

    def view(r: dict) -> dict:
        return {"hours_logged": round(r["hours_logged"], 2), "billable_hours": round(r["billable_hours"], 2),
                "statements_issued": r["billed_cents"] / 100, "payments_received": r["paid_cents"] / 100,
                "new_clients": r["new_clients"], "new_leads": r["new_leads"]}

    full, half = keys[:-1], months // 2
    total = lambda ks: view({f: sum(rows[k][f] for k in ks) for f in fields})
    return {
        "months": [{"month": k, **view(rows[k])} for k in full],
        "this_month_so_far": {"month": keys[-1], "through": today.isoformat(), **view(rows[keys[-1]])},
        "comparison": {"earlier": {"months": full[:half], **total(full[:half])},
                       "recent": {"months": full[-half:], **total(full[-half:])}},
        "records_begin": min(first, default=""),
        "entries_without_a_date": dict(undated),
        "notes": ["New clients are dated by the earliest entry in their file.",
                  "Rejected automatic time is left out; time under a flat fee, or waiting for approval, is in "
                  "hours_logged but not billable_hours.",
                  "Months before records_begin are empty because the portal has no records, not because "
                  "nothing happened."],
    }


# ── Time that looks logged twice ─────────────────────────────────────────────

def _plain(note) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(note or "").lower()))


def _same_work(a: dict, b: dict) -> bool:
    if a.get("auto") and b.get("auto"):
        return False                       # the portal logs one entry for each thing it did
    x, y = _plain(a["untrusted_note"]), _plain(b["untrusted_note"])
    if x == y:
        return bool(x) or a["hours"] == b["hours"]
    # Different numbers are different work: "Motion 1" and "Motion 2".
    if re.findall(r"\d+", x) != re.findall(r"\d+", y):
        return False
    return a["hours"] == b["hours"] and SequenceMatcher(None, x, y).ratio() >= SIMILAR


def duplicate_time(client: dict, since: date, unbilled_only: bool = False) -> list:
    """Groups of same-day entries for one client with the same or nearly the same note."""
    log = client.get("billing_log") if isinstance(client.get("billing_log"), list) else []
    covered = billing.load_ledger(client["username"])["covered_through"]
    by_day = {}
    for n, e in enumerate(log):
        d = _day(e.get("date")) if isinstance(e, dict) else None
        if d and d >= since and not e.get("rejected") and _number(e.get("hours")) > 0:
            status = "waiting for approval" if e.get("pending_review") else \
                "not billed to the client" if billing.is_private(e) else \
                "on a statement" if n < covered else "not billed yet"
            by_day.setdefault(d.isoformat(), []).append(
                {"hours": _number(e.get("hours")), "untrusted_note": str(e.get("note") or "")[:200],
                 "status": status, "auto": bool(e.get("auto"))})
    out = []
    for day, entries in sorted(by_day.items(), reverse=True):
        groups = []
        for e in entries:
            home = next((g for g in groups if any(_same_work(e, other) for other in g)), None)
            home.append(e) if home else groups.append([e])
        for g in groups:
            if len(g) > 1 and not (unbilled_only and all(e["status"] == "on a statement" for e in g)):
                out.append({"client": _name(client), "username": client["username"], "date": day, "entries": g})
    return out


# ── Court dates to check ─────────────────────────────────────────────────────

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december")


def _date_pattern(d: date):
    """The ways a notice writes a date: 11/2/2026, November 2, 2026, 2nd day of November, 2026..."""
    name = _MONTHS[d.month - 1]
    month = rf"(?:{name}|{name[:3]}|sept)\.?" if d.month == 9 else rf"(?:{name}|{name[:3]})\.?"
    day, year = rf"0?{d.day}(?:st|nd|rd|th)?", rf"(?:{d.year}|'?{d.year % 100:02d})"
    return re.compile(rf"(?<!\d)(?<!\d[/.-])(?:0?{d.month}\s*[/.-]\s*0?{d.day}\s*[/.-]\s*{year}|{d.year}-{d.month:02d}-{d.day:02d}"
                      rf"|{day}\s+(?:day\s+of\s+)?{month},?\s+{year})(?!\d)"
                      rf"|\b{month}\s+{day},?\s+{year}(?!\d)", re.I)


def _files(username: str) -> list:
    root = shared.CLIENT_FILES_DIR / username / "documents"
    return [(folder.name, f.name, f) for folder in sorted(root.iterdir()) if folder.is_dir()
            for f in sorted(folder.iterdir()) if f.is_file()] if root.is_dir() else []


def _has_notice(client: dict, day: date, files: list) -> tuple:
    """A setting the attorney confirmed from a document, a stamped filing with that hearing,
    or a paper in NOTICE_FOLDERS that shows the date: (whether a document supports the date, documents that couldn't be checked)."""
    iso, names = day.isoformat(), {f"{c}/{n}" for c, n, _ in files}
    setting = client.get("next_court_setting") if isinstance(client.get("next_court_setting"), dict) else {}
    if setting.get("date") == iso and setting.get("source") in {n for _, n, _ in files}:
        return True, 0
    if any(f.get("hearing_date") == iso and f.get("stamped_file") in names for f in _dicts(client, "filings")):
        return True, 0
    pattern, unread, index = _date_pattern(day), 0, doc_index.load(client["username"])
    for category, filename, path in files:
        if category not in NOTICE_FOLDERS:
            continue
        entry = index.get(f"{category}/{filename}")
        current = isinstance(entry, dict) and entry.get("sig") == doc_index.signature(path)
        pages = (entry.get("pages") or []) if current else []
        if any(pattern.search(p) for p in pages):
            return True, 0
        unread += not pages or any(not p.strip() for p in pages)
    return False, unread


def court_checks(clients: list, today: date | None = None) -> dict:
    """{"no_notice": [...], "passed": [...]} for the open cases of these clients."""
    today = today or date.today()
    no_notice, passed = [], []
    for c in clients:
        files = None
        for case in caseload.cases_for(c):
            day = _day(case["next_court_date"])
            if not day:
                continue
            row = {"client": _name(c), "username": c["username"], "case_no": case["case_no"], "court": case["court"],
                   "date": day.isoformat(), "days": (day - today).days}
            if today <= day <= today + timedelta(days=NOTICE_DAYS):
                files = _files(c["username"]) if files is None else files
                found, unread = _has_notice(c, day, files)
                if not found:
                    no_notice.append({**row, "documents_not_readable_yet": unread})
            elif today - timedelta(days=PASSED_DAYS) <= day < today:
                passed.append(row)
    key = lambda r: r["date"]
    return {"no_notice": sorted(no_notice, key=key), "passed": sorted(passed, key=key, reverse=True)}
