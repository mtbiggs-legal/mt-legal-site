"""services/court_reminders.py — email each client about their next court date.

Two emails per date: one in the week before (3 to 7 days ahead) and one the day
before. The daily job in services/jobs.py sends them. Reminders are OFF until the
attorney turns them on (the assistant's set_court_reminders), and can be off for
one client. A date that moves gets its own reminders.

The email has the date, time and court only: no charge, case number or anything
else about the case, since a client's email may be seen by others.
"""

import logging
from datetime import date, datetime

import shared
from services import audit, court_settings, storage

log = logging.getLogger(__name__)

KEEP_SENT = 20


def _path():
    return shared.FIRM_SETTINGS_DIR / "court-reminders.json"


def enabled() -> bool:
    return (storage.read_json(_path(), {}) or {}).get("on") is True


def set_enabled(on: bool, by: str) -> None:
    storage.write_json(_path(), {"on": bool(on), "changed_by": by,
                                 "changed_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})
    audit.record("court_reminders_on" if on else "court_reminders_off", actor=by, role="attorney")


def set_client(username: str, on: bool, by: str) -> None:
    storage.update_client_field_atomic(username, "court_reminders_off", not on)
    audit.record("court_reminders_on" if on else "court_reminders_off", client=username, actor=by, role="attorney")


def _stage(days: int) -> str:
    return "day" if days == 1 else "week" if 3 <= days <= 7 else ""


def due(today: date | None = None) -> list:
    """What would go out on this day: [{client, username, date, time, stage, problem}]."""
    today = today or date.today()
    out = []
    for c in storage.all_clients():
        if c.get("archived") or c.get("court_reminders_off"):
            continue
        try:
            day = date.fromisoformat(str(c.get("next_court_date") or ""))
        except ValueError:
            continue
        stage = _stage((day - today).days)
        if not stage or f"{day.isoformat()}|{stage}" in (c.get("court_reminders_sent") or []):
            continue
        out.append({"client": c.get("client_name") or c["username"], "username": c["username"],
                    "date": day.isoformat(), "time": court_settings.court_time(c), "stage": stage,
                    "problem": "" if "@" in str(c.get("email") or "") else "no email address on file"})
    return sorted(out, key=lambda r: (r["date"], r["client"]))


def send_due(today: date | None = None) -> dict:
    """Send today's reminders. Raises if any failed, so the job tries those again."""
    from blueprints import email_service
    if not enabled():
        return {"skipped": "off"}
    sent = failed = no_email = 0
    for r in due(today):
        if r["problem"]:
            no_email += 1
            continue
        c = storage.load_client(r["username"]) or {}
        if c.get("next_court_date") != r["date"]:            # changed since the list was made
            continue
        try:
            ok = email_service.send_court_reminder_email(
                r["client"], c["email"].strip(), date.fromisoformat(r["date"]), court_settings.court_time(c),
                court=c.get("court") or "", county=c.get("county") or "",
                courtroom=court_settings.setting_for(c).get("courtroom") or "")
        except Exception:
            log.exception("A court reminder failed")
            ok = False
        if not ok:
            failed += 1
            continue
        sent += 1
        mark = f"{r['date']}|{r['stage']}"

        def note(cl):
            cl["court_reminders_sent"] = [*(cl.get("court_reminders_sent") or []), mark][-KEEP_SENT:]
        storage.update_client_atomic(r["username"], note)
        storage._log_activity(r["username"], "court_reminder", f"Court date reminder emailed ({r['date']}).")
    if failed:
        raise RuntimeError(f"{failed} court reminder(s) didn't send")
    return {"sent": sent, "no_email": no_email}
