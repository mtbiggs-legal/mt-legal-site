"""services/engagement.py — engagement and non-engagement letters filled from the client file.

The wording is in services/engagement_letters.py and the Word layout in
services/letter_docx.py, so the portal and the assistant print the same letter:

- flat_fee        flat-fee criminal letter (DUI and most misdemeanors), nonrefundable
                  under Tenn. RPC 1.5(f), paid in full or in two payments
- hourly          hourly with a retainer held in trust
- evergreen       ongoing advisory work with an evergreen retainer
- limited         limited scope (RPC 1.2(c)), hourly or flat
- contingency     contingency fee (personal injury), per RPC 1.5(c)
- non_engagement  declining the matter

The attorney can also set his own payment options (`payment_options`), add the
section on commercial AI tools (`ai_use`), and add, extend or replace a section
(`sections`). Text that is too long is refused, never cut short.

A letter is drafted automatically when a client file is opened (create-client
or an approved intake), as a Word document on the letterhead in the
attorney-only Drafts folder. The attorney can change the letter type and the
fee amounts and redraft it from Case Overview, or ask the assistant to. The
text is filled in directly, not written by the AI, so the fee wording never
drifts. A declined intake gets a non-engagement letter built from the intake.
"""

import re
import sys
from datetime import date, datetime

import shared
from services import client_files, storage
from services import engagement_letters as letters

DRAFT_CATEGORY = "Drafts"
BLANK = letters.BLANK
AI_TITLE = letters.AI_TITLE

KINDS = {
    "flat_fee":       "Flat-Fee Engagement Letter (Criminal)",
    "hourly":         "Standard Engagement Letter (Hourly)",
    "evergreen":      "Evergreen Advisory Engagement Letter",
    "limited":        "Limited-Scope Engagement Letter",
    "contingency":    "Contingency Fee Engagement Letter (Personal Injury)",
    "non_engagement": "Non-Engagement Letter",
}
# Fee terms a letter can carry. Amounts are dollars ("3000", "$3,000.00").
AMOUNT_TERMS = ("flat_full", "flat_split_total", "flat_first", "flat_second", "hourly_rate", "retainer")
TEXT_TERMS = ("matter", "second_due", "included", "scope", "excluded", "address", "conflicts")
# Contingency percentages of the gross recovery, by stage.
PERCENT_TERMS = ("pct_pre_suit", "pct_suit", "pct_appeal")
MAX_PERCENT = 50
MAX_TEXT = 600
MAX_LONG = {"scope": 3000, "excluded": 3000}
MAX_OPTIONS, MAX_OPTION = 6, 500
MAX_SECTIONS, MAX_HEADING, MAX_SECTION = 10, 80, 5000
OPTION_KINDS = ("flat_fee", "limited")      # letters whose fee can be split into payment options
SECTION_MODES = ("add", "replace")
MAX_AMOUNT = 1_000_000


class LetterError(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def money(value) -> str:
    """'3000' -> '$3,000'; '1750.5' -> '$1,750.50'; blank -> the blank line."""
    s = str(value or "").strip().replace("$", "").replace(",", "")
    if not s:
        return BLANK
    n = float(s)
    return f"${n:,.2f}" if n != int(n) else f"${int(n):,}"


# Lines that would sign, close or restart the letter.
_LETTER_LINE = re.compile(r"(?i)/s/|_{7,}|accepted and agreed|sincerely\b|client acknowledgment|dear\s|re:")
MAX_ADDRESS_LINES = 4


def _breaks_letter(text: str) -> bool:
    """Whether any line, as the letter will print it, is one of those."""
    return any(_LETTER_LINE.match(re.sub(r"^[\s•*\-]+", "", l)) for l in letters._plain(text).splitlines())


def clean_terms(raw) -> dict:
    """Validated fee terms (amounts as plain numbers, text trimmed). Raises LetterError."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k in AMOUNT_TERMS:
        s = str(raw.get(k) or "").strip().replace("$", "").replace(",", "")
        if not s:
            continue
        if not re.fullmatch(r"\d{1,7}(\.\d{1,2})?", s) or not 0 < float(s) <= MAX_AMOUNT:
            raise LetterError(f"{k.replace('_', ' ')} must be a dollar amount.")
        out[k] = s
    for k in PERCENT_TERMS:
        s = str(raw.get(k) or "").strip().replace("%", "").replace("⅓", ".33").strip()
        if not s:
            continue
        if not re.fullmatch(r"\d{1,2}(\.\d{1,2})?", s) or not 0 < float(s) <= MAX_PERCENT:
            raise LetterError(f"{k.replace('pct_', '').replace('_', ' ')} percentage must be a number "
                              f"from 1 to {MAX_PERCENT}.")
        out[k] = s
    for k in TEXT_TERMS:
        s, most = " ".join(str(raw.get(k) or "").split()), MAX_LONG.get(k, MAX_TEXT)
        if len(s) > most:
            raise LetterError(f"{k.replace('_', ' ')} is {len(s):,} characters; the most it can hold is {most:,}. "
                              "Payment options and new sections have their own fields.")
        if s:
            out[k] = s
    address = [a.strip() for a in out.get("address", "").split(";") if a.strip()]
    if len(address) > MAX_ADDRESS_LINES or any(len(a) > 100 or _breaks_letter(a) for a in address):
        raise LetterError(f"address must be a mailing address of at most {MAX_ADDRESS_LINES} short lines, separated by semicolons.")
    if any(_breaks_letter(re.sub(r"(?i)^\s*and\s+", "", s)) for s in out.get("scope", "").split(";")):
        raise LetterError("scope can't hold a signature line.")
    options = _clean_options(raw.get("payment_options"))
    if options:
        out["payment_options"] = options
    if raw.get("ai_use") is True:
        out["ai_use"] = True
    sections = _clean_sections(raw.get("sections"))
    if sections:
        out["sections"] = sections
    return out


def _clean_options(raw) -> list:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise LetterError("payment options must be a list, one per option.")
    out = []
    for o in raw:
        # The letter adds the line to initial and the number.
        s = re.sub(r"(?i)^[_\s]*(?:option\s+\w{1,2}\s*[:.,)-]|\d{1,2}[.)])?\s*", "", " ".join(str(o or "").split()))
        if len(s) > MAX_OPTION:
            raise LetterError(f"Keep each payment option under {MAX_OPTION} characters.")
        if s:
            out.append(s)
    if len(out) == 1:
        raise LetterError("Give at least two payment options, or just the fee.")
    if len(out) > MAX_OPTIONS:
        raise LetterError(f"A letter can offer at most {MAX_OPTIONS} payment options.")
    return out


def _clean_sections(raw) -> list:
    from services.docx_writer import _is_heading
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or not all(isinstance(s, dict) for s in raw):
        raise LetterError("sections must be a list, each with a heading and text.")
    out = {}
    for s in raw:
        heading = " ".join(str(s.get("heading") or "").replace("**", "").split()).strip(" .:;,")
        if heading.isupper() and len(heading) > 4:
            heading = heading.capitalize()
        key = heading.lower()
        lines = [" ".join(l.split()) for l in str(s.get("text") or "").splitlines()]
        text = "\n".join(l for l in lines if l)
        mode = str(s.get("mode") or "add")
        if not text:
            out.pop(key, None)                   # an empty section is taken out
            continue
        if len(heading) > MAX_HEADING or not _is_heading(heading.upper()):
            raise LetterError(f"Give each section a plain heading of at most {MAX_HEADING} characters, with no number.")
        if len(text) > MAX_SECTION:
            raise LetterError(f"Keep each section under {MAX_SECTION:,} characters.")
        if mode not in SECTION_MODES:
            raise LetterError("A section's mode must be add or replace.")
        if _breaks_letter(text):
            raise LetterError("A section can't hold a signature line.")
        out[key] = {"heading": heading, "text": text, "mode": mode}
    if len(out) > MAX_SECTIONS:
        raise LetterError(f"A letter can have at most {MAX_SECTIONS} added or changed sections.")
    return list(out.values())


def percent(value) -> str:
    """'33.33' -> '33⅓%'; '40' -> '40%'; blank -> the blank line."""
    s = str(value or "").strip()
    if not s:
        return BLANK + "%"
    n = float(s)
    if abs(n - 100 / 3) < 0.01:
        return "33⅓%"
    return f"{n:g}%"


def default_kind(client: dict) -> str:
    case_type = str(client.get("case_type") or "")
    if case_type.startswith("Criminal"):
        return "flat_fee"
    if case_type.startswith("Personal Injury"):
        return "contingency"
    return "hourly"


def default_terms(client: dict, kind: str) -> dict:
    """Amounts to start from: the client's flat fee if one is set, else the firm rate."""
    terms = {}
    fee = client.get("flat_fee") if isinstance(client.get("flat_fee"), dict) else {}
    if kind in ("flat_fee", "limited") and fee.get("amount"):
        terms["flat_full"] = str(fee["amount"])
    if kind in ("hourly", "evergreen", "limited"):
        rate = float(shared.HOURLY_RATE)
        terms["hourly_rate"] = str(int(rate)) if rate == int(rate) else f"{rate:.2f}"
    if kind == "contingency":
        terms.update(pct_pre_suit="33.33", pct_suit="40")
    return terms


# ── Letter text ──────────────────────────────────────────────────────────────

def _ctx(client: dict, terms: dict) -> dict:
    c = client or {}
    court = str(c.get("court") or "").strip()
    county = re.sub(r"(?i)\s+county$", "", str(c.get("county") or "").strip())
    case_type = str(c.get("case_type") or "").strip()
    matter = (terms.get("matter") or str(c.get("matter") or "").strip()
              or (f"your {case_type} matter" if case_type else ""))
    return {
        "date": f"{date.today():%B} {date.today().day}, {date.today().year}",
        "name": str(c.get("client_name") or "").strip() or "[Client name]",
        "first": _first_name(str(c.get("client_name") or "")) or "[Client name]",
        "address": [a.strip() for a in (terms.get("address") or "").split(";") if a.strip()]
                   or [str(c.get("email") or "").strip() or "[Client's address]"],
        "conflicts": str(terms.get("conflicts") or "").rstrip(" ."),
        "checked": bool(c.get("conflict_checks")),
        "excluded": terms.get("excluded") or "",
        "charges": str(c.get("charges") or "").strip() or "[charge(s)]",
        "court": court or (f"{county} County [General Sessions / Criminal / Circuit] Court" if county
                           else "[County] County [General Sessions / Criminal / Circuit] Court"),
        "case_no": str(c.get("case_no") or "").strip() or "[Case/Warrant No.]",
        "matter": _in_sentence(matter.rstrip(".")) or "[describe the matter]",
        "re_matter": _re_matter(matter.rstrip(".")) or "[Matter]",
        **{k: money(terms.get(k)) for k in AMOUNT_TERMS},
        **{k: percent(terms.get(k)) for k in PERCENT_TERMS},
        "has_appeal_pct": bool(terms.get("pct_appeal")),
        "second_due": terms.get("second_due") or "[date] or before the [first court setting], whichever comes first",
        "included": terms.get("included") or "",
        "scope": str(terms.get("scope") or "").rstrip(" .") or "[describe the specific tasks]",
        "options": terms.get("payment_options") or [],
    }


def _first_name(name: str) -> str:
    """"Jane Q. Smith" -> "Jane", as the letter greets a person; a business or a title keeps the whole name."""
    words = name.split()
    person = 2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_][\w.'’-]*,?", w) for w in words) \
        and not re.search(r"(?i)\b(?:llc|inc|corp|co|company|lp|llp|pllc|trust|estate|dao|foundation|church|bank|group|"
                          r"partners|holdings|services|ventures|labs|association|and|the|mr|mrs|ms|dr|hon|rev)\b", name)
    return words[0] if person and len(words[0].rstrip(".")) > 1 else " ".join(words)


def _re_matter(matter: str) -> str:
    """"your Criminal Defense matter" -> "Criminal Defense matter" for the Re: line."""
    m = re.sub(r"(?i)^your\s+", "", matter or "").strip()
    return m[:1].upper() + m[1:]


def _in_sentence(matter: str) -> str:
    """"Defense of two actions" -> "defense of two actions" inside a sentence; names keep their capital."""
    return re.sub(r"^(Your|The|Defense|Representation|Review|Preparation|Negotiation|Drafting|Advice)\b",
                  lambda m: m[1].lower(), matter or "")


def letter_text(kind: str, client: dict, terms: dict | None = None) -> str:
    """The letter as text, one paragraph per line, in the form services/letter_docx.py lays out."""
    from services.letter_docx import ACKNOWLEDGMENT, DATE_LINE, SIGN_LINE
    letter, x = _letter(kind, client, terms), _ctx(client, terms or {})
    lines = [x["date"], x["name"], *x["address"], f"Re: {letter['re']}", f"Dear {x['first']}:", letter["intro"]]
    marks = {"p": "", "b": "• ", "o": "____ ", "i": "Client's initials: ________  "}
    for number, title, blocks in letter["sections"]:
        head = f"**{number}. {title}.**" if number else f"**{title}.**"
        if not blocks or blocks[0][0] != "p":
            lines.append(head)
        else:
            lines.append(f"{head} {blocks[0][1]}")
            blocks = blocks[1:]
        lines += [marks[k] + t for k, t in blocks]
    # Checked as it will print, whichever field a line came from.
    if any(_breaks_letter(l) for l in lines[lines.index(letter["intro"]) + 1:]):
        raise LetterError("The wording can't hold a signature, greeting or closing line. The letter adds its own.")
    lines += ["Sincerely,", SIGN_LINE, f"{shared.MANAGING_PARTNER['name']}, Attorney at Law", shared.FIRM_NAME,
              f"Email: {shared.ATTORNEY_EMAIL}"]
    if letter["accept"]:
        lines += [ACKNOWLEDGMENT, "I have read this letter, had the chance to ask questions, and agree to its terms, "
                  f"{letter['accept']}.", DATE_LINE, x["name"]]
    return "\n".join(lines)


def _letter(kind: str, client: dict, terms: dict | None) -> dict:
    if kind not in KINDS:
        raise LetterError("Unknown letter type.")
    terms = terms or {}
    if terms.get("payment_options") and kind not in OPTION_KINDS:
        raise LetterError("Payment options go in a flat-fee or limited-scope letter.")
    return letters.build(kind, _ctx(client, terms), bool(terms.get("ai_use")), terms.get("sections") or [])


def headings(kind: str, client: dict, terms: dict | None = None) -> list:
    """The letter's section titles, in order."""
    return [title for _, title, _ in _letter(kind, client, terms)["sections"]]


def section_title(titles: list, heading: str) -> str:
    """The title among `titles` that `heading` means ("Fees" is "The fee"), or ""."""
    return next((t for t in titles if letters.same_title(t, heading)), "")


def letter_docx(kind: str, client: dict, terms: dict | None = None) -> bytes:
    from services import letter_docx as layout
    label = "Non-engagement letter" if kind == "non_engagement" else "Engagement letter"
    return layout.text_to_docx(KINDS[kind], letter_text(kind, client, terms), shared.MANAGING_PARTNER["display"], label)


# ── Drafts in the client file ────────────────────────────────────────────────

def draft(username: str, kind: str | None = None, terms=None, by: str = "") -> dict:
    """Draft (or redraft) the client's letter into Drafts. Returns the saved
    client's letter record. Raises LetterError."""
    client = storage.load_client(username)
    if not client:
        raise LetterError("Client not found.")
    kind = kind or default_kind(client)
    if kind not in KINDS:
        raise LetterError("Unknown letter type.")
    terms = clean_terms(terms) if terms is not None else default_terms(client, kind)
    data = letter_docx(kind, client, terms)
    folder = storage._client_docs_dir(username, DRAFT_CATEGORY)
    stem = "DRAFT_" + re.sub(r"[^A-Za-z0-9]+", "_", KINDS[kind]).strip("_") + f"_{date.today():%Y%m%d}"
    dest, n = folder / f"{stem}.docx", 2
    while dest.exists():
        dest, n = folder / f"{stem}_{n}.docx", n + 1
    client_files.write_path(dest, data)
    old = client.get("engagement_letter") if isinstance(client.get("engagement_letter"), dict) else {}
    record = {"kind": kind, "title": KINDS[kind], "terms": terms, "category": DRAFT_CATEGORY,
              "filename": dest.name, "at": _now(), "by": by or "auto"}

    def save(c):
        c["engagement_letter"] = record
        c.setdefault("activity_log", []).append({
            "timestamp": _now(), "action_type": "document_generated",
            "description": f"{KINDS[kind]} {'redrafted' if old else 'drafted'}: {DRAFT_CATEGORY}/{dest.name}"})
    storage.update_client_atomic(username, save)
    # The previous draft of this letter is replaced, so Drafts holds one copy.
    prev = old.get("filename")
    if prev and prev != dest.name and old.get("category") == DRAFT_CATEGORY:
        try:
            client_files.delete(folder / prev, "Replaced by a new draft")
        except OSError:
            pass
    return record


def auto_draft(username: str) -> None:
    """Draft the engagement letter for a newly opened client file (never raises)."""
    try:
        client = storage.load_client(username)
        if client and not client.get("engagement_letter"):
            draft(username)
    except Exception as exc:
        print(f"[engagement] auto draft failed for {username}: {exc!r}", file=sys.stderr)


def view(client: dict) -> dict:
    """The letter card for Case Overview: the current draft and the fee terms
    to edit, with defaults for a client that has none yet."""
    rec = client.get("engagement_letter") if isinstance(client.get("engagement_letter"), dict) else {}
    kind = rec.get("kind") or default_kind(client)
    return {"draft": rec or None, "kind": kind, "terms": rec.get("terms") or default_terms(client, kind),
            "defaults": {k: default_terms(client, k) for k in KINDS},
            "kinds": [{"key": k, "label": v} for k, v in KINDS.items()]}


def intake_client(fields: dict) -> dict:
    """A client-shaped dict from intake fields, for a declined intake's letter."""
    f = fields or {}
    return {"client_name": f.get("full_name", ""), "email": f.get("email", ""),
            "case_type": f.get("case_type", ""), "court": f.get("court_name", ""),
            "county": f.get("county", ""), "case_no": f.get("case_no", ""),
            "matter": f"your {f['case_type']} matter" if f.get("case_type") else "your legal matter"}
