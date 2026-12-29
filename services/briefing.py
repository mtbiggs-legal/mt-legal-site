"""services/briefing.py — the end-of-day summary, the one summary email a day.

Once a day (services/jobs.py, from DAILY_SUMMARY_HOUR) the managing attorney gets
one email in the firm mailbox: tomorrow's and the week's court dates and
deadlines, clients waiting for a reply, the day's other mail that matters, tasks
due, clients overdue for contact, firm admin deadlines, and what the overnight
review found in new documents.

It is built from the same tools the portal assistant uses, without calling
Claude (the mail and document summaries in it were written earlier). It goes to
the firm's own mailbox: through Gmail's send-to-self when Gmail is connected
(that module can't address anyone else), otherwise through SendGrid's firm
alert, and then without anything from the mailbox.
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


def _since(now: datetime) -> str:
    """When the last summary went out: 24 hours ago if unknown, a week at most."""
    from services import jobs
    state = jobs.load_state().get("daily_summary") or {}
    last = str((state.get("last_result") or {}).get("mail_read_at") or state.get("last_finished") or "")
    if not last:
        return (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    return max(last, (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S"))


def _waiting(attorney: str, mail: bool) -> list:
    from services import inbox
    lines = []
    for i in inbox.items(attorney):
        if i["handled"] or (i["kind"] != "portal" and not mail):
            continue
        line = (("URGENT · " if i["urgent"] else "") + f"{i['client']} ({i['kind_label'].lower()}, "
                f"{_fmt_day(i['when'])}): {i['text'][:300]}")
        if i.get("unverified"):
            line += " [sender not authenticated; may be forged]"
        if i.get("urgency_reason"):
            line += f"\n    - why urgent: {i['urgency_reason']}"
        for d in i.get("deadlines") or []:
            line += f"\n    - {d['date'] or 'date unclear'}: {d['description']}"
        lines.append(line)
    return lines


def _mail_sections(attorney: str, since: str) -> list:
    """New mail that isn't from a client. Each email is mentioned in one summary only."""
    from services import inbox
    found = inbox.other_mail(attorney, since)

    def line(r):
        name, addr = r.get("from_name", ""), r.get("from_email", "")
        out = f"{f'{name} <{addr}>' if name else addr}: {r.get('subject', '')}. {r.get('summary', '')}"
        if r.get("sender_verified") is False:       # unknown (not False) on mail reviewed before this was kept
            out += " [sender not authenticated; may be forged]"
        if r.get("urgency_reason"):
            out += f"\n    - why urgent: {r['urgency_reason']}"
        for d in r.get("deadlines") or []:
            out += f"\n    - {d['date'] or 'date unclear'}: {d['description']}"
        return out
    def capped(rows):
        more = len(rows) - 15
        return [line(r) for r in rows[:15]] + ([f"and {more} more in the mailbox"] if more > 0 else [])
    sections = [(head, capped(found[key])) for key, head in (
        ("urgent", "Urgent email"), ("court", "Courts and counsel"), ("new_client", "New client inquiries"),
        ("voice", "Texts and calls from numbers not on a client file")) if found[key]]
    if found["rest"]:
        n = found["rest"]
        sections.append(("Other email", [f"{n} more in the mailbox, nothing urgent (billing, vendors, other)."]))
    return sections


def build(now: datetime | None = None, mail: bool = True) -> dict:
    """The summary's sections: [(heading, [lines])], plus counts. `mail=False`
    leaves out everything that came from the mailbox."""
    from services import assistant_tools as tools, doc_review, doc_index, follow_ups
    now = now or datetime.now()
    today, atty = now.date(), _attorney()
    tomorrow, since = today + timedelta(days=1), _since(now)
    sections = []

    sched = json.loads(tools.get_schedule(atty, tomorrow.isoformat(), (today + timedelta(days=7)).isoformat()))
    def _ev(e):
        bits = [e.get("time") or "", e.get("type", ""), e.get("client") or "", e.get("matter") or ""]
        where = ", ".join(x for x in (e.get("court"), e.get("county")) if x)
        return " · ".join(b for b in bits if b) + (f" ({where})" if where else "")
    next_day = [_ev(e) for e in sched["events"] if e["date"] == tomorrow.isoformat()]
    week = [f"{_fmt_day(e['date'])}: {_ev(e)}" for e in sched["events"] if e["date"] != tomorrow.isoformat()]
    sections.append((f"Tomorrow, {_fmt_day(tomorrow.isoformat())}", next_day or ["Nothing on the calendar."]))
    if week:
        sections.append(("Rest of the next 7 days", week))
    waiting = _waiting(atty, mail)
    if waiting:
        sections.append(("Clients waiting for a reply", waiting[:20] + (
            [f"and {len(waiting) - 20} more in the portal's Inbox"] if len(waiting) > 20 else [])))
    if mail:
        sections += _mail_sections(atty, since)

    from services import court_reminders
    if court_reminders.enabled():
        going = [f"{r['client']}: court {_fmt_day(r['date'])}" + (f" at {r['time']}" if r["time"] else ", no time on file")
                 + (f" (NOT sent: {r['problem']})" if r["problem"] else "")
                 for r in court_reminders.due(tomorrow)]
        if going:
            sections.append(("Court reminders going to clients tomorrow at 9 AM", going))

    att = json.loads(tools.get_attention_items(atty))
    due = follow_ups.open_items(atty, within=1)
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
    owed = [f"{i['who']}: {i['about']}" + (f" (for {i['client']})" if i["client"] else "")
            + f", due {_fmt_day(i['due'])}" + (" (overdue)" if i["days_left"] < 0 else "")
            + ("" if i["reply_came_in"] is None else ". Mail from them has come in since; check whether it answers this"
               if i["reply_came_in"] else f". No email from {i['email']} since")
            for i in (follow_ups.mark_replies(due) if mail else [{**i, "reply_came_in": None} for i in due])]
    if owed:
        sections.append(("Follow-ups due (tell Alley when one is done)", owed))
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
    for e in att["intakes_awaiting_review"][:10]:
        dates = "; ".join(f"{d['label'].lower()} {_fmt_day(d['date'])}" for d in e["dates_within_30_days"])
        extra.append(f"New intake to review (name as typed on the website form): {e['name']}" + (f" ({dates})" if dates else ""))
    if att["intakes_awaiting_review_count"] > 10:
        extra.append(f"and {att['intakes_awaiting_review_count'] - 10} more intakes to review")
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
    reviews = [r for r in doc_review.reviewed_since(since) if r["username"] in mine]
    rev_lines = []
    for r in reviews[:25]:
        head = ("URGENT · " if r.get("urgent") else "") + f"{mine[r['username']]}, {r['document']}"
        line = f"{head}: {r.get('document_type') or 'document'}. {r.get('summary', '')}"
        for i in (r.get("issues") or [])[:3]:
            line += f"\n    - check: {i}"
        rev_lines.append(line)
    if rev_lines:
        sections.append(("New documents reviewed (summaries by Claude; verify against the documents)", rev_lines))
    unread = []
    for u, name in mine.items():
        for key, e in doc_index.load(u).items():
            if isinstance(e, dict) and e.get("status") in ("ocr_gave_up", "unreadable"):
                unread.append(f"{name}, {key}")
    if unread:
        sections.append(("Documents that couldn't be read (check them yourself)", unread[:15]))

    return {"date": today.isoformat(), "sections": sections,
            "counts": {"tomorrow": len(next_day), "week": len(week), "tasks": len(tasks),
                       "waiting": len(waiting), "reviewed": len(reviews)}}


def render(b: dict) -> tuple:
    """(subject, text, html) for a built summary."""
    d = date.fromisoformat(b["date"])
    c = {"tomorrow":0,"tasks":0,"waiting":0,**b["counts"]}
    subject = (f"Daily summary, {d:%a} {d:%b} {d.day}: {c['tomorrow']} tomorrow, "
               f"{c['tasks']} task{'s' * (c['tasks'] != 1)} due, "
               f"{c['waiting']} waiting for a reply")
    intro = f"End of day, {d:%A}, {d:%B} {d.day}."
    if b.get("morning"):
        subject = f"Alley · Morning briefing · {d:%a %b %d}"
        intro = f"Good morning. Here is your {d:%A} briefing."
    text = [intro, ""]
    parts = [f"<p style=\"margin:0 0 14px\">{intro}</p>"]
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
    """Build and email the summary to the firm mailbox. Returns how it went."""
    if not (0 <= int(shared.DAILY_SUMMARY_HOUR) <= 23):
        return {"skipped": "off"}
    from services import email_review, gmail
    service = None
    if shared.GMAIL_TOKEN_FILE.exists():
        try:
            service = gmail.get_service()
        except gmail.GmailError:             # sign-in expired: still send, by SendGrid
            log.warning("Gmail sign-in needs renewing; sending the summary by SendGrid")
    if service and shared.EMAIL_REVIEW_AUTO:
        try:
            email_review.run_review(service)      # up to the minute, and nothing already cleared
        except Exception as exc:
            log.warning("Mail not checked before the summary: %s", type(exc).__name__)
    # Mail reviewed while this one is being sent belongs to the next summary. Without
    # Gmail nothing was listed, so the next one still starts where the last left off.
    read_at = (_since(now or datetime.now()) if service is None
               else datetime.now().strftime("%Y-%m-%dT%H:%M:%S"))
    b = build(now, mail=service is not None)
    if service is None and shared.GMAIL_TOKEN_FILE.exists():
        b["sections"].append(("Gmail", ["The Gmail sign-in has expired, so email and texts aren't in this "
                                        "summary. Open the portal's Inbox and click Connect Gmail."]))
    return deliver(b,service,read_at)


def deliver(b, service=None, read_at=""):
    from services import gmail
    if b.get("morning") and shared.GMAIL_TOKEN_FILE.exists():
        try:
            service = gmail.get_service()
        except gmail.GmailError:
            log.warning("Gmail unavailable for morning briefing. Using firm email fallback.")
    subject, text, body = render(b)
    if service:
        gmail.send_to_self(service, subject, text, body)
        via = "gmail"
    else:
        from blueprints import email_service
        if not email_service._api_key():
            raise RuntimeError("No way to send email: connect Gmail or set SENDGRID_API_KEY.")
        # _send reports failure (the firm alert helper hides it): a failure is retried later.
        if not email_service._send(email_service._firm_email(), email_service._from_name(),
                                   subject, body, text):
            raise RuntimeError("SendGrid didn't accept the summary.")
        via = "sendgrid"
    return {"sent": True, "via": via, "mail_read_at": read_at, **b["counts"]}
