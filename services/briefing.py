"""services/briefing.py — the morning briefing email.

Once a day (services/jobs.py, from BRIEFING_HOUR) the managing attorney gets one
email in the firm mailbox: today's and the week's court dates and deadlines,
tasks due, unanswered client messages, clients overdue for contact, firm admin
deadlines, and what the overnight review found in new documents.

It is built from the same tools the portal assistant uses, without calling
Claude, so it costs nothing and says only what the records say. It goes to the
firm's own mailbox: through Gmail's send-to-self when Gmail is connected (that
module can't address anyone else), otherwise through SendGrid's firm alert.
"""

import html
import json
import logging
from datetime import date, datetime, timedelta

import shared

log = logging.getLogger(__name__)


def _attorney() -> str:
    return shared.MANAGING_PARTNER["username"]


def _fmt_day(iso: str) -> str:
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    return f"{d:%a} {d:%b} {d.day}"


def build(now: datetime | None = None) -> dict:
    """The briefing's sections: [(heading, [lines])], plus counts."""
    from services import assistant_tools as tools, doc_review, doc_index
    now = now or datetime.now()
    today, atty = now.date(), _attorney()
    sections = []

    sched = json.loads(tools.get_schedule(atty, today.isoformat(), (today + timedelta(days=7)).isoformat()))
    def _ev(e):
        bits = [e.get("time") or "", e.get("type", ""), e.get("client") or "", e.get("matter") or ""]
        where = ", ".join(x for x in (e.get("court"), e.get("county")) if x)
        return " · ".join(b for b in bits if b) + (f" ({where})" if where else "")
    todays = [_ev(e) for e in sched["events"] if e["date"] == today.isoformat()]
    week = [f"{_fmt_day(e['date'])}: {_ev(e)}" for e in sched["events"] if e["date"] != today.isoformat()]
    sections.append(("Today", todays or ["Nothing on the calendar."]))
    if week:
        sections.append(("Next 7 days", week))

    att = json.loads(tools.get_attention_items(atty))
    tasks = [f"{t['client']}: {t['task']} (due {_fmt_day(t['due'])}"
             + (", overdue" if t["days_left"] < 0 else "") + ")" for t in att["tasks_due_within_7_days"]]
    if tasks:
        sections.append(("Tasks due", tasks))
    def _case(r):
        return r["client"] + (f" (No. {r['case_no']})" if r["case_no"] else "")
    checks = [f"{_case(r)}: court {_fmt_day(r['date'])}, but no notice found on file"
              + (f" ({r['documents_not_readable_yet']} document{'s' * (r['documents_not_readable_yet'] != 1)} "
                 "not fully read yet)" if r["documents_not_readable_yet"] else "")
              for r in att["court_dates_without_notice_on_file"]]
    checks += [f"{_case(r)}: court date {_fmt_day(r['date'])} has passed and nothing new is set"
               for r in att["court_dates_passed_nothing_new_set"]]
    for g in att["possible_duplicate_time"]:
        checks.append(f"{g['client']}: time on {_fmt_day(g['date'])} may be entered twice: "
                      + " / ".join(f"{e['hours']:g} hr {e['untrusted_note'][:60]}" for e in g["entries"]))
    if checks:
        extra_n = len(checks) - 15
        sections.append(("Worth checking", checks[:15] + ([f"and {extra_n} more (ask the assistant what needs "
                                                           "attention)"] if extra_n > 0 else [])))
    msgs = [f"{m['client']} ({m['sent']}): {m['message'][:160]}" for m in att["unanswered_client_messages"]]
    if msgs:
        sections.append(("Client messages waiting for a reply", msgs))
    follow = [f"{f['client']}: {f['days_since_contact']} days since contact" for f in att["need_follow_up"][:10]]
    if follow:
        sections.append(("Due for a check-in", follow))
    admin = [f"{a.get('title', '')}: due {_fmt_day(a.get('next_due', '') or a.get('due', ''))}"
             for a in att.get("firm_admin_due") or [] if isinstance(a, dict)]
    if admin:
        sections.append(("Firm admin", admin))
    extra = []
    if att.get("unresolved_conflicts"):
        extra.append("Unresolved conflict checks: " + ", ".join(att["unresolved_conflicts"]))
    if att.get("open_leads"):
        extra.append(f"Open leads: {att['open_leads']}")
    for d in att.get("drafts_to_review") or []:
        extra.append(f"Draft to review: {d['client']}, {d['document']}")
    from services import backup
    if backup.overdue(now):
        extra.append(backup.overdue(now))
    if extra:
        sections.append(("Also", extra))

    mine = {c["username"]: tools._name(c) for c in tools._my_clients(atty)}
    since = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    reviews = [r for r in doc_review.reviewed_since(since) if r["username"] in mine]
    rev_lines = []
    for r in reviews[:25]:
        head = ("URGENT · " if r.get("urgent") else "") + f"{mine[r['username']]}, {r['document']}"
        line = f"{head}: {r.get('document_type') or 'document'}. {r.get('summary', '')}"
        for i in (r.get("issues") or [])[:3]:
            line += f"\n    - check: {i}"
        rev_lines.append(line)
    if rev_lines:
        sections.append(("Reviewed overnight (summaries by Claude; verify against the documents)", rev_lines))
    unread = []
    for u, name in mine.items():
        for key, e in doc_index.load(u).items():
            if isinstance(e, dict) and e.get("status") in ("ocr_gave_up", "unreadable"):
                unread.append(f"{name}, {key}")
    if unread:
        sections.append(("Documents that couldn't be read (check them yourself)", unread[:15]))

    return {"date": today.isoformat(), "sections": sections,
            "counts": {"today": len(todays), "week": len(week), "tasks": len(tasks),
                       "messages": len(msgs), "reviewed": len(reviews)}}


def render(b: dict) -> tuple:
    """(subject, text, html) for a built briefing."""
    d = date.fromisoformat(b["date"])
    c = b["counts"]
    subject = (f"Morning briefing, {d:%a} {d:%b} {d.day}: {c['today']} today, "
               f"{c['tasks']} task{'s' * (c['tasks'] != 1)} due, {c['messages']} message{'s' * (c['messages'] != 1)}")
    text = [f"Good morning. Here's {d:%A}, {d:%B} {d.day}.", ""]
    parts = [f"<p style=\"margin:0 0 14px\">Good morning. Here's {d:%A}, {d:%B} {d.day}.</p>"]
    for heading, lines in b["sections"]:
        text += [heading.upper()] + [f"- {ln}" for ln in lines] + [""]
        items = "".join(
            "<li style=\"margin:0 0 4px\">" + html.escape(ln).replace("\n    - ", "<br>&nbsp;&nbsp;– ") + "</li>"
            for ln in lines)
        parts.append(f"<h3 style=\"color:#1F2A44;font-size:15px;margin:18px 0 6px\">{html.escape(heading)}</h3>"
                     f"<ul style=\"margin:0;padding-left:18px\">{items}</ul>")
    text.append("Sent by the MT Legal portal. Details are in the attorney portal.")
    parts.append("<p style=\"color:#777;font-size:12px;margin-top:22px\">Sent by the MT Legal portal. "
                 "Details are in the attorney portal.</p>")
    body = ("<div style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#222;max-width:640px\">"
            + "".join(parts) + "</div>")
    return subject, "\n".join(text), body


def send(now: datetime | None = None) -> dict:
    """Build and email the briefing to the firm mailbox. Returns how it went."""
    if not (0 <= int(shared.BRIEFING_HOUR) <= 23):
        return {"skipped": "off"}
    b = build(now)
    subject, text, body = render(b)
    if shared.GMAIL_TOKEN_FILE.exists():
        from services import gmail
        gmail.send_to_self(gmail.get_service(), subject, text, body)
        via = "gmail"
    else:
        from blueprints import email_service
        if not email_service._api_key():
            raise RuntimeError("No way to send email: connect Gmail or set SENDGRID_API_KEY.")
        # _send reports failure (the firm alert helper hides it): a failure is retried later.
        if not email_service._send(email_service._firm_email(), email_service._from_name(),
                                   subject, body, text):
            raise RuntimeError("SendGrid didn't accept the briefing.")
        via = "sendgrid"
    return {"sent": True, "via": via, **b["counts"]}
