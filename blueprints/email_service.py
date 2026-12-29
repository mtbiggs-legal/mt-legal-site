"""blueprints/email_service.py — Transactional email via SendGrid.

Sends auto-reply emails when:
  - A prospect submits a lead capture form  (/capture/lead)
  - A client completes the full intake form (/intake/submit)

Required .env variables:
    SENDGRID_API_KEY  — your SendGrid API key (starts with SG.)
    FROM_EMAIL        — verified sender address (e.g. endo.legalbot@gmail.com)
    FIRM_EMAIL        — firm notification address (gets a copy of every lead/intake)
    CAL_BOOKING_URL   — your Cal.com booking link
    FIRM_PHONE        — office phone number shown in emails
"""

import os
import re
import logging
from urllib.parse import quote
from datetime import datetime
from html import escape

log = logging.getLogger(__name__)

# ── Config helpers (read at call time so .env changes take effect on restart) ──

def _cfg(key, default=""):
    return os.getenv(key, default)

def _api_key():       return _cfg("SENDGRID_API_KEY")
def _from_email():    return _cfg("FROM_EMAIL", "endo.legalbot@gmail.com")
def _from_name():     return _cfg("FROM_NAME",  "MT Legal")
def _cal_url():       return _cfg("CAL_BOOKING_URL", "https://cal.com/mt-legal/consultation")
def _firm_phone():    return _cfg("FIRM_PHONE", "(615) 000-0000")
def _firm_website():  return _cfg("FIRM_WEBSITE", "https://mt-legal.com")
def _firm_email():    return _cfg("FIRM_EMAIL", _from_email())  # defaults to FROM_EMAIL

# Attorney display names for personalisation
class _AttorneyDisplay:
    """Display names from the attorney registry in shared.py (read at call time)."""
    def get(self, username, default=""):
        import shared
        return (shared.ATTORNEYS.get(username) or {}).get("display", default)


ATTORNEY_DISPLAY = _AttorneyDisplay()

# Practice area → short phrase used inside the email body
PRACTICE_BLURB = {
    "Criminal Defense":           "criminal defense",
    "Criminal Defense — DUI":                 "DUI defense",
    "Criminal Defense — Drug Possession":     "drug possession defense",
    "Criminal Defense — Probation Violation": "probation violation defense",
    "Criminal Defense — Domestic Violence":   "domestic violence defense",
    "Order of Protection":        "orders of protection",
    "DeFi / Crypto Law":          "DeFi and cryptocurrency law",
    "Crypto LLC Formation":       "crypto LLC formation",
    "Real World Assets Tokenization": "real-world asset tokenization",
    "AI / Technology Law":        "AI and technology law",
    "Stablecoins / Agentic Payments": "stablecoins and agentic commerce",
    "Civil Rights":               "civil rights",
    "Civil Litigation":           "civil litigation",
    "Family Law — Divorce":       "family law / divorce",
    "Family Law — Child Custody": "family law / child custody",
    "Personal Injury":            "personal injury",
    "Employment Law":             "employment law",
    "Real Estate":                "real estate law",
    "Contract Dispute":           "contract disputes",
    "Estate Planning":            "estate planning",
}


# ── Core send helper ──────────────────────────────────────────────────────────

def _send(to_email: str, to_name: str, subject: str, html_body: str, text_body: str,
          cc_firm: bool = False, reply_to: str = "") -> bool:
    """Send one email via SendGrid. Returns True on success, False on failure.
    If cc_firm=True, also sends a notification copy to FIRM_EMAIL.
    """
    api_key = _api_key()
    if not api_key:
        log.warning("SENDGRID_API_KEY not set — email not sent to %s", to_email)
        return False
    if not to_email or "@" not in to_email:
        log.warning("Invalid recipient email: %s", to_email)
        return False

    from_addr  = _from_email()
    from_name  = _from_name()
    firm_email = _firm_email()

    try:
        import sendgrid
        from sendgrid.helpers.mail import Mail, Email, To, Content

        sg = sendgrid.SendGridAPIClient(api_key=api_key)
        sg.client.timeout = 20      # never hold a server thread waiting on SendGrid

        message = Mail(
            from_email         = Email(from_addr, from_name),
            to_emails          = To(to_email, to_name),
            subject            = subject,
            plain_text_content = Content("text/plain", text_body),
            html_content       = Content("text/html",  html_body),
        )

        if reply_to and "@" in reply_to:
            from sendgrid.helpers.mail import ReplyTo
            message.reply_to = ReplyTo(reply_to)

        # BCC the firm on every outgoing email so nothing gets missed
        if cc_firm and firm_email and firm_email != to_email:
            message.add_bcc(Email(firm_email, from_name))

        response = sg.client.mail.send.post(request_body=message.get())
        if response.status_code in (200, 201, 202):
            log.info("Email sent to %s (status %s)", to_email, response.status_code)
            return True
        else:
            log.error("SendGrid returned %s for %s: %s",
                      response.status_code, to_email, response.body)
            return False
    except Exception as exc:
        log.error("Email send failed for %s: %s", to_email, exc)
        return False


def _send_firm_alert(subject: str, html_body: str, text_body: str, reply_to: str = "") -> None:
    """Send a standalone alert directly to the firm inbox (no client CC)."""
    firm_email = _firm_email()
    if firm_email:
        _send(firm_email, _from_name(), subject, html_body, text_body, cc_firm=False, reply_to=reply_to)


# What the firm alert lists while the portal is off, in this order.
_INTAKE_DETAIL_ROWS = (
    ("full_name", "Name"), ("phone", "Phone"), ("email", "Email"), ("case_type", "Case type"),
    ("court_date_1", "Court date"), ("arrest_date", "Arrest date"), ("court_name", "Court"),
    ("county", "County"), ("case_no", "Case no."), ("opposing_party", "Opposing party"),
    ("dob", "Date of birth"), ("referral_source", "Referral source"),
)


_PLAIN_EMAIL = re.compile(r"^[^@\s?&,;<>\"'()]+@[^@\s?&,;<>\"'()]+\.[^@\s?&,;<>\"'()]+$")


def _plain_email(value) -> str:
    """The address if it is one plain addr-spec (no ?cc=, extra recipients or
    display name), else "". Used before a typed address becomes a mailto
    link or a Reply-To."""
    value = str(value or "").strip()
    return value if len(value) <= 254 and _PLAIN_EMAIL.match(value) else ""


def _intake_details(fields: dict) -> tuple:
    """(html, text) listing everything the person typed. Every value is
    escaped: it came from a stranger on the public form."""
    rows_html, rows_text = [], []
    for key, label in _INTAKE_DETAIL_ROWS:
        value = str(fields.get(key) or "").strip()
        if not value:
            continue
        shown = escape(value)
        if key == "phone":
            digits = "".join(ch for ch in value if ch.isdigit() or ch == "+")
            shown = f'<a href="tel:{escape(digits)}">{shown}</a>' if digits else shown
        elif key == "email" and _plain_email(value):
            shown = f'<a href="mailto:{escape(quote(value, safe="@"))}">{shown}</a>'
        rows_html.append(f"<tr><td style='padding:4px 12px 4px 0;color:#666;white-space:nowrap;"
                         f"vertical-align:top'>{escape(label)}</td><td style='padding:4px 0'>{shown}</td></tr>")
        rows_text.append(f"{label}: {value}")
    story = str(fields.get("matter_description") or "").strip()
    html = ("<table style='border-collapse:collapse;font-size:14px;margin:8px 0 16px'>"
            + "".join(rows_html) + "</table>"
            + "<p style='margin:0 0 4px;color:#666'>What they wrote:</p>"
            + "<div style='white-space:pre-wrap;background:#f6f7fb;border-left:3px solid #c9a961;"
              f"padding:10px 14px;font-size:14px'>{escape(story) or '(nothing)'}</div>")
    text = "\n".join(rows_text) + "\n\nWhat they wrote:\n" + (story or "(nothing)")
    return html, text


# ── Email template ─────────────────────────────────────────────────────────────

def _html_wrapper(content_html: str) -> str:
    """Wrap content in the firm's branded email shell."""
    year     = datetime.now().year
    website  = _firm_website()
    phone    = _firm_phone()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>MT Legal</title>
  <style>
    body {{ margin:0; padding:0; background:#f4f6fa; font-family:Arial,sans-serif; color:#333; }}
    .wrap {{ max-width:600px; margin:32px auto; background:#fff;
             border-radius:8px; overflow:hidden;
             box-shadow:0 2px 12px rgba(0,0,0,.08); }}
    .hdr  {{ background:#1a2d5a; padding:28px 36px; text-align:center; }}
    .hdr-firm {{ color:#c9a84c; font-family:Georgia,serif;
                 font-size:20px; font-weight:bold; letter-spacing:.03em; margin:0; }}
    .hdr-tag  {{ color:#aab6cc; font-size:12px; margin-top:6px; }}
    .gold-bar {{ height:4px; background:#c9a84c; }}
    .body {{ padding:32px 36px; }}
    .body p {{ line-height:1.7; margin:0 0 16px; font-size:15px; }}
    .body .greeting {{ font-size:17px; font-weight:bold; color:#1a2d5a; margin-bottom:12px; }}
    .cta  {{ text-align:center; margin:28px 0; }}
    .cta a {{ display:inline-block; background:#1a2d5a; color:#c9a84c !important;
              padding:14px 32px; border-radius:5px; text-decoration:none;
              font-weight:bold; font-size:15px; letter-spacing:.02em; }}
    .divider {{ border:none; border-top:1px solid #e8eaf0; margin:20px 0; }}
    .detail-box {{ background:#f7f8fc; border-left:4px solid #1a2d5a;
                   border-radius:0 4px 4px 0; padding:14px 18px; margin:20px 0; }}
    .detail-box p {{ margin:4px 0; font-size:14px; color:#444; }}
    .detail-box .label {{ font-weight:bold; color:#1a2d5a; min-width:130px;
                          display:inline-block; }}
    .atty-sig {{ font-style:italic; color:#555; font-size:14px; }}
    .ftr  {{ background:#f0f2f8; padding:18px 36px; text-align:center;
             font-size:12px; color:#888; line-height:1.7; border-top:1px solid #e0e3ec; }}
    .ftr a {{ color:#1a2d5a; text-decoration:none; }}
    @media (max-width:600px) {{
      .body, .ftr {{ padding:20px 18px; }}
      .hdr {{ padding:20px 18px; }}
      .hdr-firm {{ font-size:16px; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hdr">
      <p class="hdr-firm">MT LEGAL</p>
      <p class="hdr-tag">Nashville, Tennessee &bull; AI &amp; Blockchain &bull; Tokenization &bull; Estate Planning &bull; Litigation</p>
    </div>
    <div class="gold-bar"></div>
    <div class="body">
      {content_html}
    </div>
    <div class="ftr">
      &copy; {year} MT Legal &bull; Nashville, TN<br>
      <a href="{website}">{website}</a> &bull; {phone}<br>
      <em style="font-size:11px;color:#aaa;">
        This email is for general informational purposes only and does not constitute legal advice
        or create an attorney-client relationship.
      </em>
    </div>
  </div>
</body>
</html>"""


# ── Lead capture email ─────────────────────────────────────────────────────────

def send_lead_email(name: str, email: str, case_type: str, assigned_attorney: str) -> bool:
    """Fires when someone submits the quick lead / contact form."""
    if not email:
        return False

    first_name   = name.strip().split()[0] if name.strip() else "there"
    atty_display = ATTORNEY_DISPLAY.get(assigned_attorney, "our team")
    practice     = PRACTICE_BLURB.get(case_type, "your legal matter")
    cal_url      = _cal_url()
    phone        = _firm_phone()

    content_html = f"""
      <p class="greeting">Hi {escape(first_name)},</p>
      <p>
        Thank you for reaching out to MT Legal. We've received your inquiry regarding
        <strong>{practice}</strong> and will be in touch shortly.
      </p>
      <p>
        The fastest way to get started is to book your free 30-minute phone
        consultation directly on our calendar.
      </p>
      <div class="cta">
        <a href="{cal_url}">Book Your Free Consultation &rarr;</a>
      </div>
      <hr class="divider">
      <p>
        Your inquiry has been assigned to <strong>{atty_display}</strong>.
        If your situation is urgent — upcoming court date, recent arrest, or
        an approaching deadline — please call us directly at
        <strong>{phone}</strong>.
      </p>
      <p class="atty-sig">
        Warm regards,<br>
        <strong>{atty_display}</strong><br>
        MT Legal
      </p>
    """

    text_body = (
        f"Hi {first_name},\n\n"
        f"Thank you for reaching out about your {practice} matter.\n\n"
        f"Book your free 30-minute phone consultation: {cal_url}\n\n"
        f"Assigned attorney: {atty_display}\n"
        f"Urgent matters: {phone}\n\n"
        f"Warm regards,\n{atty_display}\nMT Legal"
    )

    ok = _send(
        to_email  = email,
        to_name   = name,
        subject   = "We received your inquiry — MT Legal",
        html_body = _html_wrapper(content_html),
        text_body = text_body,
        cc_firm   = True,   # BCC the firm on every lead
    )

    # Also fire a firm-side alert
    firm_html = _html_wrapper(f"""
      <p class="greeting">&#128276; New Lead Received</p>
      <div class="detail-box">
        <p><span class="label">Name:</span> {escape(name)}</p>
        <p><span class="label">Email:</span> {escape(email)}</p>
        <p><span class="label">Case Type:</span> {escape(case_type)}</p>
        <p><span class="label">Assigned To:</span> {atty_display}</p>
      </div>
      <p>Log in to the attorney portal to view and follow up on this lead.</p>
    """)
    _send_firm_alert(
        subject   = f"[NEW LEAD] {name} — {case_type}",
        html_body = firm_html,
        text_body = f"New lead: {name} | {email} | {case_type} | Assigned: {atty_display}",
    )

    return ok


# ── Intake acknowledgement email ───────────────────────────────────────────────

def _urgent_blocks(urgent_dates: list):
    if not urgent_dates:
        return "", ""
    items = "".join(
        f"<p><span style='color:#c62828;font-weight:bold;'>&#9888;</span> "
        f"<strong>{escape(str(d['label']))}:</strong> {escape(str(d['date']))} "
        f"&mdash; <em>{int(d['days_away'])} day(s) away</em></p>"
        for d in urgent_dates)
    html = f"""
          <div style="background:#fff5f5;border:1px solid #e53935;border-radius:4px;
                      padding:14px 18px;margin:16px 0;">
            <p style="color:#c62828;font-weight:bold;margin:0 0 8px;">&#9888; Urgent Deadlines</p>
            {items}
            <p style="margin:8px 0 0;font-size:13px;color:#b71c1c;">
              Please call us right away so we can review these dates.
            </p>
          </div>"""
    lines = [f"  {d['label']}: {d['date']} ({d['days_away']} day(s) away)" for d in urgent_dates]
    text = "\nURGENT DEADLINES:\n" + "\n".join(lines) + "\nPlease call us right away.\n"
    return html, text


def send_intake_email(name: str, email: str, case_type: str, assigned_attorney: str,
                      urgent_dates: list, fields: dict | None = None, **_ignored) -> bool:
    """Acknowledge a submitted intake form. It contains no account details:
    the attorney reviews the intake first and, if the firm takes the matter,
    the client gets a separate invitation to the portal."""
    if not email:
        return False
    first        = name.strip().split()[0] if name.strip() else "there"
    atty_plain   = ATTORNEY_DISPLAY.get(assigned_attorney, "our team")
    atty_display = escape(atty_plain)
    practice     = escape(PRACTICE_BLURB.get(case_type, "your legal matter"))
    phone        = escape(_firm_phone())
    urgent_html, urgent_text = _urgent_blocks(urgent_dates)

    content_html = f"""
      <p class="greeting">Hi {escape(first)},</p>
      <p>
        We received your intake form. <strong>{atty_display}</strong> will review your
        <strong>{practice}</strong> matter and contact you. Sending this form does not by
        itself make us your lawyers; we will confirm in writing if we take your matter.
      </p>
      {urgent_html}
      <div class="cta">
        <a href="{escape(_cal_url())}">Schedule Your Free 30-Minute Call &rarr;</a>
      </div>
      <hr class="divider">
      <p>Urgent? Call us at <strong>{phone}</strong> rather than waiting for a callback.</p>
      <p class="atty-sig">&mdash; {atty_display}<br>MT Legal</p>
    """
    text_body = (
        f"Hi {first},\n\n"
        f"We received your intake form. {atty_plain} will review it and contact you. "
        "Sending this form does not by itself make us your lawyers.\n"
        + urgent_text
        + f"\nSchedule your free 30-minute phone consultation: {_cal_url()}\nUrgent? Call {_firm_phone()}.\n"
    )
    ok = _send(
        to_email  = email,
        to_name   = name,
        subject   = "We received your intake — MT Legal",
        html_body = _html_wrapper(content_html),
        text_body = text_body,
    )

    _send_intake_alert(name, email, case_type, urgent_dates, fields or {})
    return ok


def _send_intake_alert(name, email, case_type, urgent_dates, fields) -> None:
    """The firm's new-intake alert. Once the portal is live it says only
    enough to know to open Incoming Leads, so the details stay in the
    encrypted queue. While the portal is off (PUBLIC_SITE_ONLY) there is no
    other way to read an intake, so the alert carries everything the person
    typed, and Reply goes to them."""
    import shared
    urgent_firm = ("<p style='color:#c62828;font-weight:bold;'>&#9888; Urgent dates: review today</p>"
                   if urgent_dates else "")
    urgent_text = "URGENT: a court or arrest date is within 30 days.\n\n" if urgent_dates else ""
    subject = f"[NEW INTAKE] {case_type}" + (" (URGENT)" if urgent_dates else "")
    if not shared.PUBLIC_SITE_ONLY:
        _send_firm_alert(
            subject   = subject,
            html_body = _html_wrapper(
                f"<p class='greeting'>&#128276; New intake waiting for review</p>{urgent_firm}"
                f"<p>Case type: {escape(case_type)}</p>"
                "<p>Open Incoming Leads in the attorney portal to review and approve it.</p>"),
            text_body = f"New intake waiting for review ({case_type}). Open Incoming Leads in the portal.",
        )
        return
    details_html, details_text = _intake_details({**fields, "full_name": name, "email": email,
                                                  "case_type": case_type})
    who = " ".join(str(name or "").split())[:80]
    _send_firm_alert(
        subject   = subject + (f" — {who}" if who else ""),
        html_body = _html_wrapper(
            f"<p class='greeting'>&#128276; New intake</p>{urgent_firm}{details_html}"
            "<p style='color:#666;font-size:13px'>Reply to this email to answer them directly. "
            "This intake has not created a client file; the full submission is also saved, "
            "encrypted, for when the portal is turned on.</p>"),
        text_body = f"New intake.\n{urgent_text}{details_text}\n\nReply to this email to answer them directly.",
        reply_to  = _plain_email(email),
    )


# ── Portal invitation email ────────────────────────────────────────────────────

def send_invite_email(name: str, email: str, username: str, link: str) -> bool:
    """Invite a client to set their portal password through a single-use link."""
    if not email:
        return False
    first = name.strip().split()[0] if name.strip() else "there"
    content_html = f"""
      <p class="greeting">Hi {escape(first)},</p>
      <p>Your secure client portal at MT Legal is ready. There you can follow your case,
         message your attorney, and see your documents and statements.</p>
      <p>Use the button below to choose your password. The link works once and expires
         in 7 days.</p>
      <div class="cta"><a href="{escape(link)}">Set Up Your Portal &rarr;</a></div>
      <div class="detail-box">
        <p><span class="label">Your username:</span> {escape(username)}</p>
      </div>
      <p style="font-size:13px;color:#888;">If you weren't expecting this, call us at
         {escape(_firm_phone())} and don't use the link.</p>
    """
    text = (f"Hi {first},\n\nYour MT Legal client portal is ready. Choose your password "
            f"here (works once, expires in 7 days):\n{link}\n\nYour username: {username}\n\n"
            f"Not expecting this? Call {_firm_phone()}.\n")
    return _send(email, name, "Your MT Legal client portal", _html_wrapper(content_html), text)


def send_password_reset_email(name: str, email: str, username: str, link: str) -> bool:
    """A client asked to reset their password: the link (one hour, single use)
    and their username, since usernames are generated and easy to forget."""
    if not email:
        return False
    first = name.strip().split()[0] if name.strip() else "there"
    content_html = f"""
      <p class="greeting">Hi {escape(first)},</p>
      <p>We received a request to reset the password for your MT Legal client portal.
         Use the button below to choose a new one. The link works once and expires in one hour.</p>
      <div class="cta"><a href="{escape(link)}">Choose a New Password &rarr;</a></div>
      <div class="detail-box">
        <p><span class="label">Your username:</span> {escape(username)}</p>
      </div>
      <p style="font-size:13px;color:#888;">If you didn't ask for this, you can ignore this email:
         your password stays the same. If it keeps happening, call us at {escape(_firm_phone())}.</p>
    """
    text = (f"Hi {first},\n\nWe received a request to reset your MT Legal client portal password. "
            f"Choose a new one here (works once, expires in one hour):\n{link}\n\n"
            f"Your username: {username}\n\nDidn't ask for this? Ignore this email; your password "
            f"stays the same. Questions: {_firm_phone()}.\n")
    return _send(email, name, "Reset your MT Legal portal password", _html_wrapper(content_html), text)


def send_statement_email(name: str, email: str, statement_number: int,
                         amount: float, billed_through: str) -> str:
    """Notify a client that a billing statement was issued.
    Returns "not_configured", "sent", or "failed". No itemisation is included."""
    if not _api_key():
        return "not_configured"
    import shared
    portal = (shared.PORTAL_URL or _firm_website()).rstrip("/") + "/client-login"
    subject = f"Statement #{statement_number} from {_from_name()}"
    text = (f"Hello {name},\n\nStatement #{statement_number} for services through "
            f"{billed_through} has been issued. Amount due: ${amount:,.2f}.\n\n"
            f"View it and pay securely in your client portal: {portal}\n\n"
            f"Questions? Call {_firm_phone()}.\n")
    html_body = _html_wrapper(
        f"<p>Hello {escape(name)},</p>"
        f"<p>Statement <strong>#{statement_number}</strong> for services through "
        f"<strong>{escape(billed_through)}</strong> has been issued.</p>"
        f"<p style='font-size:1.15em'><strong>Amount due: ${amount:,.2f}</strong></p>"
        f"<p><a href='{escape(portal)}'>View and pay in your client portal</a></p>"
        f"<p>Questions? Call {escape(_firm_phone())}.</p>")
    return "sent" if _send(email, name, subject, html_body, text) else "failed"


def send_court_reminder_email(name: str, email: str, day, time: str, court: str = "", county: str = "",
                              courtroom: str = "") -> bool:
    """Remind a client of a court date. Says nothing about the charge or the case."""
    when = f"{day:%A}, {day:%B} {day.day}, {day.year}" + (f" at {time}" if time else "")
    where = ", ".join(x for x in (court, f"{county} County" if county else "", courtroom) if x)
    timing = "" if time else "We don't have the time listed. Check your court paperwork or call the office."
    ask = (f"Please arrive early. If this doesn't match your paperwork, or you can't be there, call the office "
           f"right away at {_firm_phone()}.")
    subject = f"Reminder: court on {day:%A}, {day:%B} {day.day}"
    text = (f"Hello {name},\n\nThis is a reminder that you have court on {when}.\n\n"
            + (f"Where: {where}\n\n" if where else "") + (timing + "\n\n" if timing else "") + ask + f"\n\n{_from_name()}\n")
    html_body = _html_wrapper(
        f"<p>Hello {escape(name)},</p><p>This is a reminder that you have court on <strong>{escape(when)}</strong>.</p>"
        + (f"<p>Where: {escape(where)}</p>" if where else "") + (f"<p>{timing}</p>" if timing else "")
        + f"<p>{escape(ask)}</p>")
    return _send(email, name, subject, html_body, text)


def booking_link() -> str:
    """The attorney's own scheduling page, or "" when none is set (never the placeholder default)."""
    url = _cfg("CAL_BOOKING_URL").strip()
    return url if url.startswith("https://") else ""


def send_scheduling_link_email(name: str, email: str) -> bool:
    """The scheduling link the attorney asked to have sent. Fixed wording that says nothing about a case."""
    url, first = booking_link(), (name.split() or [""])[0]
    if not url:
        return False
    hello = f"Hello {first}," if first else "Hello,"
    lead = "Please use the link below to pick a time for a phone call. It shows the times that are open."
    ask = f"If none of them work for you, reply to this email or call {_firm_phone()}."
    text = f"{hello}\n\n{lead}\n\n{url}\n\n{ask}\n\n{_from_name()}\n"
    html_body = _html_wrapper(
        f"<p>{escape(hello)}</p><p>{lead}</p><div class='cta'><a href='{escape(url)}'>Pick a time</a></div>"
        f"<p>{escape(ask)}</p>")
    return _send(email, name, "Schedule a call with MT Legal", html_body, text, cc_firm=True, reply_to=_firm_email())
