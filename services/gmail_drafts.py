"""services/gmail_drafts.py — email drafts in the firm's Gmail, for the attorney to send.

When the attorney approves a draft_email card in the portal assistant, the
message is saved as a Gmail draft, addressed and ready. The attorney reviews it
in Gmail and presses Send there. This module can only create drafts: it has no
send, delete or modify call (tests/test_assistant_actions.py checks that), so
nothing the assistant writes reaches anyone without the attorney sending it.
"""

import base64
import re
from email.message import EmailMessage

from services import gmail

MAX_RECIPIENTS = 10
MAX_BODY = 20_000
# One plain address: no display name, no ?cc= or extra recipients folded in.
_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class DraftError(ValueError):
    pass


def clean_addresses(value) -> list:
    items = value if isinstance(value, list) else [value] if value else []
    out = []
    for a in items:
        a = str(a or "").strip()
        if not _EMAIL.match(a):
            raise DraftError(f"Not a plain email address: {a[:80]!r}.")
        if a.lower() not in (x.lower() for x in out):
            out.append(a)
    if len(out) > MAX_RECIPIENTS:
        raise DraftError(f"At most {MAX_RECIPIENTS} recipients.")
    return out


def clean_subject(value) -> str:
    s = " ".join(str(value or "").split())            # no line breaks: no header injection
    if not s:
        raise DraftError("The email needs a subject.")
    return s[:200]


def clean_body(value) -> str:
    b = str(value or "").replace("\r\n", "\n").strip()
    if not b:
        raise DraftError("The email needs a message.")
    if len(b) > MAX_BODY:
        raise DraftError("That message is too long.")
    return b


def create_draft(to: list, subject: str, body: str, cc: list | None = None) -> str:
    """Save a draft in the firm mailbox. Returns the draft id."""
    service = gmail.get_service()
    msg = EmailMessage()
    msg["To"] = ", ".join(clean_addresses(to))
    if cc:
        msg["Cc"] = ", ".join(clean_addresses(cc))
    msg["From"] = gmail.account_email(service)
    msg["Subject"] = clean_subject(subject)
    msg.set_content(clean_body(body))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    draft = service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
    return draft.get("id", "")
