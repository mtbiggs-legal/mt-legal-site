"""services/attorney_signature.py — put the attorney's /s/ signature on a document he names.

Dropbox Sign has no documented way to sign for someone automatically, so the
portal signs its own copy first and only the client signs there. sign() never
changes the original: the signed copy is a new file beside it, and each
signature is in the audit log.

It signs only a blank line (or the space under "Sincerely,") directly above
the attorney's typed name. It refuses wills, sworn or notarized papers, trusts
and powers of attorney, court filings (those are signed through Prepare filing,
after the attorney has read the final version), scans, and unfinished drafts.
"""

import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape, unescape

import shared
from services import audit, client_files

MAX_BYTES = 25 * 1024 * 1024
MAX_UNPACKED, MAX_PARTS = 100 * 1024 * 1024, 2000      # a Word file is a zip: refuse one that swells
_BLANK = re.compile(r"_{5,}[\s_]*$")
_CLOSING = re.compile(r"(?:sincerely|respectfully|regards|best regards|kind regards|very truly yours|yours truly),?$", re.I)

# Each is looked for as a line of its own or as wording only such a paper has, so an
# engagement letter that mentions a will or an affidavit can still be signed.
_REFUSE = (
    (re.compile(r"^\W*(?:the )?last will(?: and testament)?\b|^\W*(?:first |second |third )?codicil\b|\bmy last will\b",
                re.I | re.M), "it looks like a will or codicil"),
    (re.compile(r"^\W*(?:affidavit|declaration of)\b|sworn to (?:and|or) subscribed|subscribed and sworn|notary public"
                r"|my commission expires|under (?:the )?penalt(?:y|ies) of perjury|being (?:first )?duly sworn", re.I | re.M),
     "it looks sworn or notarized"),
    (re.compile(r"^\W*(?:[\w.,'’ ]{0,60} )?(?:revocable|irrevocable|living|trust)\b[\w ]{0,30} (?:trust|agreement|declaration)\W*$"
                r"|^\W*(?:durable |general |limited |healthcare |health care )*power of attorney\W*$", re.I | re.M),
     "it looks like a trust or power of attorney"),
    (re.compile(r"^\W*in the\b.{0,80}\bcourt\b|^\W*certificate of service\W*$|^\W*respectfully submitted\b", re.I | re.M),
     "it looks like a court filing. Those are signed with Prepare filing, once you've read the final version"),
    (re.compile(r"\[(?:TO BE COMPLETED|[A-Z][A-Z .,'/-]{3,60})\]"), "it still has a blank to fill in"),
)


class SignatureError(Exception):
    """A reason to show the attorney."""


def _name() -> str:
    return shared.MANAGING_PARTNER["name"]


def _is_name(line: str) -> bool:
    return bool(re.match(re.escape(_name()) + r"(?=$|[\s,])", " ".join(line.split()), re.I))


def _is_signed(line: str) -> bool:
    return line.strip().lower().startswith("/s/")


def check_text(text: str) -> None:
    """Refuse a paper that this must not sign."""
    if not text.strip():
        raise SignatureError("I can't read any text in it (it may be a scan), so I can't tell where to sign.")
    for pattern, why in _REFUSE:
        if pattern.search(text):
            raise SignatureError(f"I didn't sign it because {why}.")


# ── Word ─────────────────────────────────────────────────────────────────────

_PARA = re.compile(r"<w:p(?:\s[^>]*)?(?<!/)>.*?</w:p>", re.S)
_TEXT = re.compile(r"(<w:t(?:\s[^>]*)?(?<!/)>)(.*?)(</w:t>)", re.S)


def _para_text(xml: str) -> str:
    return unescape("".join(m.group(2) for m in _TEXT.finditer(xml))).strip()


_PICTURES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf", ".odttf", ".ttf")
_EMBEDS = {"altchunk", "subdoc", "object", "oleobject"}                        # tags that pull in another file
_EMBED_LINKS = ("/afchunk", "/subdocument", "/oleobject", "/package")          # and the links they use
_EMBEDDED = "I didn't sign it because it has another file embedded in it that I can't check."


def _tag(el) -> str:
    return str(el.tag).rsplit("}", 1)[-1]


def _parse(raw: bytes):
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw.replace(b"\0", b""), re.I):       # never in a real Word file
        raise SignatureError("I didn't sign it because the file is put together in an unusual way.")
    return ElementTree.fromstring(raw)


def _declared_types(raw: bytes):
    """A lookup from a part's name to the type Word opens it as, whatever its extension says."""
    exts, parts = {}, {}
    for el in _parse(raw):
        kind = el.get("ContentType", "").lower()
        if _tag(el) == "Default":
            exts[el.get("Extension", "").lower()] = kind
        elif _tag(el) == "Override":
            parts[el.get("PartName", "").lstrip("/").lower()] = kind
    return lambda name: parts.get(name.lower()) or exts.get(name.lower().rsplit(".", 1)[-1], "")


def _docx_text(src) -> str:
    """The text of every part of a Word file. Refuses one with a part that can't be checked."""
    kind_of, out = _declared_types(src.read("[Content_Types].xml")), []
    for item in src.infolist():
        name = item.filename.lower()
        if name.endswith("/"):
            continue
        raw, kind = src.read(item), kind_of(name)
        if name.endswith(_PICTURES):
            # Skipped only when Word also treats it as a picture or font, and it isn't text inside.
            start = raw[:512].replace(b"\0", b"").lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n")
            if not (kind.startswith("image/") or "font" in kind) or "svg" in kind or start.startswith((b"<", b"{", b"PK")):
                raise SignatureError(_EMBEDDED)
        elif name.endswith(".rels"):
            for el in _parse(raw).iter():
                if (el.text or "").strip() or el.get("Type", "").strip().lower().endswith(_EMBED_LINKS):
                    raise SignatureError(_EMBEDDED)
        elif name.endswith(".xml") and (name == "[content_types].xml" or kind.endswith("xml")) and "html" not in kind:
            out.append(_part_text(raw))
        else:
            raise SignatureError(_EMBEDDED)
    return "\n".join(out)


def _part_text(raw: bytes) -> str:
    """The text of one part, a line for each paragraph or line break. Everything stored counts, not
    only ordinary text: Word also shows linked fields, list labels and drawn text (WordArt)."""
    out, labels = [], []

    def walk(el, depth=0):
        if depth > 200:
            raise SignatureError("I didn't sign it because the file is put together in an unusual way.")
        tag = _tag(el)
        if tag.lower() in _EMBEDS:
            raise SignatureError(_EMBEDDED)
        labels.extend(el.attrib.values())
        if tag != "t" and (el.text or "").strip():
            labels.append(el.text)              # apart, so it can't split the text the reader sees
        if tag == "t":
            out.append(el.text or "")
        elif tag in ("br", "cr", "p"):
            out.append("\n")
        elif tag == "tab":
            out.append(" ")
        elif tag == "noBreakHyphen":
            out.append("-")
        for child in el:
            walk(child, depth + 1)
        if tag == "p":
            out.append("\n")
    walk(_parse(raw))
    return "\n".join(["".join(out), *labels]).replace("\u00a0", " ")


def _put_text(xml: str, new: str) -> str:
    """The paragraph with its text replaced and its formatting kept."""
    first = [True]

    def swap(m):
        value = escape(new) if first[0] else ""
        first[0] = False
        return m.group(1) + value + m.group(3)
    return _TEXT.sub(swap, xml)


def _sign_docx(raw: bytes) -> tuple:
    """(signed copy, places signed, whether it already carries a signature)."""
    src = zipfile.ZipFile(io.BytesIO(raw))
    names = [n.lower() for n in src.namelist()]
    if len(set(names)) != len(names):
        raise SignatureError("I didn't sign it because the file is put together in an unusual way.")
    if len(names) > MAX_PARTS or sum(i.file_size for i in src.infolist()) > MAX_UNPACKED:
        raise SignatureError("It is too large to sign here.")
    xml = src.read("word/document.xml").decode("utf-8")
    paras = [(m.start(), m.end(), m.group()) for m in _PARA.finditer(xml)]
    texts = [_para_text(p) for _, _, p in paras]
    # Headers, footers, notes and text boxes count too: a warning sign there is still one.
    everything = _docx_text(src)
    check_text(everything if any(texts) else "")
    edits, already = [], False
    for i, text in enumerate(texts):
        if not _is_name(text):
            continue
        above = next((j for j in range(i - 1, max(-1, i - 5), -1) if texts[j]), None)
        if above is None:
            continue
        start, end, para = paras[above]
        if _is_signed(texts[above]):
            already = True
        elif _BLANK.fullmatch(texts[above]):
            edits.append((start, end, _put_text(para, f"/s/ {_name()}")))
        elif _CLOSING.fullmatch(texts[above]):
            at = paras[i][0]
            edits.append((at, at, f'<w:p><w:r><w:t xml:space="preserve">/s/ {escape(_name())}</w:t></w:r></w:p>'))
    for start, end, new in reversed(edits):
        xml = xml[:start] + new + xml[end:]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in src.infolist():
            z.writestr(item, xml.encode("utf-8") if item.filename == "word/document.xml" else src.read(item.filename))
    return out.getvalue(), len(edits), already


# ── PDF ──────────────────────────────────────────────────────────────────────

def _lines(page) -> list:
    """[(x, y, text)] for the page, top to bottom, in points from its lower left corner."""
    bits = []

    def visit(text, cm, tm, font, size):
        if text and text.strip():
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            bits.append((x, y, text.strip("\r\n")))
    page.extract_text(visitor_text=visit)
    rows = []
    for x, y, text in bits:
        row = next((r for r in rows if abs(r[1] - y) <= 2), None)
        if row:
            row[0], row[2] = min(row[0], x), row[2] + text
        else:
            rows.append([x, y, text])
    return sorted(((x, y, t.strip()) for x, y, t in rows), key=lambda r: -r[1])


_LOGO = 640_000                 # pixels: room for a letterhead logo, not a page of words
_DRAWN = "At least one page is a scan or has a large picture, so I can't check what it says."


def _picture_pixels(holder, depth=0) -> int:
    """How many pixels of pictures a page holds in all, in nested drawings too. Refuses kinds it can't
    measure. It can't catch every trick (letters drawn as lines), so the attorney still looks."""
    def real(v):
        return v.get_object() if hasattr(v, "get_object") else v
    if depth > 8:
        raise SignatureError(_DRAWN)
    resources = real(holder.get("/Resources")) or {}
    if real(resources.get("/Pattern")):
        raise SignatureError(_DRAWN)
    total, items = 0, real(resources.get("/XObject")) or {}
    for key in items:
        item = real(items[key])
        kind = real(item.get("/Subtype"))
        if kind == "/Image":
            total += max(1, int(real(item.get("/Width", 0))) * int(real(item.get("/Height", 0))))
        elif kind == "/Form" and not re.search(rb"\sID\s", item.get_data()):
            total += _picture_pixels(item, depth + 1)
        else:
            raise SignatureError(_DRAWN)
    return total


def _page_text(page) -> str:
    """The page's text. Refuses a page with something on it that can't be checked: a scan, a
    picture big enough to hold a page of words (a logo is fine), or notes and form fields."""
    text, pixels, drawing = page.extract_text() or "", _picture_pixels(page), page.get_contents()
    if len(text.strip()) < (40 if pixels else 1) or pixels > _LOGO \
            or (drawing is not None and re.search(rb"\bBI\s.*?\sID\s", drawing.get_data(), re.S)):
        raise SignatureError(_DRAWN)
    notes = [note.get_object() for note in page.get("/Annots") or []]
    if any(n.get("/Subtype") != "/Link" or "/AP" in n or "/Contents" in n for n in notes):
        raise SignatureError("It has notes or form fields on it that I can't check. Print it to a new PDF first.")
    return text


def _sign_pdf(raw: bytes) -> tuple:
    from fpdf import FPDF
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise SignatureError("It is password-protected.")
    check_text("\n".join(_page_text(p) for p in reader.pages))
    writer, places, already = PdfWriter(clone_from=reader), 0, False
    for page in writer.pages:
        spots, rows = [], _lines(page)
        for i, (x, y, text) in enumerate(rows):
            if not _is_name(text) or not i:
                continue
            ax, ay, above = rows[i - 1]
            if _is_signed(above) and ay - y < 60:
                already = True
            elif _BLANK.fullmatch(above) and ay - y < 60:
                spots.append((ax, ay + 2))
            elif _CLOSING.fullmatch(above) and 24 <= ay - y < 120:
                spots.append((x, (ay + y) / 2 - 3))
        if not spots:
            continue
        if page.rotation:
            raise SignatureError("Its pages are turned sideways, so I can't place the signature reliably.")
        box = page.mediabox
        left, bottom, width, height = (float(v) for v in (box.left, box.bottom, box.width, box.height))
        pdf = FPDF(unit="pt", format=(width, height))
        pdf.set_auto_page_break(False)
        pdf.add_page()
        pdf.set_font("Times", "I", 13)
        for x, y in spots:
            pdf.text(x - left, height - (y - bottom), f"/s/ {_name()}")
        layer = PdfReader(io.BytesIO(bytes(pdf.output()))).pages[0]
        page.merge_translated_page(layer, left, bottom)
        places += len(spots)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), places, already


# ── The document in the client's file ────────────────────────────────────────

def signed_copy(path) -> bytes:
    """The document with the signature on it. Raises SignatureError with the reason if it can't be."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in (".docx", ".pdf"):
        raise SignatureError("I can sign Word (.docx) and PDF documents only.")
    raw = client_files.read_bytes(path)
    if len(raw) > MAX_BYTES:
        raise SignatureError("It is too large to sign here.")
    try:
        data, places, already = (_sign_docx if ext == ".docx" else _sign_pdf)(raw)
    except SignatureError:
        raise
    except Exception:
        raise SignatureError("I couldn't open it (damaged or an unusual format).") from None
    if places:
        return data
    if already:
        raise SignatureError(f"It already has your signature (/s/ {_name()}), so it's ready to send as it is.")
    raise SignatureError(f"I couldn't find a blank signature line above \"{_name()}\".")


def sign(username: str, category: str, path, by: str) -> str:
    """Save a signed copy beside the original. Returns its "category/name"."""
    path = Path(path)
    data = signed_copy(path)
    dest = client_files.write(username, category, f"{path.stem}_attorney_signed{path.suffix.lower()}", data)
    audit.record("attorney_signature_applied", client=username, actor=by, role="attorney",
                 detail=f"{category}/{path.name} -> {dest.name}"[:200])
    return f"{category}/{dest.name}"
