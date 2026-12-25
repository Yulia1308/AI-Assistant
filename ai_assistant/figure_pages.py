"""
Извлечение рисунков по страницам PDF.

Подпись рисунка берётся только из строки, которая начинается с "Рис. N." (или
"Рисунок N", "Figure N", "Fig. N"), а не из упоминаний в теле текста. Картинка -
это фрагмент страницы с графикой и подписью, поэтому рисунок и подпись всегда
взяты с одной страницы и не могут разойтись.
"""

import re
from pathlib import Path
from typing import Dict, List, Optional

try:
    import pymupdf as fitz
except ImportError:
    try:
        import fitz
    except ImportError:
        fitz = None

CAPTION_RE = re.compile(
    r'^\s*(?:Рис(?:унок|\.)|Figure|Fig\.)\s*(\d+(?:[.\-]\d+)*)\s*[.:—–\-]\s*(\S.{6,})$'
)
ZOOM = 1.6
PAD = 10
MIN_GRAPHICS = 15  # число векторных элементов, начиная с которого страница считается графической


def available() -> bool:
    return fitz is not None


def _captions_on_page(page) -> List[Dict]:
    """Подписи страницы с их положением: [{'text', 'number', 'rect'}]."""
    found = []
    for block in page.get_text('dict').get('blocks', []):
        lines = block.get('lines', [])
        for i, line in enumerate(lines):
            text = ''.join(s['text'] for s in line['spans']).strip()
            m = CAPTION_RE.match(text)
            if not m:
                continue
            caption = text
            rect = fitz.Rect(line['bbox'])
            # Продолжение подписи на следующей строке того же блока
            if not text.endswith('.') and i + 1 < len(lines):
                nxt = ''.join(s['text'] for s in lines[i + 1]['spans']).strip()
                if nxt and not CAPTION_RE.match(nxt):
                    caption += ' ' + nxt
                    rect |= fitz.Rect(lines[i + 1]['bbox'])
            caption = re.sub(r'\s+', ' ', caption)[:250]
            found.append({'text': caption, 'number': m.group(1), 'rect': rect})
    return found


def _graphics_rect(page, y_limit: float) -> Optional['fitz.Rect']:
    """Объединённый прямоугольник картинок и векторной графики выше y_limit
    (то есть выше самой нижней подписи): таблицы и текст под подписью не берутся."""
    rects = []
    try:
        for info in page.get_image_info():
            rects.append(fitz.Rect(info['bbox']))
    except Exception:
        pass
    try:
        for d in page.get_drawings():
            rects.append(fitz.Rect(d['rect']))
    except Exception:
        pass
    pr = page.rect
    kept = []
    for r in rects:
        # колонтитулы (верх и низ страницы) не берём
        if r.y1 < pr.y0 + 55 or r.y0 > pr.y1 - 45:
            continue
        # всё, что начинается ниже самой нижней подписи, к этим рисункам не относится
        if r.y0 >= y_limit:
            continue
        kept.append(r)
    if not kept:
        return None
    total = kept[0]
    for r in kept[1:]:
        total |= r
    return total


def extract_page_figures(pdf_path: str, doc_id: str, out_dir: str) -> List[Dict]:
    """
    Для каждой страницы с подписью рисунка и графикой сохранить фрагмент страницы
    и вернуть записи [{'image_path','caption','context','source_page'}].
    """
    if fitz is None:
        raise RuntimeError('Нужен pymupdf: pip install pymupdf')

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    result = []

    doc = fitz.open(pdf_path)
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            captions = _captions_on_page(page)
            if not captions:
                continue

            y_limit = max(c['rect'].y1 for c in captions)
            graphics = _graphics_rect(page, y_limit)
            has_images = bool(page.get_images())
            if graphics is None or (not has_images and len(page.get_drawings()) < MIN_GRAPHICS):
                continue

            clip = fitz.Rect(graphics)
            for c in captions:
                clip |= c['rect']
            # снизу запас под вторую строку подписи
            clip = fitz.Rect(clip.x0 - PAD, clip.y0 - PAD, clip.x1 + PAD, min(clip.y1, y_limit) + 22) & page.rect

            pix = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=clip)
            name = f'{doc_id}_p{page_index + 1}.jpg'
            pix.save(str(out / name), jpg_quality=78)
            image_path = str(out / name)

            for c in captions:
                result.append({
                    'image_path': image_path,
                    'caption': c['text'],
                    'context': c['text'],
                    'source_page': str(page_index + 1),
                })
    finally:
        doc.close()
    return result
