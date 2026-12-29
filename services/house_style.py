"""services/house_style.py — the firm's fixed details and drafting style.

Every place that asks Claude to draft a document (the portal assistant, the
Drafting page, the client file's "Draft a Motion") gives it the same rules from
here, so drafts come out the same way: Madison's name, BPR number, office address,
phone and email filled in, no markdown, laid out for the Word writer
(services/docx_writer.py), which adds the letterhead to letters and court
formatting to filings by itself.

Values are read from configuration at call time (config.Settings supplies the
firm's defaults, so they are filled in even where an environment variable
is missing).
"""

import shared


def phone() -> str:
    return shared._env("FIRM_PHONE") or shared.FIRM_PHONE_DISPLAY


def email() -> str:
    return shared.ATTORNEY_EMAIL


def bpr() -> str:
    return shared.ATTORNEY_BPR or "[TO BE COMPLETED]"


def address_lines() -> list:
    return [part.strip() for part in (shared.FIRM_ADDRESS or "").split(";") if part.strip()]


def filing_signature() -> str:
    """The block under "Respectfully submitted," on a court filing (line left blank to sign)."""
    p = shared.MANAGING_PARTNER
    lines = ["______________________________", p["display"], f"BPR No. {bpr()}", shared.FIRM_NAME]
    lines += address_lines()
    lines += [f"Phone: {phone()}", f"Email: {email()}"]
    return "\n".join(lines)


def letter_signature() -> str:
    """The close of a letter, after "Sincerely,"."""
    p = shared.MANAGING_PARTNER
    return "\n".join([f"/s/ {p['name']}", p["name"], "Attorney at Law", shared.FIRM_NAME,
                      f"BPR No. {bpr()}", f"Email: {email()}"])


def firm_facts() -> str:
    p = shared.MANAGING_PARTNER
    return "\n".join([
        f"Attorney: {p['display']}, BPR No. {bpr()}",
        f"Firm: {shared.FIRM_NAME}",
        "Office: " + (", ".join(address_lines()) or shared.FIRM_CITY),
        f"Phone: {phone()}",
        f"Email: {email()}",
    ])


FORMAT_RULES = """House style for every document:
- Plain text only: no markdown, asterisks, pound signs, bullets drawn with symbols, or tables.
- One paragraph per line; never wrap a paragraph across lines. The Word file is formatted
  automatically from the text's layout (Times New Roman 12 pt, court captions, letterhead), so
  don't add your own spacing, centering, indentation, page numbers or firm letterhead.
- Court filings (Tennessee): start with the caption, one element per line, in this order: the
  court ("IN THE ... COURT OF ... COUNTY, TENNESSEE", and a division line if any); the first
  party's name with a trailing comma; that party's role on its own line (e.g. "Plaintiff," or
  "Petitioner,"); "v."; the second party's name with a trailing comma; that party's role (e.g.
  "Defendant." or "Respondent."); then "Case No. ..." or "Docket No. ...". In a criminal case the
  first party is "STATE OF TENNESSEE," with no role line. The Word file sets this as the standard
  caption, with the parties on the left, a column of ")" and the case number on the right. Then the document
  title in capitals on its own line (e.g. MOTION TO SUPPRESS); each section heading in capitals
  on its own line (e.g. STATEMENT OF FACTS, ARGUMENT); numbered paragraphs where the document
  calls for them; "Respectfully submitted," followed by the filing signature block below; then
  CERTIFICATE OF SERVICE on its own line and the certificate text, leaving the method and date
  of service as [TO BE COMPLETED] unless given.
- Letters: no letterhead (it is added automatically). Start with the date, then the recipient's
  name and address one line each, a "Re:" line, and "Dear [name]:"; end with "Sincerely," and the
  letter signature block below. Headings, if any, in capitals on their own line.
- Agreements, wills, powers of attorney and similar instruments: the title in capitals on its own
  line, headings in capitals, signature and notary lines as the instrument requires.
- Use only facts you were given. Mark anything unknown as [TO BE COMPLETED] rather than
  inventing it, and don't cite a case or statute you aren't sure of.
- The firm's details below are fixed: use them exactly; never leave them as placeholders."""


def style_guide() -> str:
    """The full drafting instructions shared by every drafting path."""
    return (FORMAT_RULES
            + "\n\nFirm details:\n" + firm_facts()
            + "\n\nFiling signature block (after \"Respectfully submitted,\"; the attorney signs on the line):\n"
            + filing_signature()
            + "\n\nLetter signature block (after \"Sincerely,\"):\n" + letter_signature())
