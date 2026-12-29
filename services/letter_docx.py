"""services/letter_docx.py — an engagement letter's text as a Word document, in the firm's format.

One paragraph per line, as services/engagement.py (or a drafting template) writes it:
  **bold**                       emphasis; "1. The fee. ..." has its number and title in bold
  "• ..." or "- ..."             a bullet
  "____ Option 1: ..."           a choice to initial, indented
  "Client's initials: ____ ..."  a statement to initial, indented, its words in italics
  "Sincerely," and "CLIENT ACKNOWLEDGMENT" start the two signature blocks
The letterhead prints on page one only and "Engagement letter · Page X of Y" on the rest.
"""

import io
import re
import zipfile
from xml.sax.saxutils import escape

import shared
from services import docx_writer as dw

ACKNOWLEDGMENT = "CLIENT ACKNOWLEDGMENT"
SIGN_LINE = "______________________________"
DATE_LINE = SIGN_LINE + "\tDate: ______________"
_SECTION = re.compile(r"^(\d{1,2}\. [^.*]{2,90}\.)(?=\s|$)")
_BULLET = re.compile(r"^[•\-]\s+")
_INITIALS = re.compile(r"^(Client's initials: _+)\s*(.*)$")
_NS = f'xmlns:w="{dw._W}" xmlns:r="{dw._R}" xmlns:wp="{dw._WP}"'
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
LOGO = 685800                              # 0.75 inch square
INK, BRONZE, SLATE, RULE = "14181F", "7D6E4C", "39414F", "B9AE93"


def is_engagement(text: str) -> bool:
    lines = [l.strip() for l in (text or "").splitlines()]
    return ACKNOWLEDGMENT in lines and any(l.startswith("Dear ") for l in lines)


def _run(text: str, props: str = "") -> str:
    out = "<w:tab/>".join(f'<w:t xml:space="preserve">{escape(t)}</w:t>' if t else "" for t in text.split("\t"))
    return "<w:r>" + (f"<w:rPr>{props}</w:rPr>" if props else "") + out + "</w:r>"


def _runs(text: str) -> str:
    """Runs for a line, with **bold** marks turned into bold."""
    if "**" not in text:
        text = _SECTION.sub(r"**\1**", text)
    return "".join(_run(part, "<w:b/>" if i % 2 else "") for i, part in enumerate(text.split("**")) if part)


def _para(runs: str, after=0, before=0, line=240, jc="", left=0, hanging=0, keep=False, together=False, extra="") -> str:
    hang = f' w:hanging="{hanging}"' if hanging else ""
    ind = f'<w:ind w:left="{left}"{hang}/>' if left else ""
    align = f'<w:jc w:val="{jc}"/>' if jc else ""
    return (f'<w:p><w:pPr>{"<w:keepNext/>" if keep else ""}{"<w:keepLines/>" if together else ""}{extra}'
            f'<w:spacing w:before="{before}" w:after="{after}" w:line="{line}" w:lineRule="auto"/>{ind}'
            f'{align}</w:pPr>{runs}</w:p>')


def _body(lines: list) -> str:
    dear = next(i for i, l in enumerate(lines) if l.startswith("Dear "))
    close = next((i for i, l in enumerate(lines) if i > dear and l.rstrip(",") == "Sincerely"), len(lines))
    ack = next((i for i, l in enumerate(lines) if i > dear and l == ACKNOWLEDGMENT), len(lines))
    out = []
    re_at = next((i for i, l in enumerate(lines[:dear]) if l.startswith("Re:")), dear)
    for i, l in enumerate(lines[:dear]):
        if i == 0:
            out.append(_para(_run(l), after=240))
        elif i == re_at:
            out.append(_para(_run(l, "<w:b/>"), after=240, left=720, hanging=720))
        else:
            out.append(_para(_run(l, "<w:b/>" if i == 1 else ""), after=240 if i == re_at - 1 else 0))
    out.append(_para(_run(lines[dear]), after=160))
    for i in range(dear + 1, min(close, ack)):
        l, following = lines[i], lines[i + 1] if i + 1 < len(lines) else ""
        initials = _INITIALS.match(l)
        if _BULLET.match(l):
            last = not _BULLET.match(following)
            out.append(_para(_runs(_BULLET.sub("", l)), after=160 if last else 80, line=264, jc="both", together=True,
                             extra='<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'))
        elif initials:
            out.append(_para(_run(initials[1] + "  ") + _run(initials[2], "<w:i/>"), before=60, after=200, left=720,
                             together=True))
        elif l.startswith("____"):
            out.append(_para(_runs(l), after=120, line=264, jc="both", left=1440, hanging=720, together=True))
        else:
            lead = bool(_BULLET.match(following) or following.startswith("____") or _INITIALS.match(following))
            out.append(_para(_runs(l), after=160, line=264, jc="both", keep=lead, together=True))
    for at, stop in ((close, ack), (ack, len(lines))):
        block = lines[at:stop]
        for i, l in enumerate(block):
            last = i == len(block) - 1
            if l == ACKNOWLEDGMENT:
                out.append(_para(_run(l, "<w:b/>"), after=120, keep=True))
            elif l.startswith("____"):
                if at == ack and "Date" not in l:
                    l = DATE_LINE
                out.append(_para(_run(l), before=600 if at == close else 480, keep=not last,
                                 extra='<w:tabs><w:tab w:val="left" w:pos="4200"/></w:tabs>'))
            elif at == ack and i == 1:
                out.append(_para(_runs(l), line=264, jc="both", keep=not last, together=True))
            else:
                out.append(_para(_run(l), after=480 if last and at == close else 0, keep=not last))
    return "".join(out)


def _header(with_logo: bool) -> str:
    def line(runs, before=0):
        return _para(runs, before=before, jc="center")

    def style(font, color, size, more=""):
        return (f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:cs="{font}"/>{more}<w:color w:val="{color}"/>'
                f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    slate, dot = style("Arial", SLATE, 18), _run("  ·  ", style("Arial", RULE, 18))
    address = [re.sub(r", TN (?=\d)", ", Tennessee ", a.strip()) for a in (shared.FIRM_ADDRESS or "").split(";") if a.strip()]
    contact = [_run(c, slate) for c in (shared.FIRM_PHONE_DISPLAY, contact_email()) if c]
    contact.append(_run(shared.FIRM_WEBSITE, style("Arial", BRONZE, 18, "<w:b/>")))
    gold = (f'<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:color w:val="{BRONZE}"/><w:spacing w:val="30"/>'
            '<w:sz w:val="15"/><w:szCs w:val="15"/>')
    text = "".join((
        line(_run(f"{shared.MANAGING_PARTNER['name']}, Attorney at Law", style("Georgia", INK, 28))),
        line(_run(f"{shared.FIRM_NAME.upper()}  ·  NASHVILLE & MIDDLE TENNESSEE", gold), 40),
        line(_run("  ·  ".join(address or [shared.FIRM_CITY]), slate), 80),
        line(dot.join(contact))))
    pic = _para(_logo() if with_logo else "", jc="center")

    def cell(width, inner):
        return f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/><w:vAlign w:val="center"/></w:tcPr>{inner}</w:tc>'
    return (f'{_XML}<w:hdr {_NS}><w:tbl><w:tblPr><w:tblW w:w="9360" w:type="dxa"/><w:tblLayout w:type="fixed"/></w:tblPr>'
            '<w:tblGrid><w:gridCol w:w="1300"/><w:gridCol w:w="8060"/></w:tblGrid>'
            f'<w:tr>{cell(1300, pic)}{cell(8060, text)}</w:tr></w:tbl>'
            f'<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="8" w:space="1" w:color="{RULE}"/></w:pBdr>'
            '<w:spacing w:before="0" w:after="160"/></w:pPr></w:p></w:hdr>')


def contact_email() -> str:
    """The firm's address as he writes it: Mtbiggs@..."""
    e = shared.FIRM_EMAIL_DISPLAY or ""
    return e[:1].upper() + e[1:]


def _logo() -> str:
    return ('<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{LOGO}" cy="{LOGO}"/><wp:docPr id="1" name="MT Legal logo" descr="MT Legal"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:nvPicPr><pic:cNvPr id="1" name="letterhead-logo.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip r:embed="rId1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{LOGO}" cy="{LOGO}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
            '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


def _footer(label: str) -> str:
    small = '<w:sz w:val="18"/><w:szCs w:val="18"/>'

    def field(name):
        return (f'<w:r><w:rPr>{small}</w:rPr><w:fldChar w:fldCharType="begin"/></w:r>'
                f'<w:r><w:rPr>{small}</w:rPr><w:instrText xml:space="preserve"> {name} </w:instrText></w:r>'
                f'<w:r><w:rPr>{small}</w:rPr><w:fldChar w:fldCharType="separate"/></w:r>{_run("2", small)}'
                f'<w:r><w:rPr>{small}</w:rPr><w:fldChar w:fldCharType="end"/></w:r>')
    return (f'{_XML}<w:ftr {_NS}>' + _para(_run(f"{label} · Page ", small) + field("PAGE") + _run(" of ", small)
                                          + field("NUMPAGES"), jc="center") + "</w:ftr>")


_NUMBERING = (f'{_XML}<w:numbering {_NS}><w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
              '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>'
              '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl></w:abstractNum>'
              '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _rels(*items) -> str:
    return (f'{_XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="{i}" Type="{_REL}/{kind}" Target="{target}"/>' for i, kind, target in items)
            + "</Relationships>")


def text_to_docx(title: str, text: str, creator: str = "", label: str = "Engagement letter") -> bytes:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    logo = dw.LOGO_PATH.read_bytes() if dw.LOGO_PATH.exists() else b""
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml."
    types = dw._CONTENT_TYPES.replace("</Types>", (
        f'<Override PartName="/word/header1.xml" ContentType="{main}header+xml"/>'
        f'<Override PartName="/word/numbering.xml" ContentType="{main}numbering+xml"/></Types>'))
    document = (f'{_XML}<w:document {_NS}><w:body>{_body(lines)}<w:sectPr>'
                '<w:headerReference w:type="first" r:id="rId3"/><w:footerReference w:type="default" r:id="rId2"/>'
                '<w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1080" w:right="1440" w:bottom="1080" w:left="1440" '
                'w:header="600" w:footer="708" w:gutter="0"/><w:titlePg/></w:sectPr></w:body></w:document>')
    parts = {
        "[Content_Types].xml": types, "_rels/.rels": dw._RELS, "word/document.xml": document,
        "word/_rels/document.xml.rels": _rels(("rId1", "styles", "styles.xml"), ("rId2", "footer", "footer1.xml"),
                                              ("rId3", "header", "header1.xml"), ("rId4", "numbering", "numbering.xml")),
        "word/styles.xml": dw._STYLES, "word/numbering.xml": _NUMBERING, "word/footer1.xml": _footer(label),
        "word/header1.xml": _header(bool(logo)),
        "docProps/core.xml": dw._CORE.format(title=escape(title or ""), creator=escape(creator or "")),
    }
    if logo:
        parts["word/_rels/header1.xml.rels"] = _rels(("rId1", "image", "media/letterhead-logo.png"))
        parts["word/media/letterhead-logo.png"] = logo
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return buf.getvalue()
