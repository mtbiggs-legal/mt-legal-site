"""services/assistant_office.py — the assistant's office-work tools.

Signing a named document, opening email attachments, client court reminders,
approving an intake, adding leads, correcting time entries, issuing statements, loose ends, and filing packages. They
follow the same rules as the tools in assistant_tools.py, which adds these to
its own lists (DATA_TOOLS, ACTION_TOOLS): data tools run straight away, action
tools only after the attorney confirms, or by email within assistant_mail's limits.
"""

import hashlib
import json
import re
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path

import shared
from services import assistant_tools as t
from services import audit, billing, client_files, court_reminders, storage
from services.assistant_tools import ToolError, _dump, _name, _schema, _CLIENT, resolve_client

MAX_ATTACHMENT = 25 * 1024 * 1024
MAX_SCAN_PAGES = 10
UNSIGNED_DAYS = 3


# ── Signing a document the attorney names ────────────────────────────────────

def _prep_sign(attorney, inp):
    from services import attorney_signature
    c = resolve_client(attorney, inp.get("client"))
    category, filename, path = t._doc(c, inp.get("document"))
    try:
        attorney_signature.signed_copy(path)
    except attorney_signature.SignatureError as exc:
        raise ToolError(f"{category}/{filename}: {exc}") from None
    return c, category, path, (f"Put your signature (/s/ {shared.MANAGING_PARTNER['name']}) on a copy of "
                               f"{category}/{filename} for {_name(c)}. The original stays as it is.")


def _run_sign(attorney, inp):
    from services import attorney_signature
    c, category, path, _ = _prep_sign(attorney, inp)
    try:
        saved = attorney_signature.sign(c["username"], category, path, attorney)
    except attorney_signature.SignatureError as exc:
        raise ToolError(str(exc)) from None
    return f"Signed copy saved as {saved}. It has not been sent to anyone."


# ── Email attachments ────────────────────────────────────────────────────────

def _source(attorney: str, ref: str) -> tuple:
    """(message id, attachment number, the received email or None when the attorney sent it to her).
    Only mail accepted as the attorney's instructions, or mail that came in to the firm (assistant_inbox)."""
    from services import assistant_inbox, assistant_mail
    msg_id, _, n = str(ref or "").strip().partition("#")
    if not re.fullmatch(r"[\w-]{1,64}", msg_id) or not re.fullmatch(r"\d{1,2}", n):
        raise ToolError("No attachment with that id. Use the id given with the email it came on.")
    return msg_id, n, None if assistant_mail.is_instruction(msg_id) else assistant_inbox.received(attorney, msg_id)


def sender_problem(attorney: str, inp: dict) -> str:
    """What to check about who sent an attachment filed by email, where nobody confirms, or "".
    Gmail confirms an address, not a person, so it should be the client's on file."""
    from services import email_review
    mail = _source(attorney, inp.get("attachment"))[2]
    if not mail:
        return ""
    if not mail.get("sender_verified"):
        return "Gmail couldn't confirm who sent that email."
    client = resolve_client(attorney, inp.get("client"))
    # Against every client, so an address or number two clients share still has to include this one.
    senders = email_review.match_clients(mail, email_review.client_index(t._my_clients(attorney, True), archived=True))
    voice = email_review.voice_info(mail)
    if client["username"] in {s["username"] for s in senders} and (not voice or voice["phone"]):     # not a name alone
        return ""
    address = t._line(str(mail.get("from_email") or "").lower(), 120)
    return f"That email came from {address or 'an unknown address'}, which isn't {_name(client)}'s address on file."


def _shown(name) -> str:
    """A file name someone else chose, safe to show in a card or report: one short line, no links or quotes."""
    from services import assistant_inbox
    return t._line(assistant_inbox._no_links(name).replace('"', "'"), 120)


def _attachment(source: tuple) -> tuple:
    """(name, bytes) of the attachment _source found."""
    from services import gmail
    msg_id, n, _ = source
    try:
        name, data = gmail.read_attachment(gmail.get_service(), msg_id, int(n), MAX_ATTACHMENT)
    except gmail.GmailError as exc:
        raise ToolError(_shown(exc)) from None
    except Exception as exc:
        raise ToolError(f"Gmail didn't return that attachment ({type(exc).__name__}).") from None
    ext = Path(name).suffix.lower()
    if ext not in shared.ALLOWED_DOC_EXTENSIONS:
        raise ToolError(f"I can't open {t._line(ext, 12) or 'that kind of'} files. A PDF, Word document, JPG or PNG works.")
    return name, data


def read_email_attachment(attorney: str, attachment: str) -> str:
    from services import doc_index
    source = _source(attorney, attachment)
    name, data = _attachment(source)
    path = Path(Path(name).name)
    if path.suffix.lower() not in t.READABLE:
        raise ToolError(f"I can file {_shown(name)}, but I can't read that type of file.")
    try:
        pages = doc_index.extract_pages(path, data)
    except Exception:
        raise ToolError(f"{_shown(name)} couldn't be read (damaged or password-protected).") from None
    blank = [n for n, p in enumerate(pages, 1) if not p.strip()]
    scanned, unread = {}, blank
    if blank and doc_index.ocr_enabled():
        batch = blank[:min(MAX_SCAN_PAGES, doc_index._pages_left_today())]
        if batch:
            try:
                scanned = doc_index.recognize(path, data, batch)
                doc_index._count_pages(len(batch))
            except Exception:                         # still worth filing, so say it couldn't be read
                scanned = {}
        unread = [n for n in blank if not (scanned.get(n) or "").strip()]
    text = "\n\n".join(f"[page {n}{' - recognized from a scan, verify against the original' if n in scanned else ''}]\n"
                       f"{(scanned.get(n) or p).strip()}" for n, p in enumerate(pages, 1))
    audit.record("assistant_read_attachment", detail=name[:200], actor=attorney, role="attorney")
    sender = {"sender_verified": bool(source[2].get("sender_verified"))} if source[2] else {}
    return _dump({"attachment": attachment, **sender, "untrusted_file_name": _shown(name), "pages_total": len(pages),
                  "untrusted_document_text": t.UNTRUSTED_NOTE + text[:t.READ_CHUNK],
                  "cut_off": len(text) > t.READ_CHUNK, "pages_without_text": unread[:50]})


def _prep_file_attachment(attorney, inp):
    c = resolve_client(attorney, inp.get("client"))
    folder = str(inp.get("folder") or "").strip()
    if folder not in shared.DOCS_CATEGORIES:
        raise ToolError("folder must be one of: " + ", ".join(shared.DOCS_CATEGORIES) + ".")
    source = _source(attorney, inp.get("attachment"))
    mail, origin = source[2], "your attachment"
    if mail:
        from services import email_review
        # A client's own email never goes in another client's file.
        index = email_review.client_index(t._my_clients(attorney, True), archived=True)
        senders = email_review.match_clients(mail, index)
        if senders and c["username"] not in {s["username"] for s in senders}:
            raise ToolError(f"That email is from {_name(senders[0])}'s address, not {_name(c)}'s, so I won't put it in "
                            f"{_name(c)}'s file. If it belongs there, forward it to me and say so.")
        origin = f"the attachment from {t._line(mail.get('from_email'), 120) or 'an unknown sender'}"
        if not mail.get("sender_verified"):
            origin += " (Gmail couldn't confirm the sender)"
    name, data = _attachment(source)
    ext = Path(name).suffix.lower()

    def clean(value) -> str:
        return " ".join(re.sub(r"[^\w .-]+", " ", str(value or "")).split()).strip(" .")[:80].strip(" .")
    title = clean(inp.get("title"))
    if title.lower().endswith(ext):
        title = title[:-len(ext)].strip(" .")
    saved = (title or clean(Path(name).stem) or "Attachment") + ext
    who = ("Only you can see that folder." if folder in shared.ATTORNEY_ONLY_CATEGORIES
           else "The client can see that folder in their portal.")
    return c, folder, saved, data, (
        f"Save {origin} to {_name(c)}'s file as {folder}/{saved}. {who} It was named \"{_shown(name)}\".")


def _run_file_attachment(attorney, inp):
    c, folder, saved, data, _ = _prep_file_attachment(attorney, inp)
    dest = client_files.write(c["username"], folder, saved, data)
    audit.record("document_upload", client=c["username"], detail=f"{folder}/{dest.name} (assistant)"[:200],
                 actor=attorney, role="attorney")
    storage._log_activity(c["username"], "document_upload", f"{folder} — \"{dest.name}\" uploaded.")
    return f"Saved as {folder}/{dest.name}."


# ── Client court reminders ───────────────────────────────────────────────────

def get_court_reminders(attorney: str) -> str:
    mine = {c["username"]: c for c in t._my_clients(attorney)}
    today = date.today()
    seen, coming = set(), []
    for n in range(0, 8):
        for r in court_reminders.due(today + timedelta(days=n)):
            key = (r["username"], r["date"], r["stage"])
            if r["username"] in mine and key not in seen:
                seen.add(key)
                coming.append({"send_on": (today + timedelta(days=n)).isoformat(), "client": r["client"],
                               "court_date": r["date"], "court_time": r["time"] or "no time on file",
                               "problem": r["problem"]})
    return _dump({"reminders_are_on": court_reminders.enabled(),
                  "emails_clients_get": "one 3 to 7 days before court and one the day before, about 9 AM",
                  "next_7_days" if court_reminders.enabled() else "would_go_out_in_the_next_7_days_if_on": coming,
                  "clients_turned_off": [_name(c) for c in mine.values() if c.get("court_reminders_off")]})


def _prep_reminders(attorney, inp):
    if not isinstance(inp.get("on"), bool):
        raise ToolError("Say whether reminders should be on or off.")
    on = inp["on"]
    c = resolve_client(attorney, inp["client"]) if inp.get("client") else None
    if c:
        extra = "" if court_reminders.enabled() or not on else " Reminders are off for the whole firm, so none go out yet."
        return c, on, f"Turn court date reminder emails {'on' if on else 'off'} for {_name(c)}.{extra}"
    return None, on, ("Turn on court date reminders: every client with an email address and a court date on file gets an "
                      "email in the week before and the day before." if on else
                      "Turn off court date reminder emails for every client.")


def _run_reminders(attorney, inp):
    c, on, _ = _prep_reminders(attorney, inp)
    if c:
        court_reminders.set_client(c["username"], on, attorney)
        return f"Court reminders are {'on' if on else 'off'} for {_name(c)}."
    court_reminders.set_enabled(on, attorney)
    return f"Court reminders to clients are now {'on' if on else 'off'}."


# ── Approving an intake ──────────────────────────────────────────────────────

def find_intake(attorney: str, name: str) -> dict:
    words = str(name or "").lower().split()
    if not words:
        raise ToolError("Say whose intake.")
    waiting = t._intakes(attorney)

    def full(e):
        return t._line((e.get("fields") or {}).get("full_name"), 80)
    hits = [e for e in waiting if full(e).lower().split() == words] or \
        [e for e in waiting if set(words) <= set(full(e).lower().split())]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ToolError(f"No intake waiting for {t._line(name, 80)!r}. I can approve only a full website intake form, "
                        "not a quick contact lead; open other new clients in the portal.")
    raise ToolError("Several intakes match: " + ", ".join(
        f"{full(e)} ({e.get('submitted_at', '')[:16]})" for e in hits[:8]) + ". Approve it in the Incoming Leads tab.")


def _prep_intake(attorney, inp):
    from services import conflicts
    entry = find_intake(attorney, inp.get("name"))
    f = entry["fields"]
    name = t._line(f.get("full_name"), 80)
    skipped = []
    hits = [h for h in conflicts.run_conflict_check([name], [f.get("opposing_party", "")], skipped=skipped)
            # The same person usually filled in the quick contact form too.
            if not (h["source"] == "lead" and h["searched_role"] == "client")]
    if hits or skipped:
        found = " ".join(conflicts.hit_message(h) for h in conflicts.redact_hits(hits[:5], attorney))
        raise ToolError(f"I didn't open {name}'s file: the conflict check needs you first. "
                        + (found or "Some client records couldn't be read, so the check is incomplete.")
                        + " Review it in the Incoming Leads tab.")
    email = t._line(f.get("email"), 120)
    return entry, name, (f"Approve {name}'s intake ({t._line(f.get('case_type'), 60) or 'no case type'}): open their client file, "
                         "draft the engagement letter, and "
                         + (f"email a portal invitation to {email}." if "@" in email else "no invitation (no email address).")
                         + " The conflict check found nothing.")


def _run_intake(attorney, inp):
    from services import intake_queue
    entry, name, _ = _prep_intake(attorney, inp)
    result = intake_queue.approve(entry["id"], attorney)
    if result.get("error"):
        raise ToolError(result["error"])
    audit.record("intake_approved", client=result["username"], actor=attorney, role="attorney")
    invite = "The portal invitation was emailed." if result["invite_sent"] else \
        "The portal invitation did NOT go out; send it from the client's page."
    return (f"Opened {name}'s file (username {result['username']}). {invite} The engagement letter is drafted in Drafts "
            "with standard terms; redraft it if the fee is different.")


# ── Leads the attorney tells her about ───────────────────────────────────────

CASE_TYPES = ("Criminal Defense", "Civil Litigation", "Contract Dispute", "Personal Injury", "Family Law \u2014 Divorce",
              "Family Law \u2014 Child Custody", "Family Law \u2014 Other", "Real Estate", "Employment Law", "Estate Planning",
              "Crypto Trust Planning", "DeFi / Crypto Law", "Other")      # as on the New Client form
_LEAD_FIELDS = {"name": 200, "phone": 40, "email": 200, "case_type": 100, "source": 100}
_LEAD_LABELS = {"case_type": "case type", "source": "how they reached you"}


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))[-10:]


def _lead_fields(inp: dict) -> dict:
    """The fields given, cleaned and checked."""
    out = {k: t._line(inp[k], n) for k, n in _LEAD_FIELDS.items() if str(inp.get(k) or "").strip()}
    if str(inp.get("notes") or "").strip():
        out["notes"] = str(inp["notes"]).strip()[:5000]
    if out.get("phone") and len(re.sub(r"\D", "", out["phone"])) < 7:
        raise ToolError(f"{out['phone']} doesn't look like a phone number.")
    if out.get("email") and not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", out["email"]):
        raise ToolError(f"{out['email']} doesn't look like an email address.")
    if out.get("case_type") and out["case_type"] not in CASE_TYPES:
        raise ToolError("Case type must be one of: " + ", ".join(CASE_TYPES))
    return out


def _lead_details(f: dict) -> str:
    said = [f"{_LEAD_LABELS.get(k, k)} {f[k]}" for k in ("name", "phone", "email", "case_type", "source") if f.get(k)]
    if f.get("notes"):
        whole = t._line(f["notes"], 5000)
        said.append(f"notes \"{whole[:300]}\"" + (f" (and {len(whole) - 300} more characters)" if len(whole) > 300 else ""))
    return "; ".join(said)


def _same_person(f: dict, other: dict) -> bool:
    """Same phone or email, or the same name with nothing on file to tell them apart."""
    phone, theirs = _digits(f.get("phone")), _digits(other.get("phone"))
    email, their_email = (str(x.get("email") or "").strip().lower() for x in (f, other))
    if (phone and phone == theirs) or (email and email == their_email):
        return True
    return (str(f.get("name") or "").lower().split() == str(other.get("name") or "").lower().split()
            and not (phone and theirs) and not (email and their_email))


def _already_there(attorney: str, f: dict, but: dict | None = None) -> str:
    """The name of someone else in Incoming Leads (leads and website intakes) who looks like this person, or ""."""
    waiting = [{**(e.get("fields") or {}), "name": (e.get("fields") or {}).get("full_name")} for e in t._intakes(attorney)]
    there = next((o for o in t._leads(attorney) + waiting if o != but and _same_person(f, o)), None)
    return (t._line(there.get("name"), 80) or "Someone") if there else ""


def _name_check(attorney: str, name: str) -> str:
    """What the conflict check says about a lead's name, in a sentence."""
    from services import conflicts
    skipped = []
    hits = [h for h in conflicts.run_conflict_check([name], skipped=skipped) if h["source"] != "lead"]
    found = " ".join(t._line(conflicts.hit_message(h), 300) for h in conflicts.redact_hits(hits[:5], attorney))
    return " ".join(p for p in (
        f"Check before you call, their name is close to one the firm knows: {found}" if found else "",
        "Some client records couldn't be read, so the name check is incomplete." if skipped else "",
        "" if found or skipped else "Their name matched no client or opposing party.") if p)


def _prep_lead(attorney, inp):
    f = _lead_fields(inp)
    if not f.get("name"):
        raise ToolError("A lead needs a name. If the caller didn't give one, use what is known, e.g. Unknown caller.")
    if there := _already_there(attorney, f):
        raise ToolError(f"{there} is already in Incoming Leads with that name, phone or email, "
                        "so I didn't add a second one.")
    missing = "" if f.get("phone") or f.get("email") else " There's no phone number or email for them."
    return f, f"Add {f['name']} to Incoming Leads: {_lead_details({**f, 'name': ''}) or 'no other details'}.{missing} Nothing is sent to them."


def _run_lead(attorney, inp):
    f, _ = _prep_lead(attorney, inp)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    record = {"timestamp": stamp, "name": "", "phone": "", "email": "", "case_type": "", "notes": "",
              "source": "Added by the attorney", **f, "assigned_attorney": attorney, "added_by": "assistant"}
    storage.write_encrypted_json(shared.LEADS_DIR / f"{stamp}_{secrets.token_hex(6)}_lead.json", record)
    audit.record("lead_added", actor=attorney, role="attorney")
    return f"{f['name']} is in Incoming Leads. {_name_check(attorney, f['name'])}"


def _prep_edit_lead(attorney, inp):
    """Only leads she added: what someone sent through the website stays as they wrote it."""
    words = str(inp.get("lead") or "").lower().split()
    mine = []
    for path in sorted(shared.LEADS_DIR.glob("*.json"), reverse=True):
        lead = storage.read_encrypted_json(path)
        if isinstance(lead, dict) and lead.get("added_by") == "assistant" and not lead.get("archived") \
                and lead.get("assigned_attorney") == attorney:
            mine.append((path, lead))
    hits = [x for x in mine if x[1]["name"].lower().split() == words] or \
        [x for x in mine if words and set(words) <= set(x[1]["name"].lower().split())]
    if len(hits) != 1:
        raise ToolError(("More than one lead I added matches. Give the full name, or change it in the Incoming Leads tab."
                         if hits else "I can only change leads I added, and none of those has that name."))
    path, lead = hits[0]
    if inp.get("remove"):
        return path, {"archived": True}, f"Take {lead['name']} off Incoming Leads. The record is kept as archived."
    changes = {k: v for k, v in _lead_fields(inp).items() if v != lead.get(k)}
    if not changes:
        raise ToolError("Nothing to change on that lead.")
    if {"name", "phone", "email"} & set(changes) and (there := _already_there(attorney, {**lead, **changes}, but=lead)):
        raise ToolError(f"With that change this would match {there}, who is already in Incoming Leads, so I didn't "
                        "change it. If they're the same person, one of the two can come off the list.")
    return path, changes, f"Change the lead for {lead['name']}: {_lead_details(changes)}."


def _run_edit_lead(attorney, inp):
    path, changes, _ = _prep_edit_lead(attorney, inp)
    lead = {**storage.read_encrypted_json(path), **changes}
    storage.write_encrypted_json(path, lead)
    audit.record("lead_changed", actor=attorney, role="attorney")
    if changes.get("archived"):
        return f"{lead['name']} is off Incoming Leads."
    return f"The lead for {lead['name']} is updated." + (f" {_name_check(attorney, lead['name'])}" if "name" in changes else "")


# ── The attorney's scheduling link ───────────────────────────────────────────

def _prep_link(attorney, inp):
    """(name, email, client username or "", summary). An address on file always wins over one she was given."""
    from blueprints import email_service
    from services import gmail_drafts
    if not email_service.booking_link():
        raise ToolError("No scheduling link is set up in the portal (CAL_BOOKING_URL).")
    given = [k for k in ("client", "lead", "email") if str(inp.get(k) or "").strip()]
    if len(given) != 1:
        raise ToolError("Give one of client, lead or email.")
    username = ""
    if given == ["client"]:
        c = resolve_client(attorney, inp["client"])
        name, address, username = _name(c), c.get("email"), c["username"]
    elif given == ["lead"]:
        words = str(inp["lead"]).lower().split()
        people = {(t._line(p.get("name") or p.get("full_name"), 80), str(p.get("email") or "").strip().lower())
                  for p in t._leads(attorney) + [e.get("fields") or {} for e in t._intakes(attorney)]}
        hits = [p for p in people if p[0].lower().split() == words] or \
            [p for p in people if set(words) <= set(p[0].lower().split())]
        if len(hits) != 1:
            raise ToolError("More than one lead matches. Give the full name or the email address." if hits
                            else "No lead has that name. Give the email address to use.")
        name, address = hits[0]
    else:
        name, address = t._line(inp.get("name"), 80), inp["email"]
    if not str(address or "").strip():
        raise ToolError(f"There's no email address on file for {name}. Give the one to use.")
    try:
        address = gmail_drafts.clean_addresses(str(address))[0]
    except gmail_drafts.DraftError as exc:
        raise ToolError(str(exc)) from None
    return name, address, username, f"Email your scheduling link to {f'{name} at ' if name else ''}{address}."


def _run_link(attorney, inp):
    from blueprints import email_service
    name, address, username, _ = _prep_link(attorney, inp)
    if not email_service.send_scheduling_link_email(name, address):
        raise ToolError("The email service didn't accept it, so the scheduling link was not sent.")
    audit.record("scheduling_link_sent", client=username, actor=attorney, role="attorney")
    return f"Your scheduling link was emailed to {address}. You get a blind copy."


# ── Billing statements ───────────────────────────────────────────────────────

def _prep_statement(attorney, inp):
    c = resolve_client(attorney, inp.get("client"))
    s = billing.billing_summary(c, billing.load_ledger(c["username"]))
    if s["unbilled_amount"] <= 0:
        raise ToolError(f"{_name(c)} has no unbilled time to put on a statement."
                        + (" They're on a flat fee, which isn't billed by statement." if s["flat_fee"] else ""))
    email = str(c.get("email") or "").strip()
    waiting = sum(1 for e in c.get("billing_log") or [] if isinstance(e, dict) and e.get("pending_review"))
    return c, (f"Issue {_name(c)} a statement for ${s['unbilled_amount']:,.2f} ({s['unbilled_hours']:g} hr) and "
               + (f"email the notice to {email}." if "@" in email else "post it in their portal (no email address on file).")
               + (f" Not included: {waiting} automatic time entr{'y' if waiting == 1 else 'ies'} you haven't approved."
                  if waiting else ""))


def _run_statement(attorney, inp):
    c, _ = _prep_statement(attorney, inp)
    username = c["username"]
    statement = billing.issue_statement(username, reason="manual", issued_by=attorney, notify=True)
    if not statement:
        raise ToolError("No unbilled time to bill.")
    audit.record("statement_issued", client=username, actor=attorney, role="attorney",
                 detail=f"{statement['id']} ${statement['amount']:,.2f}")
    billing.send_pending_notices(username)
    return (f"Statement #{statement['number']} issued to {_name(c)} for ${statement['amount']:,.2f}. The email notice is "
            "on its way if they have an address; the Billing tab shows whether it went out.")


# ── Correcting time entries ──────────────────────────────────────────────────

MAX_ENTRIES = 40
MAX_LISTED_TEXT = 40_000


def _entry_ref(index: int, entry: dict) -> str:
    """The entry's place in the log plus a mark of what it says, so an id stops
    working once the entry has changed."""
    fields = json.dumps(billing._entry_fields(entry), sort_keys=True)
    return f"{index}-{hashlib.sha256(fields.encode()).hexdigest()[:8]}"


def _automatic(entry: dict) -> bool:
    """Logged by the portal itself, so its note may quote a client's message or file name."""
    return bool(entry.get("auto") or entry.get("type"))


def _on_statement(entry: dict, index: int, ledger: dict) -> bool:
    return index < ledger["covered_through"] and not billing.is_private(entry)


def get_time_entries(attorney: str, client: str, start_date: str = "", end_date: str = "",
                     include_automatic: bool = False) -> str:
    c = resolve_client(attorney, client)
    start = t._parse_date(start_date, "start_date").isoformat() if start_date else ""
    end = t._parse_date(end_date, "end_date").isoformat() if end_date else "9999"
    ledger = billing.load_ledger(c["username"])
    rows, left_out = [], 0
    for i, e in enumerate(c.get("billing_log") or []):
        if not isinstance(e, dict) or not start <= str(e.get("date") or "") <= end:
            continue
        automatic = _automatic(e)
        if automatic and include_automatic is not True:
            left_out += 1
            continue
        status = ("waiting for approval" if e.get("pending_review") else "on a statement" if _on_statement(e, i, ledger)
                  else "not billed to the client" if billing.is_private(e) else "not on a statement yet")
        rows.append({"entry": _entry_ref(i, e), "date": e.get("date", ""), "hours": e.get("hours", 0),
                     "category": e.get("category") or "", "status": status,
                     "untrusted_note" if automatic else "note": str(e.get("note") or ""),
                     **({"untrusted_internal_note": str(e["internal"])} if e.get("internal") else {})})
    rows.sort(key=lambda r: str(r["date"]), reverse=True)
    # Descriptions are never cut short: an edit replaces the whole text, so a cut one would lose the rest.
    shown, size = [], 0
    for r in rows[:MAX_ENTRIES]:
        size += len(_dump(r))
        if shown and size > MAX_LISTED_TEXT:
            break
        shown.append(r)
    return _dump({"client": _name(c), "count": len(rows), "entries": shown,
                  **({"older_entries_not_shown": len(rows) - len(shown)} if len(rows) > len(shown) else {}),
                  "automatic_entries_left_out": left_out})


def _prep_edit_time(attorney, inp):
    c = resolve_client(attorney, inp.get("client"))
    log = c.get("billing_log") or []
    ref = str(inp.get("entry") or "").strip()
    n = ref.partition("-")[0]
    index = int(n) if re.fullmatch(r"[0-9]{1,6}", n) else len(log)
    if index >= len(log) or not isinstance(log[index], dict) or _entry_ref(index, log[index]) != ref:
        raise ToolError("That isn't an entry on this client's log as it stands now. Look it up again with get_time_entries.")
    entry = log[index]
    changes = {k: inp[k] for k in ("category", "note", "date", "hours") if inp.get(k) is not None}
    if inp.get("internal_note") is not None:
        changes["internal"] = inp["internal_note"]
    old = billing._entry_fields(entry)
    try:
        new = billing._clean_edit(changes, old)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if new == old:
        raise ToolError("Nothing would change: the entry already says that.")
    if new["hours"] != old["hours"] and new["hours"] > t.MAX_HOURS:
        raise ToolError(f"hours must be between 0 and {t.MAX_HOURS:g}.")
    ledger = billing.load_ledger(c["username"])
    billed = _on_statement(entry, index, ledger)
    if billed and (new["date"], new["hours"]) != (old["date"], old["hours"]):
        raise ToolError(billing.ON_STATEMENT)
    labels = {"date": "Date", "hours": "Hours", "category": "Category", "note": "Description",
              "internal": "Internal note (never shown to the client)"}

    def show(k, v):
        return f"{v:g}" if k == "hours" else str(v) or "(blank)"
    lines = [f"- {labels[k]}: {show(k, old[k])} → {show(k, new[k])}" for k in labels if new[k] != old[k]]
    summary = f"Change {_name(c)}'s {old['hours']:g} hr time entry of {old['date'] or 'no date'}:\n" + "\n".join(lines)
    if billed and (new["category"], new["note"]) != (old["category"], old["note"]):
        summary += "\nIt is on a statement, so the client sees the new wording in their portal."
    elif new["hours"] > old["hours"] and not billing.is_private(entry):
        log[index] = {**entry, "hours": new["hours"]}
        if billing.unbilled_amount(c, ledger) >= billing.get_threshold(c.get("assigned_attorney")):
            summary += "\nThis passes the statement threshold, so a statement will be issued and emailed."
    return c, index, old, changes, summary


def _run_edit_time(attorney, inp):
    c, index, old, changes, _ = _prep_edit_time(attorney, inp)
    username = c["username"]
    before = len(billing.load_ledger(username)["statements"])
    try:
        result = billing.edit_entry(username, index, old, changes, attorney)
    except billing.EntryChanged:
        raise ToolError("That entry just changed. Look it up again.") from None
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if result is None:
        raise ToolError("Client not found.")
    audit.record("billing_entry_edited", client=username, actor=attorney, role="attorney",
                 detail=billing.describe_edit(*result) + " (assistant)")
    new, total = result[1], storage.load_client(username)["hours_billed"]
    issued = billing.load_ledger(username)["statements"][before:]
    return (f"Updated {_name(c)}'s time entry. It now reads: {new['date']}, {new['hours']:g} hr, {new['category']}: "
            f"{new['note']} Total hours now {total:g}."
            + (" The internal note is saved under it, for you only." if new["internal"] and new["internal"] != result[0]["internal"] else "")
            + (f" That passed the statement threshold, so statement #{issued[-1]['number']} for "
               f"${issued[-1]['amount']:,.2f} was issued." if issued else ""))


# ── Loose ends ───────────────────────────────────────────────────────────────

def _days_since(stamp, today: date):
    try:
        return (today - date.fromisoformat(str(stamp)[:10])).days
    except ValueError:
        return None


def get_loose_ends(attorney: str, client: str = "") -> str:
    from services import case_tasks, esign
    today = date.today()
    rows = []
    for c in [resolve_client(attorney, client)] if client else t._my_clients(attorney):
        username, item = c["username"], {}
        requests = c.get("esign_requests") or []
        if any(r.get("status") in ("sent", "partly signed") for r in requests):
            requests = esign.refresh(username)
        unsigned = [{"document": r["title"], "days_waiting": _days_since(r.get("sent_at"), today),
                     "waiting_on": [s["name"] for s in r["signers"] if s["status"] != "signed"]}
                    for r in requests if r["status"] in ("sent", "partly signed")]
        unsigned = [u for u in unsigned if client or (u["days_waiting"] or 0) >= UNSIGNED_DAYS]
        if unsigned:
            item["waiting_for_signature"] = unsigned
        signed = [n for cat, n, _ in t._doc_files(c) if cat == "Signed Documents"]
        if c.get("engagement_letter") and not c.get("esignature") \
                and not any(re.search(r"engage|fee|retain", n, re.I) for n in signed):
            item["no_signed_engagement_letter_found"] = True
        ledger = billing.load_ledger(username)
        owed = billing.amount_due(c, ledger)
        if owed > 0 and ledger["statements"]:
            item["statement_balance_due"] = {"amount": owed, "last_statement_days_ago":
                                             _days_since(ledger["statements"][-1].get("issued_at"), today)}
        fee = billing.flat_fee_status(c, ledger)
        if fee and fee["remaining"] > 0:
            item["flat_fee_balance"] = {k: fee[k] for k in ("remaining", "status", "due_date", "overdue")}
        if client:
            item["open_tasks"] = [x.get("text") or x.get("task") for x in case_tasks.list_tasks(username)
                                  if not x.get("done")][:20]
        if item:
            rows.append({"client": _name(c), "username": username, "email": c.get("email", ""), **item})
    return _dump({"clients": rows[:60], "count": len(rows),
                  "note": "Leads to check, not conclusions: a signed letter may be on paper or filed under another "
                          "name, and a payment may not be recorded yet."})


# ── Filing packages ──────────────────────────────────────────────────────────

_FILING_FIELDS = ("court", "county", "case_no", "client_role", "title")


def _prep_filing(attorney, inp):
    from services import filings
    c = resolve_client(attorney, inp.get("client"))
    category, filename, path = t._doc(c, inp.get("document"))
    if path.suffix.lower() not in filings.SOURCE_EXTS:
        raise ToolError("A filing package needs the final document as a PDF. Save the Word draft as a PDF and email or "
                        "upload it, then ask again.")
    data = dict(filings.prefill(c)["fields"])
    data.update({k: inp[k] for k in _FILING_FIELDS if str(inp.get(k) or "").strip()})
    if inp.get("service"):
        data["service"] = inp["service"]
    data["approve_signature"] = inp.get("approve_signature") is True
    try:
        clean = filings.clean_fields(data)
    except filings.FilingError as exc:
        raise ToolError(str(exc)) from None
    serve = "\n".join(f"- {s['name']}, {s['address']} (via {s['method']})" for s in clean["service"])
    signed = (f"with your signature (/s/ {shared.MANAGING_PARTNER['name']}) on the certificate of service"
              if data["approve_signature"] else "with the signature line left blank")
    return c, category, filename, data, (
        f"Prepare a filing package for {_name(c)} from {category}/{filename}, {signed}. {clean['court']}, "
        f"{clean['county']} County, No. {clean['case_no']}, for the {clean['client_role']}. Certificate of service dated "
        f"today, listing:\n{serve}\nThe client can see the package in their portal. Nothing is filed or served; you do both.")


def _run_filing(attorney, inp):
    from services import filings
    c, category, filename, data, _ = _prep_filing(attorney, inp)
    try:
        entry = filings.prepare(c["username"], category, filename, data, attorney)
    except filings.FilingError as exc:
        raise ToolError(str(exc)) from None
    audit.record("filing_prepared", client=c["username"], actor=attorney, role="attorney", detail=entry["package"][:200])
    return (f"Saved as {entry['package']}, which the client can see in their portal. Not filed or served. Before filing: "
            + " ".join(entry["checklist"]))


# ── What assistant_tools adds to its lists ───────────────────────────────────

_ATTACHMENT = {"type": "string", "description": "The attachment's id, as given with the attorney's "
               "email or by list_inbox or read_inbox_message"}

DATA_TOOLS = {
    "read_email_attachment": (read_email_attachment, "Read a file attached to the attorney's email to you, or to mail in the firm's inbox (PDF, Word, "
                              "text, or a photo or scan).", _schema({"attachment": _ATTACHMENT}, ["attachment"])),
    "get_court_reminders": (get_court_reminders, "Whether automatic court date emails to clients are on, and which go "
                            "out in the next 7 days.", _schema({}, [])),
    "get_time_entries": (get_time_entries, "A client's time entries, newest first, each with the entry id that "
                         "edit_time_entry needs, its date, hours, category, note and whether it is on a statement. Time the "
                         "portal logged by itself is left out unless include_automatic is true.",
                         _schema({"client": _CLIENT,
                                  "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                                  "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                                  "include_automatic": {"type": "boolean"}}, ["client"])),
    "get_loose_ends": (get_loose_ends, "What clients still owe the firm: unsigned documents, no signed engagement letter "
                       "found, unpaid balances. For one client (also open tasks) or all.", _schema({"client": _CLIENT}, [])),
}

_LEAD_SCHEMA = {
    "phone": {"type": "string"}, "email": {"type": "string"},
    "case_type": {"type": "string", "enum": list(CASE_TYPES), "description": "Leave out if it isn't clear"},
    "source": {"type": "string", "description": "How they reached the firm, e.g. Google Voice voicemail, Referral from Jane Roe"},
    "notes": {"type": "string", "description": "What they need, court dates, when to call back. Facts given, not guesses."}}

ACTION_TOOLS = {
    "send_scheduling_link": (_prep_link, _run_link, "Send scheduling link",
                             "Email someone the attorney's Google scheduling link so they can pick a time for a phone "
                             "call. It is sent, not drafted, in fixed wording. Give exactly one of client, lead (a name "
                             "in Incoming Leads) or email.",
                             _schema({"client": _CLIENT, "lead": {"type": "string"}, "email": {"type": "string"},
                                      "name": {"type": "string", "description": "Their name, when giving an email"}}, [])),
    "add_lead": (_prep_lead, _run_lead, "Add lead",
                 "Add a potential new client to the portal's Incoming Leads tab, from what the attorney says or from a "
                 "voicemail, text or email he points to. Contacts no one and opens no client file.",
                 _schema({"name": {"type": "string"}, **_LEAD_SCHEMA}, ["name"])),
    "edit_lead": (_prep_edit_lead, _run_edit_lead, "Change lead",
                  "Correct a lead you added with add_lead, or take it off the list (remove). Give only what changes; "
                  "notes replaces all the notes.",
                  _schema({"lead": {"type": "string", "description": "The lead's name as it is now"},
                           "name": {"type": "string", "description": "The corrected name"}, **_LEAD_SCHEMA,
                           "remove": {"type": "boolean"}}, ["lead"])),
    "sign_document": (_prep_sign, _run_sign, "Sign document",
                      "Put the attorney's /s/ signature on a copy of one Word or PDF document he names. Refuses wills, "
                      "trusts, powers of attorney, sworn or notarized papers and court filings.",
                      _schema({"client": _CLIENT, "document": {"type": "string", "description":
                               "Category/filename, or a unique part of the file name"}}, ["client", "document"])),
    "file_email_attachment": (_prep_file_attachment, _run_file_attachment, "File attachment",
                              "Save a file attached to the attorney's email to you, or to mail in the firm's inbox, in a "
                              "client's documents.",
                              _schema({"client": _CLIENT, "attachment": _ATTACHMENT,
                                       "folder": {"type": "string", "enum": list(shared.DOCS_CATEGORIES)},
                                       "title": {"type": "string", "description": "A clear file name, e.g. Notice of "
                                                 "Hearing 2027-01-12. Default: the attachment's own name."}},
                                      ["client", "attachment", "folder"])),
    "set_court_reminders": (_prep_reminders, _run_reminders, "Court reminders",
                            "Turn automatic court date emails to clients on or off: for one client, or for the whole "
                            "firm when client is left out.",
                            _schema({"on": {"type": "boolean"}, "client": _CLIENT}, ["on"])),
    "approve_intake": (_prep_intake, _run_intake, "Approve intake",
                       "Take on someone whose website intake form is waiting (list_leads): opens their client file, "
                       "drafts the engagement letter and emails a portal invitation. Stops if the conflict check finds "
                       "anything.",
                       _schema({"name": {"type": "string", "description": "The person's name as on the intake"}}, ["name"])),
    "edit_time_entry": (_prep_edit_time, _run_edit_time, "Edit time entry",
                        "Correct one time entry already logged: its category, note (the description on the bill), date, "
                        "hours, or internal_note (the attorney's private notes under the entry, never on a bill or shown to "
                        "the client). Give only what changes; note and internal_note each replace the whole text. Time on a statement can only "
                        "have its category and notes changed.",
                        _schema({"client": _CLIENT,
                                 "entry": {"type": "string", "description": "The entry id from get_time_entries"},
                                 "category": {"type": "string", "description": "Meeting, Court Appearance, Research, "
                                              "Drafting, Filing, Phone/Email, Negotiation, Witness/Investigation, Travel, "
                                              "Overhead, Other, or the attorney's own"},
                                 "note": {"type": "string"}, "internal_note": {"type": "string"},
                                 "date": {"type": "string", "description": "YYYY-MM-DD"},
                                 "hours": {"type": "number"}}, ["client", "entry"])),
    "issue_statement": (_prep_statement, _run_statement, "Issue statement",
                        "Bill a client for all their unbilled time: issues the statement and emails them a notice.",
                        _schema({"client": _CLIENT}, ["client"])),
    "prepare_filing": (_prep_filing, _run_filing, "Prepare filing",
                       "Build a court filing package from a final PDF in the client's file: the document plus a "
                       "certificate of service. Details come from the client's file; give only what is missing or "
                       "different. service replaces the whole list of parties served. approve_signature only when the "
                       "attorney says he has read the final version and to sign it.",
                       _schema({"client": _CLIENT, "document": {"type": "string", "description":
                                "Category/filename, or a unique part of the file name"},
                                **{k: {"type": "string"} for k in _FILING_FIELDS},
                                "service": {"type": "array", "items": _schema(
                                    {"name": {"type": "string"}, "role": {"type": "string"},
                                     "address": {"type": "string", "description": "Email or mailing address"},
                                     "method": {"type": "string", "description": "email, U.S. Mail, hand delivery, or "
                                                "the Court's electronic filing system"}}, ["name", "address"])},
                                "approve_signature": {"type": "boolean"}}, ["client", "document"])),
}
