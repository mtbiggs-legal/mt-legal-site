"""services/assistant_desk.py — the assistant's desk-work tools: follow-up dates on emails,
travel and prep time around court, moving calendar events, private document collections, and
the status of each part of a long emailed order. Same rules as assistant_office.py.
"""

from datetime import date, datetime, timedelta

import shared
from services import assistant_tools as t
from services import audit, court_settings, storage
from services.assistant_tools import ToolError, _dump, _name, _schema, _CLIENT, resolve_client


def _text(value, what: str, limit: int) -> str:
    text = t._line(value, limit + 1)
    if not text or len(text) > limit:
        raise ToolError(f"Give {what}, up to {limit} characters.")
    return text


def _day(d) -> str:
    return f"{d:%a}, {d:%b} {d.day}"


def _when(dt: datetime) -> str:
    return f"{_day(dt)} at {court_settings.time_label(dt.strftime('%H:%M'))}"


# ── Follow-up dates on emails ────────────────────────────────────────────────

def list_follow_ups(attorney: str) -> str:
    from services import follow_ups
    rows = [{k: i[k] for k in ("id", "who", "email", "about", "due", "days_left", "client", "reply_came_in")}
            for i in follow_ups.mark_replies(follow_ups.open_items(attorney))]
    return _dump({"follow_ups": rows, "note": "reply_came_in only means mail from that address arrived since; it may be "
                                              "about something else. null means it couldn't be checked."})


def _prep_follow_up(attorney, inp):
    from services import follow_ups, gmail_drafts
    who, about, email = _text(inp.get("who"), "who it is", 100), _text(inp.get("about"), "what it is about", 300), ""
    client = _name(resolve_client(attorney, inp["client"])) if inp.get("client") else ""
    try:
        due = follow_ups.clean_day(inp.get("due"))
        if inp.get("email"):
            email = gmail_drafts.clean_addresses(str(inp["email"]))[0]
    except (follow_ups.FollowUpError, gmail_drafts.DraftError) as exc:
        raise ToolError(str(exc)) from None
    return who, about, due, email, client, (
        f"Follow up with {who}{f' ({email})' if email else ''} on {_day(date.fromisoformat(due))}: {about}"
        + (f" (for {client})" if client else ""))


def _run_follow_up(attorney, inp):
    from services import follow_ups
    who, about, due, email, client, _ = _prep_follow_up(attorney, inp)
    try:
        follow_ups.add(attorney, who, about, due, email, client)
    except follow_ups.FollowUpError as exc:
        raise ToolError(str(exc)) from None
    return "Saved. It goes in your daily summary from the day before until you close it. Nothing is sent to them."


def _prep_change_follow_up(attorney, inp):
    from services import follow_ups
    try:
        item = follow_ups.find(attorney, inp.get("id"))
        due = follow_ups.clean_day(inp["new_due"]) if inp.get("new_due") else ""
    except follow_ups.FollowUpError as exc:
        raise ToolError(f"{exc} See list_follow_ups.") from None
    what = f"the follow-up with {item['who']}: {item['about']}"
    return item, due, (f"Move to {_day(date.fromisoformat(due))} {what}" if due else f"Close {what}")


def _run_change_follow_up(attorney, inp):
    from services import follow_ups
    item, due, _ = _prep_change_follow_up(attorney, inp)
    try:
        follow_ups.update(attorney, item["id"], due)
    except follow_ups.FollowUpError as exc:
        raise ToolError(str(exc)) from None
    return f"The follow-up with {item['who']} is " + (f"now due {_day(date.fromisoformat(due))}." if due else "closed.")


# ── The calendar ─────────────────────────────────────────────────────────────

def _minutes(inp, key: str) -> int:
    try:
        n = int(inp.get(key) or 0)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a number.") from None
    if n and not 5 <= n <= 480:
        raise ToolError(f"{key} must be between 5 and 480.")
    return n


def _connected():
    from services import gcal
    if not gcal.gcal_connected():
        raise ToolError("Google Calendar isn't connected. Connect it from the dashboard first.")
    return gcal


def _prep_block(attorney, inp):
    gcal = _connected()
    c = resolve_client(attorney, inp.get("client"))
    travel, prep, alerts = _minutes(inp, "travel_minutes"), _minutes(inp, "prep_minutes"), t._alert_days(inp)
    if not (travel or prep or alerts):
        raise ToolError("Give travel_minutes, prep_minutes or alert_days.")
    day, at = str(c.get("next_court_date") or ""), court_settings.setting_for(c).get("time") or ""
    if day < date.today().isoformat():
        raise ToolError(f"{_name(c)} has no upcoming court date on file.")
    own_slot = bool(inp.get("prep_date") or inp.get("prep_time"))
    if not at and (travel or (prep and not own_slot)):
        raise ToolError(f"{_name(c)}'s court date has no time on file, so there is nothing to block time before.")
    court = datetime.strptime(f"{day} {at or '23:59'}", "%Y-%m-%d %H:%M")
    blocks, leave = [], court - timedelta(minutes=travel)
    if travel:
        blocks.append(("travel", leave, travel))
    if prep:
        start = leave - timedelta(minutes=prep)
        if own_slot:
            try:
                start = datetime.strptime(f"{inp.get('prep_date')} {inp.get('prep_time')}", "%Y-%m-%d %H:%M")
            except ValueError:
                raise ToolError("Give both prep_date (YYYY-MM-DD) and prep_time (24-hour HH:MM).") from None
            if start + timedelta(minutes=prep) > leave:
                raise ToolError("That prep time runs into court or the drive there.")
        blocks.append(("prep", start, prep))
    if any(start < datetime.now() for _, start, _ in blocks):
        raise ToolError("That time has already passed.")
    if blocks:
        try:
            taken = {b["kind"] for b in gcal.court_blocks(c["username"]) if b["court"][:10] == day}
        except Exception as exc:
            raise ToolError(f"Google Calendar didn't answer ({type(exc).__name__}).") from None
        if again := [k for k, _, _ in blocks if k in taken]:
            raise ToolError(f"There is already {' and '.join(again)} time blocked for {_name(c)}'s court date. Move it "
                            "with move_calendar_event, or remove it first (event_id from get_schedule).")
    lines = [f"- {k.title()}: {_when(s)}, {m} min" for k, s, m in blocks]
    if alerts:
        lines.append(f"- Calendar alert {t._alert_words(alerts)} before court")
    return c, court, blocks, alerts, (f"On your calendar for {_name(c)}'s court date, {_when(court) if at else _day(court)}:\n"
                                      + "\n".join(lines))


def _run_block(attorney, inp):
    from services import gcal
    c, court, blocks, alerts, _ = _prep_block(attorney, inp)
    username, done = c["username"], []
    try:
        for kind, start, minutes in blocks:
            storage.update_client_field_atomic(username, "court_blocks", True)     # so they move with the court date
            gcal.gcal_assistant_create(gcal.court_block_body(
                f"{'Travel to' if kind == 'travel' else 'Prep for'} court: {_name(c)}", kind, start, minutes, username,
                court_settings.court_at(c)))
            done.append(f"{kind} time")
    except Exception as exc:
        raise ToolError((f"Added {' and '.join(done)}, but " if done else "")
                        + f"Google Calendar didn't accept the {kind} time ({type(exc).__name__}).") from None
    said = f"Added {' and '.join(done)}. If the court date moves in the portal, it moves too." if done else ""
    if alerts:
        storage.update_client_field_atomic(username, "court_alert_days", alerts)
        ok = court_settings.sync_calendar(username) == "ok"
        said += (f" Alert set {t._alert_words(alerts)} before court. It stays on if the date moves." if ok
                 else " Google Calendar didn't take the alert, so set it there by hand.")
    audit.record("assistant_court_time_blocked", client=username, actor=attorney, role="attorney")
    return said.strip()


def _prep_move(attorney, inp):
    gcal = _connected()
    ev = gcal.gcal_assistant_event(str(inp.get("event_id") or ""))
    if not ev:
        raise ToolError("No event with that id that the assistant added (event_id from get_schedule). A client's court "
                        "date moves with update_case_info; other events have to be moved in Google Calendar.")
    title, all_day = t._line(ev.get("summary"), 200), "date" in ev["start"]
    if all_day:
        old, length = datetime.strptime(ev["start"]["date"], "%Y-%m-%d"), 60
    else:
        old, end = gcal.central(ev["start"]["dateTime"]), gcal.central(ev["end"]["dateTime"])
        length = int((end - old).total_seconds() // 60)
    d, at = t._parse_date(inp.get("date") or old.date().isoformat()), str(inp.get("time") or "").strip()
    was, length = length, _minutes(inp, "minutes") or length
    try:
        new = datetime.strptime(f"{d.isoformat()} {at or old.strftime('%H:%M')}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise ToolError("time must be 24-hour HH:MM, like 09:30 or 14:00.") from None
    all_day_now = all_day and not at
    if new == old and length == was and all_day_now == all_day:
        raise ToolError("That's where it is already. Give the new date, time or minutes.")
    if new < datetime.now() and not (all_day_now and d == date.today()):
        raise ToolError("That time has already passed.")
    show = lambda dt, whole: _day(dt) if whole else _when(dt)
    body = {k: v for k, v in ev.items() if k not in ("start", "end")}
    if all_day_now:
        days = max(1, (date.fromisoformat(ev["end"]["date"]) - old.date()).days)
        body.update(start={"date": d.isoformat()}, end={"date": (d + timedelta(days=days)).isoformat()})
    else:
        body.update(gcal.timed(new, length))
    return ev["id"], title, body, (f"Move \"{title}\" on Google Calendar from {show(old, all_day)} to {show(new, all_day_now)}"
                                   + ("" if all_day_now else f", {length} min"))


def _run_move(attorney, inp):
    from services import gcal
    event_id, title, body, _ = _prep_move(attorney, inp)
    try:
        gcal.gcal_assistant_update(event_id, body)
    except Exception as exc:
        raise ToolError(f"Google Calendar didn't move it ({type(exc).__name__}).") from None
    audit.record("assistant_calendar_event_moved", actor=attorney, role="attorney")
    return _dump({"moved": True, "event_id": event_id, "title": title, "note": "Moved on Google Calendar."})


# ── Private document collections ─────────────────────────────────────────────

def list_collections(attorney: str, client: str) -> str:
    from services import doc_collections
    c = resolve_client(attorney, client)
    return _dump({"client": _name(c), "collections": doc_collections.listing(c["username"])})


def _prep_collection(attorney, inp):
    from services import doc_collections
    c = resolve_client(attorney, inp.get("client"))
    refs = {}
    for k in ("add", "remove"):
        given = inp.get(k) or []
        found = [t._doc(c, str(d)) for d in (given if isinstance(given, list) else [given])]
        refs[k] = list(dict.fromkeys(f"{cat}/{name}" for cat, name, _ in found))
    if not (refs["add"] or refs["remove"]):
        raise ToolError("Say which documents to add or take out.")
    try:
        name = doc_collections.clean_name(c["username"], inp.get("collection"))
    except doc_collections.CollectionError as exc:
        raise ToolError(str(exc)) from None
    lines = [f"- {'Add' if k == 'add' else 'Take out'}: {r}" for k in refs for r in refs[k]]
    return c, name, refs, (f"Change {_name(c)}'s private collection \"{name}\":\n" + "\n".join(lines)
                           + "\nThe files stay where they are.")


def _run_collection(attorney, inp):
    from services import doc_collections
    c, name, refs, _ = _prep_collection(attorney, inp)
    try:
        held = doc_collections.change(c["username"], name, refs["add"], refs["remove"])
    except doc_collections.CollectionError as exc:
        raise ToolError(str(exc)) from None
    audit.record("document_collection_changed", client=c["username"], actor=attorney, role="attorney", detail=name)
    return f"\"{name}\" now holds {len(held)} document{'s' * (len(held) != 1)}." if held else f"\"{name}\" is empty, so it's gone."


# ── The status of each part of a long emailed order ──────────────────────────

STATUSES = {"done": "Done", "answered": "Answered", "for_review": "Ready for your review",
            "needs_you": "Needs something from you", "not_done": "Not done"}
CHECK = "Check the list below"


def clean_steps(steps) -> list:
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ToolError("Give 1 to 20 steps.")
    out = []
    for s in steps:
        if not isinstance(s, dict) or s.get("status") not in STATUSES:
            raise ToolError("Each step needs a part and a status: " + ", ".join(STATUSES) + ".")
        action = str(s.get("action") or "")
        if s["status"] in ("done", "for_review") and action not in {*t.ACTION_TOOLS, "save_draft_document"}:
            raise ToolError("A step that is done or for_review needs the name of the tool that did it in action. "
                            "Use answered for a question you answered.")
        out.append({"part": _text(s.get("part"), "each part of the order", 160), "status": s["status"],
                    "detail": t._line(s.get("detail"), 300), "action": action})
    return out


def step_lines(steps: list, actions: list, drafted: bool) -> list:
    """The steps as she reported them, except that "done" has to match what the code ran
    (`actions`: name, summary, done). When it doesn't, the line points at the exact record."""
    ran = {(a["name"], a["summary"]) for a in actions if a["done"]}
    failed = {a["name"] for a in actions if not a["done"] and (a["name"], a["summary"]) not in ran}
    worked = {name for name, _ in ran} | ({"save_draft_document"} if drafted else set())
    out = []
    for s in steps:
        sure = s["status"] not in ("done", "for_review") or (s["action"] in worked and s["action"] not in failed)
        out.append(f"{s['part']}: {STATUSES[s['status']] if sure else CHECK}"
                   + (f". {s['detail']}" if s["detail"] and sure else ""))
    return out


def report_steps(attorney: str, steps: list) -> str:
    """assistant_mail reads the steps from the call itself and puts them in the report."""
    clean_steps(steps)
    return "These will be listed in your email report. Don't repeat them in your reply."


DATA_TOOLS = {
    "list_follow_ups": (list_follow_ups, "The attorney's open follow-ups (people he is waiting to hear back from), with "
                        "whether mail from them has come in since.", _schema({}, [])),
    "list_collections": (list_collections, "A client's private document collections and the documents in each.",
                         _schema({"client": _CLIENT}, ["client"])),
    "report_steps": (report_steps, "For an order sent by email with several parts: the status of every part, in the order he "
                     "gave them. Call it last, once everything else is finished.",
                     _schema({"steps": {"type": "array", "items": _schema(
                         {"part": {"type": "string", "description": "What he asked for, in a few words"},
                          "status": {"type": "string", "enum": list(STATUSES)},
                          "detail": {"type": "string", "description": "The result, or exactly what is missing. One short line."},
                          "action": {"type": "string", "description": "The tool that did it. Required for done and for_review"}},
                         ["part", "status"])}}, ["steps"])),
}

ACTION_TOOLS = {
    "add_follow_up": (_prep_follow_up, _run_follow_up, "Add follow-up",
                      "Remind the attorney on a day to check whether someone answered. Contacts no one.",
                      _schema({"who": {"type": "string"}, "about": {"type": "string"},
                               "due": {"type": "string", "description": "YYYY-MM-DD"},
                               "email": {"type": "string", "description": "Their address, so a reply can be spotted"},
                               "client": _CLIENT}, ["who", "about", "due"])),
    "update_follow_up": (_prep_change_follow_up, _run_change_follow_up, "Update follow-up",
                         "Close a follow-up, or move it to another day with new_due.",
                         _schema({"id": {"type": "string", "description": "From list_follow_ups"},
                                  "new_due": {"type": "string", "description": "YYYY-MM-DD"}}, ["id"])),
    "block_court_time": (_prep_block, _run_block, "Block court time",
                         "Around a client's next court date: block travel and prep time on the attorney's Google Calendar, and "
                         "set calendar alerts days before. Travel ends when court starts and prep ends when travel starts, "
                         "unless prep_date and prep_time put it elsewhere.",
                         _schema({"client": _CLIENT, "travel_minutes": {"type": "integer"},
                                  "prep_minutes": {"type": "integer"},
                                  "prep_date": {"type": "string", "description": "YYYY-MM-DD"},
                                  "prep_time": {"type": "string", "description": "HH:MM, 24-hour"},
                                  "alert_days": t._ALERT_DAYS}, ["client"])),
    "move_calendar_event": (_prep_move, _run_move, "Move calendar event",
                            "Move an event the assistant added to Google Calendar, or change its length. Give only what "
                            "changes. A client's court date moves with update_case_info instead.",
                            _schema({"event_id": {"type": "string", "description": "From get_schedule"},
                                     "date": {"type": "string", "description": "YYYY-MM-DD"},
                                     "time": {"type": "string", "description": "HH:MM, 24-hour"},
                                     "minutes": {"type": "integer"}}, ["event_id"])),
    "update_collection": (_prep_collection, _run_collection, "Change collection",
                          "Group a client's documents in a private named collection, or take some out. A new name makes a new "
                          "collection. Files don't move, and the client never sees it.",
                          _schema({"client": _CLIENT, "collection": {"type": "string"},
                                   "add": {"type": "array", "items": {"type": "string", "description": "Category/filename"}},
                                   "remove": {"type": "array", "items": {"type": "string"}}}, ["client", "collection"])),
}
