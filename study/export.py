"""Markdown and print-ready PDF exports for a prepared group study."""

from collections.abc import Sequence
from io import BytesIO
import os
from pathlib import Path
import re
from threading import Lock
from unicodedata import normalize
from xml.sax.saxutils import escape, quoteattr

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer


_PDF_LOCK = Lock()
_FONT = "BibleStudySans"
_INK = colors.HexColor("#252824")
_MUTED = colors.HexColor("#4F5A50")
_ACCENT = colors.HexColor("#476047")
_RULE = colors.HexColor("#C9B894")
_MARGIN = 57

_HEADING = re.compile(r"^#{1,6}\s+(.+?)(?:\s+#+)?$")
_BULLET = re.compile(r"^([-+*•]|\d+[.)])\s+(.+)$")
_VERSE = re.compile(r"^(\d+:[\da-zа-я-]+)\s+(.+)$", re.I)
_NOTE = re.compile(r"^(?:\*\*)?((?:Ответ для руководителя|Практика|Как проверить)\s*:)(?:\*\*)?\s*", re.I)
_INLINE = re.compile(
    r"\*\*([^*\n]+)\*\*|__([^_\n]+)__|(?<!\w)\*([^*\n]+)\*(?!\w)"
    r"|(?<!\w)_([^_\n]+)_(?!\w)|`([^`\n]+)`|\[([^\]\n]+)\]\((https?://[^\s)]+)\)"
)
_HEBREW_MARKS = r"\u0591-\u05bd\u05bf\u05c1-\u05c2\u05c4-\u05c5\u05c7"
_HEBREW_WORD = rf"[\u05d0-\u05ea][{_HEBREW_MARKS}\u05d0-\u05ea]*"
_HEBREW_RUN = re.compile(rf"{_HEBREW_WORD}(?:[ \u05be]{_HEBREW_WORD})*")
_HEBREW_CLUSTER = re.compile(rf"[\u05d0-\u05ea][{_HEBREW_MARKS}]*|.")


def build_exports(title: str, sections: Sequence[tuple[str, str]]) -> tuple[bytes, bytes]:
    """Return the study as UTF-8 Markdown and a paginated A4 PDF, in that order."""
    title = title.strip()
    markdown = [f"# {title}"]
    clean_sections = [(heading.strip(), content.strip()) for heading, content in sections]
    for heading, content in clean_sections:
        markdown.append(f"## {heading}\n\n{_markdown_content(content)}")

    # ReportLab keeps a process-wide font registry and each TTFont tracks document subsets.
    with _PDF_LOCK:
        _register_fonts()
        pdf = _build_pdf(title, clean_sections)
    return ("\n\n".join(markdown).rstrip() + "\n").encode("utf-8"), pdf


def _markdown_content(content: str) -> str:
    lines = []
    list_indent = 0
    for raw_line in content.splitlines():
        line = raw_line.strip()
        bullet = _BULLET.match(line)
        if not line or _HEADING.match(line) or line.startswith("> "):
            list_indent = 0
        elif bullet:
            list_indent = len(raw_line) - len(raw_line.lstrip()) + bullet.start(2)
        else:
            if lines and lines[-1].strip() and not _HEADING.match(lines[-1].strip()):
                lines[-1] = lines[-1].rstrip() + "  "
            if list_indent:
                raw_line = raw_line.rjust(len(raw_line.lstrip()) + list_indent)
        lines.append(raw_line)
    return "\n".join(lines)


def _register_fonts() -> None:
    if _FONT in pdfmetrics.getRegisteredFontNames():
        return

    dejavu = ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf")
    arial = ("Arial.ttf", "Arial Bold.ttf", "Arial Italic.ttf", "Arial Bold Italic.ttf")
    sets = [
        (Path("/usr/share/fonts/truetype/dejavu"), *dejavu),
        (Path("/System/Library/Fonts/Supplemental"), *arial),
    ]
    if directory := os.getenv("STUDY_PDF_FONT_DIR"):
        sets.insert(0, (Path(directory), *dejavu))
    for directory, regular, bold, italic, bold_italic in sets:
        if (directory / regular).is_file() and (directory / bold).is_file():
            faces = {
                _FONT: regular,
                _FONT + "-Bold": bold,
                _FONT + "-Italic": italic if (directory / italic).is_file() else regular,
                _FONT + "-BoldItalic": bold_italic if (directory / bold_italic).is_file() else bold,
            }
            for name, file_name in faces.items():
                pdfmetrics.registerFont(TTFont(name, str(directory / file_name)))
            pdfmetrics.registerFontFamily(_FONT, _FONT, _FONT + "-Bold", _FONT + "-Italic", _FONT + "-BoldItalic")
            return
    raise RuntimeError("Install fonts-dejavu-core or set STUDY_PDF_FONT_DIR to the DejaVu Sans fonts")


def _body_text(text: str) -> str:
    text = normalize("NFC", text).replace("\ufe0f", "")
    # ReportLab places glyphs left to right. Reverse Hebrew-script runs while keeping
    # vowel and cantillation marks attached to their letters inside Russian paragraphs.
    text = _HEBREW_RUN.sub(lambda found: "".join(reversed(_HEBREW_CLUSTER.findall(found[0]))), text)
    return escape(text)


def _markup(text: str) -> str:
    parts = []
    end = 0
    for match in _INLINE.finditer(text):
        parts.append(_body_text(text[end:match.start()]))
        a, b, c, d, code, label, url = match.groups()
        if a or b:
            parts.append(f"<b>{_body_text(a or b)}</b>")
        elif c or d:
            parts.append(f"<i>{_body_text(c or d)}</i>")
        elif code:
            parts.append(_body_text(code))
        else:
            parts.append(f"<link href={quoteattr(url)} color='#3F624B'>{_body_text(label)}</link>")
        end = match.end()
    parts.append(_body_text(text[end:]))
    return "".join(parts)


def _styles() -> dict[str, ParagraphStyle]:
    body = ParagraphStyle(
        "Body", fontName=_FONT, fontSize=10.5, leading=15, textColor=_INK,
        spaceAfter=5, allowOrphans=0, allowWidows=0,
    )
    bullet = ParagraphStyle(
        "Bullet", parent=body, leftIndent=24, bulletIndent=3, bulletFontName=_FONT,
        bulletFontSize=10, bulletColor=_ACCENT,
    )
    note = ParagraphStyle("Note", parent=body, leftIndent=24, textColor=_MUTED, spaceAfter=7)
    return {
        "body": body,
        "bullet": bullet,
        "verse": ParagraphStyle("Verse", parent=bullet, leftIndent=46, spaceAfter=4),
        "title": ParagraphStyle(
            "Title", parent=body, fontName=_FONT + "-Bold", fontSize=25, leading=31,
            spaceAfter=11, keepWithNext=True,
        ),
        "section": ParagraphStyle(
            "Section", parent=body, fontName=_FONT + "-Bold", fontSize=15, leading=20,
            textColor=_ACCENT, spaceBefore=15, spaceAfter=7, keepWithNext=True,
        ),
        "subheading": ParagraphStyle(
            "Subheading", parent=body, fontName=_FONT + "-Bold", fontSize=11.5,
            leading=16, spaceBefore=6, spaceAfter=4, keepWithNext=True,
        ),
        "quote": ParagraphStyle("Quote", parent=body, leftIndent=13, textColor=_MUTED),
        "numbered_lead": ParagraphStyle("NumberedLead", parent=bullet, fontName=_FONT + "-Bold", keepWithNext=True),
        "note": note,
        "note_continued": ParagraphStyle("NoteContinued", parent=note, keepWithNext=True),
    }


def _build_pdf(title: str, sections: Sequence[tuple[str, str]]) -> bytes:
    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4, title=title, leftMargin=_MARGIN, rightMargin=_MARGIN,
        topMargin=46, bottomMargin=48,
    )
    styles = _styles()
    story = [Paragraph(_markup(title), styles["title"]), HRFlowable(width="100%", thickness=0.8, color=_RULE)]

    for heading, content in sections:
        if heading:
            story.append(Paragraph(_markup(heading), styles["section"]))
        lines = content.splitlines()
        for index, raw_line in enumerate(lines):
            line = raw_line.strip()
            if not line:
                if index > 0 and lines[index - 1].strip():
                    story.append(Spacer(1, 4))
                continue
            followed_by_note = index + 1 < len(lines) and _NOTE.match(lines[index + 1].lstrip())
            if label := _HEADING.match(line):
                story.append(Paragraph(_markup(label[1]), styles["subheading"]))
            elif note := _NOTE.match(line):
                markup = f"<b>{_body_text(note[1])}</b> {_markup(line[note.end():])}"
                story.append(Paragraph(markup, styles["note_continued" if followed_by_note else "note"]))
            elif verse := _VERSE.match(line):
                story.append(Paragraph(_markup(verse[2]), styles["verse"], bulletText=verse[1]))
            elif bullet := _BULLET.match(line):
                label = _body_text(bullet[1]) if bullet[1][0].isdigit() else "•"
                style = styles["numbered_lead"] if followed_by_note else styles["bullet"]
                story.append(Paragraph(_markup(bullet[2]), style, bulletText=label))
            elif line.startswith("> "):
                story.append(Paragraph(_markup(line[2:]), styles["quote"]))
            else:
                story.append(Paragraph(_markup(line), styles["body"]))

    document.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return output.getvalue()


def _footer(canvas, document) -> None:
    width, _ = document.pagesize
    canvas.saveState()
    canvas.setStrokeColor(_RULE)
    canvas.setLineWidth(0.55)
    canvas.line(_MARGIN, 36, width - _MARGIN, 36)
    canvas.setFont(_FONT, 8)
    canvas.setFillColor(_MUTED)
    canvas.drawRightString(width - _MARGIN, 22, str(document.page))
    canvas.restoreState()
