 #!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
image_extractor.py

Извлечение изображений/графиков из PDF и сопоставление их с подписями
("Рис. N: ...") из текста документа. Не использует vision-модель —
только эмбеддед-изображения из PDF + текстовые подписи рядом с ними.
"""

import re
from pathlib import Path
from typing import Dict, List

try:
    import PyPDF2
    PYPDF2_AVAILABLE = True
except ImportError:
    PYPDF2_AVAILABLE = False


class ImageExtractor:
    """
    Извлекает изображения из PDF и сопоставляет их с подписями из текста.
    """

    CAPTION_PATTERNS = [
        r'Рис(?:унок|\.)\s*\d+[.:]?\s*[—\-–]?\s*(.+?)(?:\n|$)',
        r'Figure\s*\d+[.:]?\s*[—\-–]?\s*(.+?)(?:\n|$)',
    ]

    MIN_IMAGE_BYTES = 15_000  # отсекаем мелкие иконки/фрагменты схем, оставляем настоящие рисунки/графики

    def __init__(self, output_dir: str):
        """
        Args:
            output_dir: папка, куда сохранять извлечённые изображения
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def extract_images(self, pdf_path: str, doc_id: str, full_text: str = "") -> List[Dict]:
        """
        Извлечь изображения из PDF и сопоставить их с подписями.

        Returns:
            список dict вида {'image_path': str, 'caption': str, 'context': str}
        """
        if not PYPDF2_AVAILABLE:
            print("   PyPDF2 недоступен, извлечение изображений пропущено")
            return []

        captions = self._extract_captions(full_text)
        images_info = self._extract_images_from_pdf(pdf_path, doc_id)

        result = []
        for i, img in enumerate(images_info):
            caption = captions[i] if i < len(captions) else f"Рисунок {i + 1} (без подписи в тексте)"
            result.append({
                'image_path': img['path'],
                'caption': caption,
                'context': caption,
                'source_page': str(img['page'] + 1),  # page в PyPDF2 0-indexed, приводим к человеческой нумерации
            })

        return result

    def _extract_captions(self, text: str) -> List[str]:
        """Найти все подписи к рисункам в тексте, в порядке появления."""
        captions = []
        for pattern in self.CAPTION_PATTERNS:
            for match in re.finditer(pattern, text, flags=re.IGNORECASE):
                caption_text = match.group(1).strip()
                caption_text = re.sub(r'\s+', ' ', caption_text)
                # Убрать мусорные символы в начале (частый артефакт двухколоночных PDF:
                # текст соседней колонки иногда попадает перед реальным началом подписи)
                caption_text = re.sub(r'^[\s,;:.\)\]\-–—]+', '', caption_text)
                if caption_text and len(caption_text) > 3:
                    captions.append(caption_text[:300])

        return captions

    def _extract_images_from_pdf(self, pdf_path: str, doc_id: str) -> List[Dict]:
        """
        Извлечь эмбеддед-изображения из PDF через pypdf/PyPDF2 page.images API.
        """
        saved = []

        try:
            with open(pdf_path, 'rb') as f:
                reader = PyPDF2.PdfReader(f)

                img_index = 0
                for page_num, page in enumerate(reader.pages):
                    try:
                        page_images = page.images
                    except Exception:
                        page_images = []

                    for image_file in page_images:
                        try:
                            # Отсекаем мелкие фрагменты (иконки, части векторных схем) —
                            # настоящие рисунки/графики почти всегда крупнее.
                            if len(image_file.data) < self.MIN_IMAGE_BYTES:
                                continue

                            ext = Path(image_file.name).suffix or '.png'
                            out_name = f"{doc_id}_{img_index}{ext}"
                            out_path = self.output_dir / out_name

                            with open(out_path, 'wb') as img_f:
                                img_f.write(image_file.data)

                            saved.append({'path': str(out_path), 'page': page_num})
                            img_index += 1
                        except Exception as e:
                            print(f"   Не удалось сохранить изображение: {e}")
                            continue

        except Exception as e:
            print(f"   Ошибка извлечения изображений из PDF: {e}")

        return saved