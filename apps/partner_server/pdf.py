"""PDF-рендер юридических шаблонов (ReportLab, кириллица).

Шаблоны хранятся как markdown. Рендер поддерживает заголовки, абзацы,
маркированные списки, цитаты и простые таблицы — этого достаточно для
договора, писем и дополнений. Шрифт ищется в системе; путь можно задать
переменными PARTNER_PDF_FONT / PARTNER_PDF_FONT_BOLD.

Модуль не является юридической консультацией: PDF не подписывается
системой и создается только после approved_by_lawyer/pdf_enabled.
"""
from __future__ import annotations

import os
import pathlib
import re

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

FONT_NAME = "PartnerSans"
FONT_BOLD = "PartnerSans-Bold"

_FONT_CANDIDATES = [
    ("C:/Windows/Fonts/DejaVuSans.ttf", "C:/Windows/Fonts/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]


class PdfError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(f"{code}: {message}")


def _font_pair() -> tuple[str, str]:
    regular = os.getenv("PARTNER_PDF_FONT", "").strip()
    bold = os.getenv("PARTNER_PDF_FONT_BOLD", "").strip()
    if regular and pathlib.Path(regular).exists():
        return regular, bold if bold and pathlib.Path(bold).exists() else regular
    for reg, bld in _FONT_CANDIDATES:
        if pathlib.Path(reg).exists():
            return reg, bld if pathlib.Path(bld).exists() else reg
    raise PdfError(
        "pdf_font_missing",
        "не найден TTF-шрифт с кириллицей; задайте PARTNER_PDF_FONT",
    )


def _register_fonts() -> None:
    if FONT_NAME in pdfmetrics.getRegisteredFontNames():
        return
    regular, bold = _font_pair()
    pdfmetrics.registerFont(TTFont(FONT_NAME, regular))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, bold))
    pdfmetrics.registerFontFamily(
        FONT_NAME, normal=FONT_NAME, bold=FONT_BOLD, italic=FONT_NAME,
        boldItalic=FONT_BOLD,
    )


def _inline(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = text.replace("`", "")
    return text


def _table_from_rows(rows: list[list[str]], styles) -> Table:
    table = Table(rows, repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), FONT_NAME),
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1ee")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d1c9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def render_markdown_pdf(text: str, path: pathlib.Path, title: str = "Партнер") -> pathlib.Path:
    """Отрисовать markdown в PDF (A4, поля 20 мм, нумерация страниц)."""
    _register_fonts()
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "PartnerBody", parent=styles["BodyText"], fontName=FONT_NAME,
        fontSize=10, leading=14, spaceAfter=5,
    )
    heading = ParagraphStyle(
        "PartnerHeading", parent=styles["Heading2"], fontName=FONT_BOLD,
        fontSize=13, leading=17, spaceBefore=10, spaceAfter=6,
    )
    title_style = ParagraphStyle(
        "PartnerTitle", parent=styles["Title"], fontName=FONT_BOLD,
        fontSize=17, leading=22, spaceAfter=10,
    )
    quote = ParagraphStyle(
        "PartnerQuote", parent=body, textColor=colors.HexColor("#555555"),
        leftIndent=10, borderPadding=4,
    )
    bullet = ParagraphStyle(
        "PartnerBullet", parent=body, leftIndent=14, bulletIndent=4, spaceAfter=3,
    )

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT_NAME, 8)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(20 * mm, 10 * mm, title[:90])
        canvas.drawRightString(190 * mm, 10 * mm, f"стр. {doc.page}")
        canvas.restoreState()

    story = []
    table_rows: list[list[str]] = []

    def flush_table():
        nonlocal table_rows
        if table_rows:
            story.append(_table_from_rows(table_rows, styles))
            story.append(Spacer(1, 5))
            table_rows = []

    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            table_rows.append([_inline(c) for c in cells])
            continue
        flush_table()
        if not stripped:
            story.append(Spacer(1, 4))
        elif stripped.startswith("# "):
            story.append(Paragraph(_inline(stripped[2:]), title_style))
        elif stripped.startswith("## "):
            story.append(Paragraph(_inline(stripped[3:]), heading))
        elif stripped.startswith("### "):
            story.append(Paragraph(_inline(stripped[4:]), heading))
        elif stripped.startswith(">"):
            story.append(Paragraph(_inline(stripped.lstrip("> ").strip()), quote))
        elif re.match(r"^(\-|\*|\d+\.)\s+", stripped):
            content = re.sub(r"^(\-|\*|\d+\.)\s+", "", stripped)
            marker = "•" if stripped[0] in "-*" else stripped.split(".")[0] + "."
            story.append(Paragraph(f"{marker} {_inline(content)}", bullet))
        else:
            story.append(Paragraph(_inline(stripped), body))
    flush_table()

    if not story:
        story.append(Paragraph("Документ пуст.", body))
    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
        title=title, author="Партнер",
    )
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return path
