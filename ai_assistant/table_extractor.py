#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
table_extractor.py

Достаёт таблицы из PDF средствами PyMuPDF и превращает их в текст, который
понимает языковая модель при извлечении режимов напыления.

Зачем: обычное чтение текста страницы (PyPDF2) склеивает колонки таблицы в
одну строку, и модель теряет связь «колонка -> режим» (так терялись 8 из 9
режимов таблицы с дистанцией и током). Здесь таблица читается по координатам
слов, поэтому числа и десятичные запятые остаются на своих местах
(ячейки PyMuPDF для этого не годятся: он отрывает запятую от числа).

Используется ТОЛЬКО для извлечения режимов; индексация текста и формул
не меняется. Если PyMuPDF недоступен или страница не читается, функции
возвращают пустой результат и ничего не ломают.
"""

from pathlib import Path
from typing import Dict, List, Tuple

try:
    import pymupdf as _pymupdf
except ImportError:  # старые версии PyMuPDF
    try:
        import fitz as _pymupdf
    except ImportError:
        _pymupdf = None

MAX_TABLE_CHARS = 4000     # длинные таблицы режем, чтобы не раздувать запрос к модели
MIN_ROWS = 2
MIN_COLS = 2
COLUMN_GAP = 5.0           # точки PDF: зазор между словами больше этого — новая колонка
ROW_TOLERANCE = 3.0        # точки PDF: слова с близкой вертикальной координатой — одна строка


def _table_to_text(page, table) -> str:
    """Строки таблицы по координатам слов: слова строки через ' | '."""
    words = page.get_text("words", clip=table.bbox)
    rows: List[List] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if rows and abs(rows[-1][0] - yc) < ROW_TOLERANCE:
            rows[-1][1].append(w)
        else:
            rows.append([yc, [w]])
    lines = []
    for _, ws in rows:
        ws.sort(key=lambda w: w[0])
        parts = [ws[0][4]]
        for prev, cur in zip(ws, ws[1:]):
            # маленький зазор — слова одной ячейки, большой — граница колонок
            parts.append(" " if cur[0] - prev[2] < COLUMN_GAP else " | ")
            parts.append(cur[4])
        lines.append("".join(parts))
    return "\n".join(lines)


def extract_tables_by_page(pdf_path) -> Dict[int, List[str]]:
    """{номер_страницы (с 1): [текст_таблицы, ...]}. Пусто, если таблиц нет или PyMuPDF недоступен."""
    if _pymupdf is None:
        return {}
    result: Dict[int, List[str]] = {}
    try:
        doc = _pymupdf.open(str(pdf_path))
    except Exception:
        return {}
    try:
        for index, page in enumerate(doc):
            try:
                tables = page.find_tables().tables
            except Exception:
                continue
            texts = []
            for table in tables:
                try:
                    rows = table.extract()
                    if len(rows) < MIN_ROWS or (rows and len(rows[0]) < MIN_COLS):
                        continue
                    text = _table_to_text(page, table).strip()
                except Exception:
                    continue
                if text:
                    texts.append(text[:MAX_TABLE_CHARS])
            if texts:
                result[index + 1] = texts
    finally:
        doc.close()
    return result


def merge_tables_into_pages(page_texts: List[Tuple[int, str]],
                            tables: Dict[int, List[str]]) -> List[Tuple[int, str]]:
    """К тексту каждой страницы дописывает блоки «ТАБЛИЦА (стр. N)» с таблицами этой страницы."""
    if not tables:
        return page_texts
    merged = []
    for page_no, text in page_texts:
        extra = tables.get(page_no)
        if extra:
            blocks = "\n\n".join(
                f"ТАБЛИЦА (стр. {page_no}), колонки разделены знаком |:\n{t}" for t in extra
            )
            text = f"{text}\n\n{blocks}"
        merged.append((page_no, text))
    return merged


def pages_with_tables(pdf_path, page_texts: List[Tuple[int, str]]) -> List[Tuple[int, str]]:
    """Удобная обёртка: для PDF добавить таблицы, для остальных форматов вернуть как есть."""
    if str(pdf_path).lower().endswith(".pdf"):
        return merge_tables_into_pages(page_texts, extract_tables_by_page(Path(pdf_path)))
    return page_texts
