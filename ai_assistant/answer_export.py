#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
answer_export.py

Сохранение ответа ассистента в Word: вопрос, ответ, список источников и рисунки из статей.
Ответ GigaChat из общих знаний сохраняется с пометкой, что это не по загруженным статьям.
"""

import io
import os
import re
from datetime import date
from typing import Dict, List, Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor

GENERAL_NOTE = 'Ответ GigaChat из общих знаний, не из загруженных статей. Требует проверки.'


def style_document(doc) -> None:
    """Единый вид: чёрные заголовки вместо синих по умолчанию, шрифт Calibri."""
    doc.styles['Normal'].font.name = 'Calibri'
    doc.styles['Normal'].font.size = Pt(11)
    for name in ('Title', 'Heading 1', 'Heading 2', 'Heading 3', 'Heading 4'):
        try:
            st = doc.styles[name]
        except KeyError:
            continue
        st.font.name = 'Calibri'
        st.font.color.rgb = RGBColor(0, 0, 0)
        rpr = st.element.get_or_add_rPr()
        for c in rpr.findall('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}color'):
            for attr in list(c.attrib):
                if attr.endswith('themeColor') or attr.endswith('themeShade') or attr.endswith('themeTint'):
                    del c.attrib[attr]


def add_figure(doc, path, caption: str, width_cm: float = 14) -> None:
    """Рисунок по центру, подпись под ним по центру курсивом."""
    if path:
        try:
            doc.add_picture(path, width=Cm(width_cm))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        except Exception:
            path = None
    caption = (caption or '').strip()
    if caption or not path:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(caption or 'Рисунок из статьи (файл недоступен)')
        run.italic = True
        run.font.size = Pt(9.5)


def _plain(text: str) -> str:
    return re.sub(r'\*\*(.+?)\*\*', r'\1', text)


_SEP_RE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')


def split_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [_plain(re.sub(r'\s+', ' ', re.sub(r'<br\s*/?>', ' ', c.strip(), flags=re.I))) for c in s.split('|')]


def extract_tables(text: str) -> List[List[List[str]]]:
    """Таблицы markdown из текста ответа: список таблиц, каждая - список строк (первая строка - заголовок)."""
    tables, cur = [], []
    for raw in (text or '').split('\n') + ['']:
        line = raw.strip()
        if line.startswith('|') and line.count('|') >= 2:
            if _SEP_RE.match(line):
                continue
            cur.append(split_row(line))
        else:
            if len(cur) >= 2:
                tables.append(cur)
            cur = []
    return tables


def _add_table(doc, rows: List[List[str]]) -> None:
    width = max(len(r) for r in rows)
    t = doc.add_table(rows=0, cols=width)
    t.style = 'Table Grid'
    for i, r in enumerate(rows):
        cells = t.add_row().cells
        for j in range(width):
            cells[j].text = r[j] if j < len(r) else ''
            if i == 0:
                for run in cells[j].paragraphs[0].runs:
                    run.bold = True


def _add_answer_text(doc, text: str) -> None:
    lines = (text or '').split('\n')
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.strip().startswith('|') and line.count('|') >= 2:
            block = []
            while i < len(lines) and lines[i].strip().startswith('|') and lines[i].count('|') >= 2:
                if not _SEP_RE.match(lines[i].strip()):
                    block.append(split_row(lines[i]))
                i += 1
            if len(block) >= 2:
                _add_table(doc, block)
                continue
            for r in block:
                doc.add_paragraph(' | '.join(r))
            continue
        i += 1
        if not line.strip():
            continue
        m = re.match(r'^\s*(#{1,6})\s+(.*)$', line)
        if m:
            doc.add_heading(_plain(m.group(2)), level=min(len(m.group(1)) + 1, 4))
        elif re.match(r'^\s*[-*•]\s+', line):
            doc.add_paragraph(_plain(re.sub(r'^\s*[-*•]\s+', '', line)), style='List Bullet')
        elif re.match(r'^\s*\d+[.)]\s+', line):
            doc.add_paragraph(_plain(re.sub(r'^\s*\d+[.)]\s+', '', line)), style='List Number')
        else:
            doc.add_paragraph(_plain(line))


def build_answer_docx(question: str, answer: str, sources: Optional[List[Dict]] = None,
                      figures: Optional[List[Dict]] = None, general: bool = False,
                      images_dir: Optional[str] = None) -> bytes:
    doc = Document()
    style_document(doc)

    doc.add_heading('Ответ ассистента', level=1)
    doc.add_paragraph(f'Дата: {date.today().strftime("%d.%m.%Y")}')

    doc.add_heading('Вопрос', level=2)
    doc.add_paragraph(question or '')

    doc.add_heading('Ответ', level=2)
    if general:
        p = doc.add_paragraph()
        p.add_run(GENERAL_NOTE).italic = True
    _add_answer_text(doc, answer)

    figs = figures or []
    if figs:
        doc.add_heading('Иллюстрации из статей', level=2)
        for f in figs:
            path = None
            if images_dir and f.get('image_path'):
                name = os.path.basename(str(f['image_path']).replace('\\', '/'))
                cand = os.path.join(images_dir, name)
                if os.path.isfile(cand):
                    path = cand
            add_figure(doc, path, f.get('caption'), 14)

    srcs = sources or []
    if srcs:
        doc.add_heading('Источники', level=2)
        for s in srcs:
            doc.add_paragraph(f'[{s.get("source_num", "")}] {s.get("citation", "")}')

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


ORIGIN_NOTES = {'gigachat': GENERAL_NOTE, 'advisor': 'Пояснение советника по результату подбора режима: числа взяты из расчёта.'}


def build_conversation_docx(title: str, messages: List[Dict], images_dir: Optional[str] = None) -> bytes:
    """Вся беседа одним документом: вопросы и ответы по порядку, с пометкой, откуда каждый ответ."""
    doc = Document()
    style_document(doc)
    doc.add_heading(title or 'Беседа с ассистентом', level=1)
    doc.add_paragraph(f'Дата: {date.today().strftime("%d.%m.%Y")}')
    sources_all: List[Dict] = []
    n = 0
    for m in messages:
        if m.get('role') == 'user':
            n += 1
            doc.add_heading(f'Вопрос {n}', level=2)
            doc.add_paragraph(m.get('text') or '')
            if m.get('standalone_question') and m['standalone_question'] != m.get('text'):
                p = doc.add_paragraph()
                p.add_run('Понято как: ' + m['standalone_question']).italic = True
            continue
        doc.add_heading('Ответ', level=3)
        note = ORIGIN_NOTES.get(m.get('origin'))
        if note:
            doc.add_paragraph().add_run(note).italic = True
        _add_answer_text(doc, m.get('text') or '')
        for f in m.get('figures') or []:
            path = None
            if images_dir and f.get('image_path'):
                cand = os.path.join(images_dir, os.path.basename(str(f['image_path']).replace('\\', '/')))
                if os.path.isfile(cand):
                    path = cand
            add_figure(doc, path, f.get('caption'), 12)
        for s_ in m.get('sources') or []:
            cit = s_.get('citation', '')
            if cit and cit not in [x.get('citation') for x in sources_all]:
                sources_all.append(s_)
    if sources_all:
        doc.add_heading('Источники', level=2)
        for s_ in sources_all:
            doc.add_paragraph(s_.get('citation', ''), style='List Bullet')
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_tables_xlsx(text: str) -> bytes:
    """Таблицы из ответа в Excel: каждая таблица на своём листе."""
    tables = extract_tables(text)
    if not tables:
        raise ValueError('В ответе нет таблиц')
    try:
        import openpyxl
    except ImportError:
        raise ValueError('Для сохранения в Excel нужен пакет openpyxl (pip install openpyxl)')
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for i, rows in enumerate(tables, 1):
        ws = wb.create_sheet(f'Таблица {i}')
        for r in rows:
            row = []
            for c in r:
                try:
                    row.append(float(c.replace(',', '.').replace(' ', '')) if re.fullmatch(r'-?\d+([.,]\d+)?', c.strip()) else c)
                except ValueError:
                    row.append(c)
            ws.append(row)
        for cell in ws[1]:
            cell.font = openpyxl.styles.Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
