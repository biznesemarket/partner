#!/usr/bin/env python3
"""Сборка клиентских и вендорских руководств «Партнер кодер».

Источник — Markdown в `docs/11-manuals/`. Скрипт собирает:

* PDF A4 с обложкой, оглавлением, колонтитулами и номерами страниц;
* DOCX для администратора, директора и разработчика;
* одностраничные PDF-шпаргалки;
* `MANIFEST.json` с sha256 источников и артефактов;
* клиентский ZIP без вендорских файлов.

Запуск:
    python tools/build_manuals.py                 # собрать в docs/09-delivery
    python tools/build_manuals.py --check         # проверить во временном каталоге
    python tools/build_manuals.py --out /tmp/out

Зависимости: `pip install -e ".[docs]"` (reportlab, python-docx).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "apps") not in sys.path:
    sys.path.insert(0, str(ROOT / "apps"))

MANUALS_DIR = ROOT / "docs" / "11-manuals"
DEFAULT_OUT = ROOT / "docs" / "09-delivery"
CLIENT_ZIP_NAME = "Партнер_Кодер_клиент.zip"

# Вендорские исходники не публикуются на docs-сайте и не входят в клиентский ZIP.
VENDOR_PREFIX = "docs/11-manuals/vendor/"


@dataclass(frozen=True)
class ManualSpec:
    source: str
    artifact: str
    audience: str  # client | vendor
    role: str
    kind: str = "manual"  # manual | cheatsheet
    docx: bool = False
    formats: tuple[str, ...] = ("pdf",)


MANUALS: tuple[ManualSpec, ...] = (
    ManualSpec(
        "docs/11-manuals/customer/02-administrator.md",
        "Партнер_Кодер_Администратор",
        "client",
        "администратор клиента",
        docx=True,
        formats=("pdf", "docx"),
    ),
    ManualSpec(
        "docs/11-manuals/customer/02-administrator-cheatsheet.md",
        "Партнер_Кодер_Шпаргалка_Администратор",
        "client",
        "администратор клиента",
        kind="cheatsheet",
    ),
    ManualSpec(
        "docs/11-manuals/customer/03-director.md",
        "Партнер_Кодер_Директор",
        "client",
        "директор",
        docx=True,
        formats=("pdf", "docx"),
    ),
    ManualSpec(
        "docs/11-manuals/customer/03-director-cheatsheet.md",
        "Партнер_Кодер_Шпаргалка_Директор",
        "client",
        "директор",
        kind="cheatsheet",
    ),
    ManualSpec(
        "docs/11-manuals/customer/04-developer.md",
        "Партнер_Кодер_Разработчик",
        "client",
        "разработчик",
        docx=True,
        formats=("pdf", "docx"),
    ),
    ManualSpec(
        "docs/11-manuals/customer/04-developer-cheatsheet.md",
        "Партнер_Кодер_Шпаргалка_Разработчик",
        "client",
        "разработчик",
        kind="cheatsheet",
    ),
    ManualSpec(
        "docs/11-manuals/customer/05-lawyer.md",
        "Партнер_Кодер_Юрист",
        "client",
        "юрист клиента",
    ),
    ManualSpec(
        "docs/11-manuals/customer/06-accountant.md",
        "Партнер_Кодер_Бухгалтер",
        "client",
        "бухгалтер клиента",
    ),
    ManualSpec(
        "docs/11-manuals/vendor/01-superadmin.md",
        "Партнер_Суперадминистратор",
        "vendor",
        "суперадминистратор",
    ),
    ManualSpec(
        "docs/11-manuals/vendor/01-superadmin-cheatsheet.md",
        "Партнер_Суперадминистратор_Шпаргалка",
        "vendor",
        "суперадминистратор",
        kind="cheatsheet",
    ),
)


@dataclass
class Manual:
    spec: ManualSpec
    path: pathlib.Path
    text: str
    meta: dict[str, str] = field(default_factory=dict)
    title: str = ""

    @property
    def version(self) -> str:
        return self.meta.get("Версия", "")

    @property
    def status(self) -> str:
        return self.meta.get("Статус", "")

    @property
    def audience(self) -> str:
        return self.meta.get("Аудитория", self.spec.role)


# ---------------------------------------------------------------------------
# Markdown и метаданные
# ---------------------------------------------------------------------------

_META_KEYS = {"Поле", "---", "Версия", "Дата", "Аудитория", "Статус", "Связанные", "Формат", "Назначение"}


def _read_manual(spec: ManualSpec) -> Manual:
    path = ROOT / spec.source
    if not path.is_file():
        raise SystemExit(f"нет источника: {spec.source}")
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}

    # YAML front matter (необязательный): ключи роль/версия/статус.
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            for line in text[4:end].splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    meta[key.strip().capitalize()] = value.strip().strip("'\"")
            text = text[end + 4 :]

    for line in text.splitlines():
        if not line.startswith("|"):
            if meta and line.strip() == "":
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2:
            continue
        key, value = cells
        if key in ("Поле", "---"):
            continue
        meta.setdefault(key, value)

    title_match = re.search(r"^#\s+(.+)$", text, re.M)
    title = title_match.group(1).strip() if title_match else path.stem
    return Manual(spec=spec, path=path, text=text, meta=meta, title=title)


def _body_text(manual: Manual) -> str:
    """Убрать YAML front matter, заголовок H1 и таблицу метаданных."""
    text = manual.text
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            text = text[end + 4 :]
    lines = text.splitlines()
    out: list[str] = []
    skipped_h1 = False
    in_meta = False
    for line in lines:
        stripped = line.strip()
        if not skipped_h1 and stripped.startswith("# "):
            skipped_h1 = True
            continue
        if not skipped_h1 and stripped == "":
            continue
        if not out and stripped == "":
            continue
        if not out and stripped.startswith("|"):
            in_meta = True
            continue
        if in_meta:
            if stripped.startswith("|"):
                continue
            in_meta = False
            if stripped == "":
                continue
        out.append(line)
    while out and out[0].strip() == "":
        out.pop(0)
    return "\n".join(out).strip() + "\n"


def _inline(text: str) -> str:
    """Markdown inline → ReportLab paragraph markup."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"`([^`]+)`", r'<font name="PartnerMono">\1</font>', text)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda m: f'<link href="{m.group(2).replace(chr(34), "&quot;")}">{m.group(1)}</link>',
        text,
    )
    return text


def _split_table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_table_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


# ---------------------------------------------------------------------------
# PDF: общий рендер
# ---------------------------------------------------------------------------


def _pdf_modules():
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import (
            BaseDocTemplate,
            Frame,
            HRFlowable,
            Image,
            PageBreak,
            PageTemplate,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
            XPreformatted,
        )
        from reportlab.platypus.tableofcontents import TableOfContents
    except ImportError as err:  # pragma: no cover
        raise SystemExit(f"нужен reportlab: pip install -e '.[docs]' ({err})")

    from partner_server.pdf import FONT_BOLD, FONT_NAME, _font_pair, _register_fonts

    _register_fonts()
    mono_name = "PartnerMono"
    if mono_name not in pdfmetrics.getRegisteredFontNames():
        regular, _ = _font_pair()
        mono_candidates = [
            "C:/Windows/Fonts/DejaVuSansMono.ttf",
            "C:/Windows/Fonts/consola.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        ]
        mono_path = next((p for p in mono_candidates if pathlib.Path(p).exists()), regular)
        pdfmetrics.registerFont(TTFont(mono_name, mono_path))
    return {
        "colors": colors,
        "A4": A4,
        "ParagraphStyle": ParagraphStyle,
        "getSampleStyleSheet": getSampleStyleSheet,
        "mm": mm,
        "BaseDocTemplate": BaseDocTemplate,
        "Frame": Frame,
        "HRFlowable": HRFlowable,
        "Image": Image,
        "ImageReader": ImageReader,
        "PageBreak": PageBreak,
        "PageTemplate": PageTemplate,
        "Paragraph": Paragraph,
        "SimpleDocTemplate": SimpleDocTemplate,
        "Spacer": Spacer,
        "Table": Table,
        "TableStyle": TableStyle,
        "XPreformatted": XPreformatted,
        "TableOfContents": TableOfContents,
        "FONT_NAME": FONT_NAME,
        "FONT_BOLD": FONT_BOLD,
    }


class _ManualDoc:
    """Минимальный BaseDocTemplate с оглавлением."""

    def __init__(self, mods, path: pathlib.Path, title: str, footer: str, page_width_mm: float = 170):
        self.mods = mods
        self.title = title
        self.footer = footer
        self.page_width_mm = page_width_mm
        self.doc = mods["BaseDocTemplate"](
            str(path),
            pagesize=mods["A4"],
            leftMargin=20 * mods["mm"],
            rightMargin=20 * mods["mm"],
            topMargin=18 * mods["mm"],
            bottomMargin=18 * mods["mm"],
            title=title,
            author="Партнер",
            subject="Партнер кодер",
        )
        frame = mods["Frame"](
            self.doc.leftMargin,
            self.doc.bottomMargin,
            self.doc.width,
            self.doc.height,
            id="body",
        )
        self.doc.addPageTemplates(
            [mods["PageTemplate"](id="body", frames=[frame], onPage=self._decorate)]
        )
        self.toc = mods["TableOfContents"]()
        self.toc.levelStyles = [self._toc_style(0)]
        self.toc.dotsMinLevel = 0
        self.doc.afterFlowable = self._after_flowable

    def _toc_style(self, level: int):
        mods = self.mods
        base = mods["getSampleStyleSheet"]()["Normal"]
        return mods["ParagraphStyle"](
            f"TOC{level}",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=10 if level == 0 else 9,
            leading=14,
            leftIndent=level * 14,
            firstLineIndent=0,
            spaceBefore=2,
        )

    def _after_flowable(self, flowable):
        style = getattr(flowable, "style", None)
        name = getattr(style, "name", "")
        if name == "MHead1":
            text = flowable.getPlainText()
            key = f"h-0-{self.doc.page}-{abs(hash(text))}"
            self.doc.canv.bookmarkPage(key)
            self.doc.canv.addOutlineEntry(text, key, level=0, closed=False)
            self.doc.notify("TOCEntry", (0, text, self.doc.page))

    def _footer(self, canvas, doc):
        canvas.saveState()
        canvas.setFont(self.mods["FONT_NAME"], 8)
        canvas.setFillColor(self.mods["colors"].HexColor("#666666"))
        canvas.drawString(20 * self.mods["mm"], 10 * self.mods["mm"], self.footer[:100])
        canvas.drawRightString(190 * self.mods["mm"], 10 * self.mods["mm"], f"стр. {doc.page}")
        canvas.restoreState()

    def build(self, story) -> int:
        self.doc.build(story)
        return self.doc.page

    def multi_build(self, story) -> int:
        self.doc.multiBuild(story)
        return self.doc.page

    def _decorate(self, canvas, doc):
        if doc.page == 1:
            canvas.saveState()
            canvas.setFillColor(self.mods["colors"].HexColor("#eef3ee"))
            canvas.rect(0, 0, self.mods["A4"][0], self.mods["A4"][1], fill=1, stroke=0)
            canvas.restoreState()
            return
        self._footer(canvas, doc)


def _styles(mods, scale: float = 1.0, cheat: bool = False):
    base = mods["getSampleStyleSheet"]()["Normal"]
    P = mods["ParagraphStyle"]
    body_size = (8.5 if cheat else 10) * scale
    return {
        "body": P(
            "MBody",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=body_size,
            leading=body_size * 1.42,
            spaceAfter=4 * scale,
        ),
        "small": P(
            "MSmall",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=body_size * 0.92,
            leading=body_size * 1.35,
            textColor=mods["colors"].HexColor("#555555"),
        ),
        "title": P(
            "MTitle",
            parent=base,
            fontName=mods["FONT_BOLD"],
            fontSize=(20 if cheat else 26) * scale,
            leading=(24 if cheat else 32) * scale,
            spaceAfter=8 * scale,
        ),
        "subtitle": P(
            "MSubtitle",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=(10 if cheat else 13) * scale,
            leading=(14 if cheat else 18) * scale,
            textColor=mods["colors"].HexColor("#333333"),
        ),
        "h1": P(
            "MHead1",
            parent=base,
            fontName=mods["FONT_BOLD"],
            fontSize=(11.5 if cheat else 15) * scale,
            leading=(14 if cheat else 19) * scale,
            spaceBefore=(8 if cheat else 14) * scale,
            spaceAfter=(4 if cheat else 7) * scale,
            keepWithNext=True,
        ),
        "h2": P(
            "MHead2",
            parent=base,
            fontName=mods["FONT_BOLD"],
            fontSize=(10 if cheat else 12) * scale,
            leading=(12.5 if cheat else 16) * scale,
            spaceBefore=(6 if cheat else 10) * scale,
            spaceAfter=(3 if cheat else 5) * scale,
            keepWithNext=True,
        ),
        "h3": P(
            "MHead3",
            parent=base,
            fontName=mods["FONT_BOLD"],
            fontSize=(9.5 if cheat else 10.5) * scale,
            leading=(12 if cheat else 14) * scale,
            spaceBefore=(4 if cheat else 7) * scale,
            spaceAfter=3 * scale,
            keepWithNext=True,
        ),
        "code": P(
            "MCode",
            parent=base,
            fontName="PartnerMono",
            fontSize=(7.4 if cheat else 8.2) * scale,
            leading=(9.2 if cheat else 10.2) * scale,
            leftIndent=8 * scale,
            backColor=mods["colors"].HexColor("#f2f4f7"),
            borderPadding=4 * scale,
            spaceBefore=3 * scale,
            spaceAfter=5 * scale,
        ),
        "cell": P(
            "MCell",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=(7.0 if cheat else 8.0) * scale,
            leading=(8.6 if cheat else 9.8) * scale,
        ),
        "quote": P(
            "MQuote",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=body_size,
            leading=body_size * 1.4,
            leftIndent=8 * scale,
            borderPadding=6 * scale,
            backColor=mods["colors"].HexColor("#f4f7f4"),
            spaceBefore=4 * scale,
            spaceAfter=6 * scale,
        ),
        "bullet": P(
            "MBullet",
            parent=base,
            fontName=mods["FONT_NAME"],
            fontSize=body_size,
            leading=body_size * 1.4,
            leftIndent=14 * scale,
            bulletIndent=3 * scale,
            spaceAfter=2 * scale,
        ),
    }


def _flowables(md_text: str, mods, styles, table_width_mm: float):
    P = mods["Paragraph"]
    Table = mods["Table"]
    TableStyle = mods["TableStyle"]
    Spacer = mods["Spacer"]
    HRFlowable = mods["HRFlowable"]
    XPreformatted = mods["XPreformatted"]
    Image = mods["Image"]
    colors = mods["colors"]
    out = []
    lines = md_text.splitlines()
    i = 0
    para: list[str] = []
    table_rows: list[list[str]] = []

    def flush_para():
        nonlocal para
        if para:
            out.append(P(_inline(" ".join(para)), styles["body"]))
            para = []

    def flush_table():
        nonlocal table_rows
        if not table_rows:
            return
        cols = max(len(r) for r in table_rows)
        rows = []
        for row in table_rows:
            row = row + [""] * (cols - len(row))
            rows.append([P(_inline(c), styles["cell"]) for c in row])
        table = Table(
            rows,
            repeatRows=1,
            colWidths=[table_width_mm * mods["mm"] / cols] * cols,
            hAlign="LEFT",
        )
        table.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), mods["FONT_NAME"]),
                    ("FONTNAME", (0, 0), (-1, 0), mods["FONT_BOLD"]),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef3ee")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d1c9")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        out.extend([table, Spacer(1, 6)])
        table_rows = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            flush_para()
            flush_table()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            if code:
                out.append(XPreformatted("\n".join(code), styles["code"]))
                out.append(Spacer(1, 4))
            i += 1
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            cells = _split_table_row(stripped)
            if _is_table_separator(cells):
                i += 1
                continue
            table_rows.append(cells)
            i += 1
            continue

        if table_rows:
            flush_table()

        image = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", stripped)
        if image:
            flush_para()
            alt, src = image.group(1), image.group(2)
            path = (ROOT / src).resolve() if not pathlib.Path(src).is_absolute() else pathlib.Path(src)
            if path.is_file():
                img = mods["ImageReader"](str(path))
                iw, ih = img.getSize()
                width = table_width_mm * mods["mm"]
                out.append(Image(str(path), width=width, height=width * ih / iw))
                out.append(Spacer(1, 4))
            else:
                out.append(P(f"[изображение: {alt or src}]", styles["small"]))
            i += 1
            continue

        if stripped.startswith(">"):
            flush_para()
            quote_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            text = " ".join(x for x in quote_lines if x)
            if text:
                out.append(P(_inline(text), styles["quote"]))
            continue

        if stripped in ("---", "***", "___"):
            flush_para()
            out.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#c9d1c9")))
            out.append(Spacer(1, 4))
            i += 1
            continue

        if stripped.startswith("### "):
            flush_para()
            out.append(P(_inline(stripped[4:]), styles["h2"]))
            i += 1
            continue
        if stripped.startswith("## "):
            flush_para()
            out.append(P(_inline(stripped[3:]), styles["h1"]))
            i += 1
            continue
        if stripped.startswith("# "):
            flush_para()
            out.append(P(_inline(stripped[2:]), styles["h1"]))
            i += 1
            continue

        bullet = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if bullet:
            flush_para()
            indent = len(bullet.group(1)) // 2
            marker = bullet.group(2)
            content = bullet.group(3)
            if marker in ("-", "*") and content.startswith("[") and "]" in content:
                mark, rest = content[1:].split("]", 1)
                symbol = "☑" if mark.strip().lower() == "x" else "☐"
                content = rest.strip()
                bullet_text = symbol
            elif marker in ("-", "*"):
                bullet_text = "•"
            else:
                bullet_text = marker
            style = mods["ParagraphStyle"](
                f"MBullet{indent}",
                parent=styles["bullet"],
                leftIndent=(14 + indent * 10) * (1.0),
            )
            out.append(P(_inline(content), style, bulletText=bullet_text))
            i += 1
            continue

        if stripped == "":
            flush_para()
            i += 1
            continue

        para.append(stripped)
        i += 1

    flush_para()
    flush_table()
    return out


def _cover_story(manual: Manual, mods, styles, mods_extra: dict) -> list:
    P = mods["Paragraph"]
    Spacer = mods["Spacer"]
    Table = mods["Table"]
    TableStyle = mods["TableStyle"]
    PageBreak = mods["PageBreak"]
    package = "Партнер кодер" if manual.spec.audience == "client" else "Партнер · вендорский комплект"
    rows = [
        ["Поле", "Значение"],
        ["Роль", manual.audience],
        ["Версия", manual.version or "1.0"],
        ["Дата", manual.meta.get("Дата", "")],
        ["Статус", manual.status],
        ["Пакет", package],
    ]
    table = Table([[P(_inline(c), styles["cell"]) for c in row] for row in rows], colWidths=[38 * mods["mm"], 120 * mods["mm"]])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), mods["colors"].HexColor("#dbe7db")),
                ("GRID", (0, 0), (-1, -1), 0.5, mods["colors"].HexColor("#b8c8b8")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    subtitle = (
        "Партнер кодер · профессиональное руководство"
        if manual.spec.audience == "client"
        else "Партнер · вендорский комплект"
    )
    return [
        Spacer(1, 45 * mods["mm"]),
        P(manual.title, styles["title"]),
        Spacer(1, 4 * mods["mm"]),
        P(subtitle, styles["subtitle"]),
        Spacer(1, 14 * mods["mm"]),
        table,
        Spacer(1, 12 * mods["mm"]),
        P(
            "Документ подготовлен по источникам репозитория «Партнер» v1.3.0. "
            "Он не является юридической или налоговой консультацией. "
            "PDF не подписан; юридическую силу подтверждает юрист клиента.",
            styles["small"],
        ),
        PageBreak(),
    ]


def build_manual_pdf(manual: Manual, out_path: pathlib.Path) -> int:
    mods = _pdf_modules()
    styles = _styles(mods)
    brand = "Партнер кодер" if manual.spec.audience == "client" else "Партнер · вендор"
    doc = _ManualDoc(mods, out_path, manual.title, f"{manual.title} · {brand}")
    story = _cover_story(manual, mods, styles, {})
    toc_title = mods["ParagraphStyle"]("MTocTitle", parent=styles["h1"])
    story.append(mods["Paragraph"]("Содержание", toc_title))
    story.append(doc.toc)
    story.append(mods["PageBreak"]())
    story.extend(_flowables(_body_text(manual), mods, styles, 170))
    pages = doc.multi_build(story)
    return pages


def build_cheatsheet_pdf(manual: Manual, out_path: pathlib.Path) -> int:
    mods = _pdf_modules()
    P = mods["Paragraph"]
    Spacer = mods["Spacer"]
    for scale in (1.18, 1.08, 1.0, 0.92, 0.85, 0.78):
        styles = _styles(mods, scale=scale, cheat=True)
        doc = mods["SimpleDocTemplate"](
            str(out_path),
            pagesize=mods["A4"],
            leftMargin=12 * mods["mm"],
            rightMargin=12 * mods["mm"],
            topMargin=10 * mods["mm"],
            bottomMargin=10 * mods["mm"],
            title=manual.title,
            author="Партнер",
        )
        story = [
            P(manual.title, styles["title"]),
            P("Партнер кодер · одна страница", styles["subtitle"]),
            Spacer(1, 3 * mods["mm"]),
        ]

        def footer(canvas, d):
            canvas.saveState()
            canvas.setFont(mods["FONT_NAME"], 7)
            canvas.setFillColor(mods["colors"].HexColor("#666666"))
            canvas.drawString(12 * mods["mm"], 6 * mods["mm"], "Партнер кодер · шпаргалка")
            canvas.drawRightString(198 * mods["mm"], 6 * mods["mm"], f"стр. {d.page}")
            canvas.restoreState()

        story.extend(_flowables(_body_text(manual), mods, styles, 186))
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        pages = doc.page
        if pages == 1:
            return pages
    raise RuntimeError(f"шпаргалка не помещается на одну страницу: {manual.spec.source}")


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def build_manual_docx(manual: Manual, out_path: pathlib.Path) -> int:
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor
    except ImportError as err:  # pragma: no cover
        raise SystemExit(f"нужен python-docx: pip install -e '.[docs]' ({err})")

    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(2)
    section.bottom_margin = Cm(2)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.2)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(6)

    for name, size in (("Heading 1", 15), ("Heading 2", 12.5), ("Heading 3", 11)):
        style = doc.styles[name]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0x1A, 0x1D, 0x21)

    # Обложка
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_run = title_p.add_run(manual.title)
    title_run.bold = True
    title_run.font.size = Pt(24)
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub_run = sub.add_run("Партнер кодер · профессиональное руководство")
    sub_run.font.size = Pt(12)
    sub_run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

    table = doc.add_table(rows=0, cols=2)
    table.style = "Table Grid"
    for key, value in (
        ("Роль", manual.audience),
        ("Версия", manual.version or "1.0"),
        ("Дата", manual.meta.get("Дата", "")),
        ("Статус", manual.status),
        ("Пакет", "Партнер кодер" if manual.spec.audience == "client" else "Партнер · вендорский комплект"),
    ):
        cells = table.add_row().cells
        cells[0].text = key
        cells[1].text = value
        cells[0].paragraphs[0].runs[0].bold = True

    doc.add_paragraph(
        "Документ подготовлен по источникам репозитория «Партнер» v1.3.0. "
        "Он не является юридической или налоговой консультацией. "
        "PDF не подписан; юридическую силу подтверждает юрист клиента."
    ).runs[0].font.size = Pt(9)
    doc.add_page_break()

    # Оглавление (поле Word; обновится при открытии)
    doc.add_heading("Содержание", level=1)
    toc_p = doc.add_paragraph()
    run = toc_p.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = 'TOC \\o "1-2" \\h \\z \\u'
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_text = OxmlElement("w:t")
    fld_text.text = "Оглавление обновится при открытии документа (F9)."
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_text)
    run._r.append(fld_end)
    settings = doc.settings.element
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    settings.append(update)
    doc.add_page_break()

    _docx_body(doc, _body_text(manual), qn, OxmlElement, Pt, RGBColor)

    # Колонтитул с номером страницы
    footer_p = section.footer.paragraphs[0]
    footer_p.text = "Партнер кодер · "
    run = footer_p.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_end)

    doc.save(out_path)
    return 1


def _docx_add_inline(paragraph, text: str, qn, OxmlElement, Pt, RGBColor) -> None:
    token = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")
    pos = 0
    for match in token.finditer(text):
        if match.start() > pos:
            paragraph.add_run(text[pos : match.start()])
        chunk = match.group(0)
        if chunk.startswith("**") and chunk.endswith("**"):
            run = paragraph.add_run(chunk[2:-2])
            run.bold = True
        elif chunk.startswith("`") and chunk.endswith("`"):
            run = paragraph.add_run(chunk[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9)
        else:
            label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", chunk).groups()
            run = paragraph.add_run(label)
            run.font.color.rgb = RGBColor(0x0B, 0x62, 0xC4)
            run.underline = True
            # python-docx не создает внешнюю ссылку без relationship; оставляем URL рядом.
            if url and not url.startswith("#"):
                paragraph.add_run(f" ({url})").font.size = Pt(8)
        pos = match.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _docx_shade(cell, fill: str, OxmlElement, qn) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _docx_shade_paragraph(paragraph, fill: str, OxmlElement, qn) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    p_pr.append(shd)


def _docx_body(doc, md_text: str, qn, OxmlElement, Pt, RGBColor) -> None:
    lines = md_text.splitlines()
    i = 0
    para: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if para:
            p = doc.add_paragraph()
            _docx_add_inline(p, " ".join(para), qn, OxmlElement, Pt, RGBColor)
            para = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run("\n".join(code))
            run.font.name = "Consolas"
            run.font.size = Pt(8.5)
            _docx_shade_paragraph(p, "F2F4F7", OxmlElement, qn)
            i += 1
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = _split_table_row(lines[i].strip())
                if not _is_table_separator(cells):
                    rows.append(cells)
                i += 1
            if rows:
                cols = max(len(r) for r in rows)
                table = doc.add_table(rows=0, cols=cols)
                table.style = "Table Grid"
                for r_idx, row in enumerate(rows):
                    cells = table.add_row().cells
                    for c_idx in range(cols):
                        value = row[c_idx] if c_idx < len(row) else ""
                        p = cells[c_idx].paragraphs[0]
                        _docx_add_inline(p, value, qn, OxmlElement, Pt, RGBColor)
                        if r_idx == 0:
                            for run in p.runs:
                                run.bold = True
                            _docx_shade(cells[c_idx], "EEF3EE", OxmlElement, qn)
                doc.add_paragraph()
            continue

        if stripped.startswith(">"):
            flush_para()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip(">").strip())
                i += 1
            text = " ".join(x for x in quote if x)
            if text:
                table = doc.add_table(rows=1, cols=1)
                table.style = "Table Grid"
                cell = table.cell(0, 0)
                _docx_shade(cell, "F4F7F4", OxmlElement, qn)
                _docx_add_inline(cell.paragraphs[0], text, qn, OxmlElement, Pt, RGBColor)
                doc.add_paragraph()
            continue

        if stripped in ("---", "***", "___"):
            flush_para()
            p = doc.add_paragraph()
            p.alignment = 1
            p.add_run("—" * 24).font.color.rgb = RGBColor(0xC9, 0xD1, 0xC9)
            i += 1
            continue

        if stripped.startswith("### "):
            flush_para()
            doc.add_heading(stripped[4:], level=3)
            i += 1
            continue
        if stripped.startswith("## "):
            flush_para()
            doc.add_heading(stripped[3:], level=2)
            i += 1
            continue
        if stripped.startswith("# "):
            flush_para()
            doc.add_heading(stripped[2:], level=1)
            i += 1
            continue

        bullet = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if bullet:
            flush_para()
            marker, content = bullet.group(2), bullet.group(3)
            if marker in ("-", "*") and content.startswith("[") and "]" in content:
                mark, rest = content[1:].split("]", 1)
                content = ("☑ " if mark.strip().lower() == "x" else "☐ ") + rest.strip()
                style = "List Bullet"
            else:
                style = "List Bullet" if marker in ("-", "*") else "List Number"
            p = doc.add_paragraph(style=style)
            _docx_add_inline(p, content, qn, OxmlElement, Pt, RGBColor)
            i += 1
            continue

        if stripped == "":
            flush_para()
            i += 1
            continue

        para.append(stripped)
        i += 1

    flush_para()


# ---------------------------------------------------------------------------
# Проверки, манифест, сборка набора
# ---------------------------------------------------------------------------


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _project_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return match.group(1) if match else "0"


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def check_manuals(manuals: list[Manual]) -> list[str]:
    errors: list[str] = []
    for manual in manuals:
        rel = manual.spec.source
        if manual.status.lower() != "approved":
            errors.append(f"{rel}: статус не approved: {manual.status!r}")
        for key in ("Версия", "Дата", "Аудитория", "Статус"):
            if not manual.meta.get(key):
                errors.append(f"{rel}: нет поля {key}")
        if manual.spec.kind == "cheatsheet" and "одна страница" not in manual.meta.get("Формат", "").lower():
            errors.append(f"{rel}: у шпаргалки нет строки «Формат | одна страница A4»")
        # Ссылки на относительные .md
        for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", manual.text):
            target = match.group(1).split("#", 1)[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            resolved = (manual.path.parent / target).resolve()
            if not resolved.is_file():
                errors.append(f"{rel}: битая ссылка {target}")
            if manual.spec.audience == "client" and "11-manuals/vendor/" in resolved.as_posix():
                errors.append(f"{rel}: клиентский документ ссылается на vendor/{target}")
    return errors


def _build_set(out: pathlib.Path, manuals: list[Manual], check: bool) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    vendor_dir = out / "vendor"
    artifacts = []
    for manual in manuals:
        target_dir = vendor_dir if manual.spec.audience == "vendor" else out
        target_dir.mkdir(parents=True, exist_ok=True)
        for fmt in manual.spec.formats:
            name = f"{manual.spec.artifact}.{fmt}"
            path = target_dir / name
            if fmt == "pdf":
                pages = (
                    build_cheatsheet_pdf(manual, path)
                    if manual.spec.kind == "cheatsheet"
                    else build_manual_pdf(manual, path)
                )
                if manual.spec.kind == "cheatsheet" and pages != 1:
                    raise RuntimeError(f"{manual.spec.artifact}: {pages} страниц вместо одной")
            elif fmt == "docx":
                build_manual_docx(manual, path)
                pages = None
            else:
                raise ValueError(f"неизвестный формат {fmt}")
            artifacts.append(
                {
                    "path": path.relative_to(out).as_posix(),
                    "audience": manual.spec.audience,
                    "format": fmt,
                    "source": manual.spec.source,
                    "source_sha256": _sha256(manual.path),
                    "sha256": _sha256(path),
                    "bytes": path.stat().st_size,
                    "pages": pages,
                    "role": manual.audience,
                    "version": manual.version,
                    "status": manual.status,
                }
            )
    return {"artifacts": artifacts}


def _client_zip(out: pathlib.Path, artifacts: list[dict]) -> dict:
    path = out / CLIENT_ZIP_NAME
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in artifacts:
            if item["audience"] != "client":
                continue
            src = out / item["path"]
            zf.write(src, arcname=src.name)
    names = zipfile.ZipFile(path).namelist()
    if any("vendor" in n.lower() for n in names):
        raise RuntimeError("вендорский файл попал в клиентский ZIP")
    return {"path": path.name, "sha256": _sha256(path), "bytes": path.stat().st_size, "files": len(names)}


def _manifest(out: pathlib.Path, artifacts: list[dict], client_zip: dict) -> dict:
    sources = []
    for manual in (_read_manual(spec) for spec in MANUALS):
        sources.append(
            {
                "path": manual.spec.source,
                "sha256": _sha256(manual.path),
                "title": manual.title,
                "role": manual.audience,
                "version": manual.version,
                "status": manual.status,
            }
        )
    return {
        "package": "Партнер кодер",
        "product": "Партнер",
        "version": _project_version(),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        "source_root": "docs/11-manuals",
        "client_archive": client_zip,
        "vendor_excluded_from_client": True,
        "artifacts": artifacts,
        "sources": sources,
    }


def _check_docs_site() -> list[str]:
    errors: list[str] = []
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import build_docs_site  # noqa: WPS433
    except Exception as err:  # pragma: no cover
        return [f"docs-site: не удалось импортировать build_docs_site: {err}"]
    with tempfile.TemporaryDirectory(prefix="partner-docs-") as tmp:
        build_docs_site.build(ROOT, pathlib.Path(tmp))
        vendor_pages = list(pathlib.Path(tmp).glob("*11-manuals__vendor*"))
        if vendor_pages:
            errors.append("docs-site: вендорские руководства попали в публикацию")
    return errors


def build(out: pathlib.Path, check: bool = False) -> int:
    manuals = [_read_manual(spec) for spec in MANUALS]
    errors = check_manuals(manuals)
    if check:
        errors.extend(_check_docs_site())
    if errors:
        for err in errors:
            print(f"ОШИБКА: {err}", file=sys.stderr)
        return 1

    if check:
        with tempfile.TemporaryDirectory(prefix="partner-manuals-") as tmp:
            tmp_path = pathlib.Path(tmp)
            result = _build_set(tmp_path, manuals, check=True)
            client_zip = _client_zip(tmp_path, result["artifacts"])
            manifest = _manifest(tmp_path, result["artifacts"], client_zip)
            (tmp_path / "MANIFEST.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(
                f"manuals check: {len(result['artifacts'])} артефактов, "
                f"{len(manifest['sources'])} источников, клиентский ZIP {client_zip['files']} файлов → OK"
            )
        return 0

    # Удаляем только артефакты прошлой сборки, не трогаем README и архив.
    patterns = ("Партнер_Кодер_*.pdf", "Партнер_Кодер_*.docx", "Партнер_Суперадминистратор*.pdf", CLIENT_ZIP_NAME)
    for pattern in patterns:
        for old in out.glob(pattern):
            if old.is_file():
                old.unlink()
    if (out / "vendor").exists():
        shutil.rmtree(out / "vendor")

    result = _build_set(out, manuals, check=False)
    client_zip = _client_zip(out, result["artifacts"])
    manifest = _manifest(out, result["artifacts"], client_zip)
    (out / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"manuals: {len(result['artifacts'])} артефактов, "
        f"{len(manifest['sources'])} источников → {out}"
    )
    for item in result["artifacts"]:
        print(f"  {item['audience']:6} {item['format']:4} {item['path']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Сборка руководств «Партнер кодер»")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="каталог артефактов")
    ap.add_argument("--check", action="store_true", help="только проверить во временном каталоге")
    args = ap.parse_args(argv)
    return build(pathlib.Path(args.out).resolve(), check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
