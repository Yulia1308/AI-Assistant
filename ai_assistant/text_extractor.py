#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
text_extractor.py

Модуль для извлечения текста из научно-технических документов:
- PDF (через PyPDF2 с аккуратной обработкой ошибок)
- DOCX (через python-docx)
- TXT / MD (с автоопределением кодировки через chardet)

Возвращает единый формат результата:
{
    'text': str,
    'metadata': {
        'pages': int | None,
        'words': int,
        'chars': int,
        'extraction_method': str,
        'quality_score': float,
        'has_images': bool,
        'file_hash': str,
        'encoding': str | None,
    },
    'success': bool,
    'error': str | None,
}
"""

from pathlib import Path
from typing import Dict, Optional, Tuple
import hashlib
from contextlib import ExitStack

import chardet

# Попытка импорта PyPDF2
try:
    import PyPDF2
    PYPDF2_AVAILABLE = True
except ImportError:
    PYPDF2_AVAILABLE = False
    print(" PyPDF2 не установлен. Для поддержки PDF используйте: pip install PyPDF2")

# Попытка импорта python-docx
try:
    import docx
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False
    print(" python-docx не установлен. Для поддержки DOCX используйте: pip install python-docx")

# Попытка импорта odfpy для ODT
try:
    from odf import text as odf_text
    from odf import teletype as odf_teletype
    from odf.opendocument import load as odf_load
    ODT_AVAILABLE = True
except ImportError:
    ODT_AVAILABLE = False
    print(" odfpy не установлен. Для поддержки ODT используйте: pip install odfpy")


class TextExtractor:
    """
    Универсальный извлекатель текста для PDF, DOCX, TXT, MD.
    """

    def __init__(self) -> None:
        # Карта поддерживаемых форматов → функция извлечения
        self.supported_formats = {
            '.pdf': self._extract_from_pdf,
            '.txt': self._extract_from_txt,
            '.md': self._extract_from_txt,
            '.docx': self._extract_from_docx,
            '.odt': self._extract_from_odt,
        }

    def extract(self, file_path: Path) -> Dict:
        """
        Основной метод.

        Args:
            file_path: путь к файлу

        Returns:
            dict c ключами:
                - text: извлечённый текст или ''
                - metadata: словарь (см. описание модуля)
                - success: bool
                - error: None или сообщение об ошибке
        """
        if not isinstance(file_path, Path):
            file_path = Path(file_path)

        if not file_path.exists():
            return self._error_result(f"Файл не найден: {file_path}")

        extension = file_path.suffix.lower()

        if extension not in self.supported_formats:
            return self._error_result(f"Неподдерживаемый формат: {extension}")

        try:
            extractor_func = self.supported_formats[extension]
            result = extractor_func(file_path)

            # Если внутренний метод уже вернул ошибку
            if not result.get('success', False):
                return result

            text = result.get('text', '')
            metadata = result.get('metadata', {})

            # Докинём общие поля: хэш, слова, символы
            file_hash = self._calculate_hash(file_path)
            words = len(text.split()) if text else 0
            chars = len(text) if text else 0

            metadata.setdefault('file_hash', file_hash)
            metadata.setdefault('words', words)
            metadata.setdefault('chars', chars)
            metadata.setdefault('encoding', metadata.get('encoding', None))

            return {
                'text': text,
                'metadata': metadata,
                'success': True,
                'error': None,
            }

        except Exception as e:
            return self._error_result(f"Ошибка извлечения текста: {e}")

    # =====================
    #  Извлечение из PDF
    # =====================

    def _extract_from_pdf(self, pdf_path: Path) -> Dict:
        """
        Извлечение текста PDF с учётом расположения строк и колонок.

        Стратегия:
        - Если PyPDF2 недоступен → ошибка.
        - Перебор страниц с защитой try/except на каждую страницу.
        - Игнорирование страниц, где extract_text() вернул None.
        - Оценка качества текста через estimate_quality.
        """
        if not PYPDF2_AVAILABLE:
            return self._error_result("PyPDF2 недоступен. Установите: pip install PyPDF2")

        try:
            text_parts = []
            page_count = 0
            has_images = False

            layout_used = False
            with ExitStack() as stack:
                f = stack.enter_context(open(pdf_path, 'rb'))
                reader = PyPDF2.PdfReader(f)
                try:
                    import pymupdf
                    layout = stack.enter_context(pymupdf.open(pdf_path))
                except (ImportError, OSError, RuntimeError, ValueError):
                    layout = None
                page_count = len(reader.pages)

                page_texts = []  # список (номер_страницы, текст) — для source_page
                for i, page in enumerate(reader.pages):
                    page_text = None
                    if layout is not None:
                        try:
                            page_text = layout[i].get_text(sort=True)
                            layout_used |= bool(page_text and page_text.strip())
                        except (IndexError, RuntimeError, ValueError):
                            pass
                    try:
                        if not page_text or not page_text.strip():
                            page_text = page.extract_text()
                    except Exception:
                        # Если одна страница битая, продолжаем дальше
                        page_text = None

                    if page_text:
                        text_parts.append(page_text)
                        page_texts.append((i + 1, page_text))

                    # Попытка эвристики наличия изображений
                    try:
                        resources = page.get("/Resources")
                        if resources and "/XObject" in resources:
                            xobj = resources["/XObject"]
                            if xobj:
                                has_images = True
                    except Exception:
                        # Если что-то пошло не так при проверке ресурсов — не критично
                        pass

            full_text = "\n\n".join(text_parts) if text_parts else ""

            quality_score = self.estimate_quality(full_text, page_count)

            return {
                'text': full_text,
                'metadata': {
                    'pages': page_count,
                    'page_texts': page_texts,  # [(номер_страницы, текст), ...] — для source_page
                    'extraction_method': 'PyMuPDF' if layout_used else 'PyPDF2',
                    'quality_score': quality_score,
                    'has_images': has_images,
                    'encoding': None,
                },
                'success': True,
                'error': None,
            }

        except Exception as e:
            return self._error_result(f"Ошибка при обработке PDF: {e}")

    # =====================
    #  Извлечение из TXT/MD
    # =====================

    def _extract_from_txt(self, txt_path: Path) -> Dict:
        """
        Извлечение текста из TXT/MD с автоопределением кодировки через chardet.
        """
        try:
            # Сначала читаем в бинарном виде
            with open(txt_path, 'rb') as f:
                raw_data = f.read()

            detection = chardet.detect(raw_data)
            encoding = detection.get('encoding') or 'utf-8'

            # Повторно читаем как текст
            with open(txt_path, 'r', encoding=encoding, errors='ignore') as f:
                text = f.read()

            # Для обычных текстов считаем качество максимальным
            quality_score = 1.0

            return {
                'text': text,
                'metadata': {
                    'pages': 1,
                    'extraction_method': 'direct_read',
                    'quality_score': quality_score,
                    'has_images': False,
                    'encoding': encoding,
                },
                'success': True,
                'error': None,
            }

        except Exception as e:
            return self._error_result(f"Ошибка при обработке TXT/MD: {e}")

    # =====================
    #  Извлечение из DOCX
    # =====================

    def _extract_from_docx(self, docx_path: Path) -> Dict:
        """
        Извлечение текста из DOCX через python-docx.

        Собираем:
        - все параграфы
        - содержимое таблиц
        """
        if not DOCX_AVAILABLE:
            return self._error_result("python-docx недоступен. Установите: pip install python-docx")

        try:
            document = docx.Document(docx_path)

            paragraphs = [p.text for p in document.paragraphs if p.text.strip()]

            tables_text = []
            for table in document.tables:
                for row in table.rows:
                    row_cells = [cell.text.strip() for cell in row.cells]
                    row_text = " | ".join(row_cells).strip()
                    if row_text:
                        tables_text.append(row_text)

            full_text_parts = []
            if paragraphs:
                full_text_parts.append("\n".join(paragraphs))
            if tables_text:
                full_text_parts.append("\n[TABLE]\n" + "\n".join(tables_text) + "\n[/TABLE]")

            full_text = "\n\n".join(full_text_parts)

            # Для DOCX качество обычно высокое, но можно немного оценить по плотности
            quality_score = self.estimate_quality(full_text, page_count=1)

            has_images = len(document.inline_shapes) > 0 or len(document.tables) > 0

            return {
                'text': full_text,
                'metadata': {
                    'pages': 1,
                    'extraction_method': 'python-docx',
                    'quality_score': quality_score,
                    'has_images': has_images,
                    'encoding': None,
                },
                'success': True,
                'error': None,
            }

        except Exception as e:
            return self._error_result(f"Ошибка при обработке DOCX: {e}")

    # =====================
    #  Извлечение из ODT
    # =====================

    def _extract_from_odt(self, odt_path: Path) -> Dict:
        """
        Извлечение текста из ODT через odfpy.

        Собираем все параграфы документа в порядке следования.
        """
        if not ODT_AVAILABLE:
            return self._error_result("odfpy недоступен. Установите: pip install odfpy")

        try:
            textdoc = odf_load(str(odt_path))
            paragraphs = textdoc.getElementsByType(odf_text.P)

            parts = []
            for p in paragraphs:
                para_text = odf_teletype.extractText(p).strip()
                if para_text:
                    parts.append(para_text)

            full_text = "\n".join(parts)
            quality_score = self.estimate_quality(full_text, page_count=1)

            return {
                'text': full_text,
                'metadata': {
                    'pages': 1,
                    'extraction_method': 'odfpy',
                    'quality_score': quality_score,
                    'has_images': False,   # ODT-изображения пока не анализируем
                    'encoding': None,
                },
                'success': True,
                'error': None,
            }

        except Exception as e:
            return self._error_result(f"Ошибка при обработке ODT: {e}")


    # =====================
    #  Вспомогательные методы
    # =====================

    def estimate_quality(self, text: str, page_count: int) -> float:
        """
        Оценка качества извлечённого текста.

        Факторы:
        - среднее число символов на страницу
        - доля буквенных символов
        """
        if not text or page_count <= 0:
            return 0.0

        try:
            avg_chars_per_page = len(text) / max(page_count, 1)
        except ZeroDivisionError:
            avg_chars_per_page = len(text)

        alpha_ratio = (
            sum(1 for c in text if c.isalpha()) / len(text)
            if text else 0.0
        )

        quality = 0.0

        # Плотность текста
        # ~1500–3500 символов на страницу — хорошо
        if avg_chars_per_page >= 500:
            quality += 0.3
        if 1000 <= avg_chars_per_page <= 5000:
            quality += 0.3
        if 1500 <= avg_chars_per_page <= 3500:
            quality += 0.2

        # Доля буквенных символов
        if alpha_ratio >= 0.7:
            quality += 0.2
        elif alpha_ratio >= 0.5:
            quality += 0.1

        # Ограничим от 0.0 до 1.0 и округлим
        quality = max(0.0, min(1.0, quality))
        return round(quality, 2)

    def _calculate_hash(self, file_path: Path) -> str:
        """
        Вычислить SHA256 хэш файла.
        """
        sha256 = hashlib.sha256()
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b''):
                sha256.update(chunk)
        return sha256.hexdigest()

    def _error_result(self, error_msg: str) -> Dict:
        """
        Унифицированный формат ошибки.
        """
        return {
            'text': "",
            'metadata': {
                'pages': None,
                'words': 0,
                'chars': 0,
                'extraction_method': None,
                'quality_score': 0.0,
                'has_images': False,
                'file_hash': "",
                'encoding': None,
            },
            'success': False,
            'error': error_msg,
        }


# =====================
#  Улучшенный тестер (автоматически находит все файлы)
# =====================

def _run_simple_test() -> None:
    """
    Тест на всех поддерживаемых файлах в ./raw_documents
    """
    base_dir = Path(__file__).resolve().parent
    raw_dir = base_dir / "raw_documents"

    if not raw_dir.exists():
        print(f"Каталог {raw_dir} не найден")
        return

    extractor = TextExtractor()

    # Найти все поддерживаемые файлы
    supported_extensions = extractor.supported_formats.keys()
    all_files = []
    
    for ext in supported_extensions:
        all_files.extend(raw_dir.glob(f"*{ext}"))
    
    # Сортировка по имени для стабильного порядка
    all_files = sorted(all_files, key=lambda x: x.name)

    if not all_files:
        print(f" В каталоге {raw_dir} не найдено поддерживаемых файлов")
        print(f"   Поддерживаемые форматы: {', '.join(supported_extensions)}")
        return

    print("\n=================== ТЕСТ TextExtractor ===================\n")
    print(f"Каталог raw_documents: {raw_dir}")
    print(f"Найдено файлов: {len(all_files)}\n")

    for file_path in all_files:
        print("=" * 60)
        print(f"Файл: {file_path.name}")
        print("=" * 60)

        result = extractor.extract(file_path)

        if result['success']:
            meta = result['metadata']
            print(f"УСПЕХ")
            print(f"  Страниц:           {meta.get('pages')}")
            print(f"  Символов:          {meta.get('chars')}")
            print(f"  Слов:              {meta.get('words')}")
            print(f"  Метод:             {meta.get('extraction_method')}")
            print(f"  Качество:          {meta.get('quality_score')}")
            print(f"  Изображения:       {meta.get('has_images')}")
            print(f"  Кодировка:         {meta.get('encoding')}")
            print(f"  Хэш (первые 16):   {meta.get('file_hash', '')[:16]}...")
            
            text_preview = result['text'][:400].replace("\n", " ")
            print(f"\n--- Превью текста (первые 400 символов) ---")
            print(text_preview)
            print("-------------------------------------------")
        else:
            print(f"ОШИБКА: {result['error']}")

        print()

    print("================= ЗАВЕРШЕНИЕ ТЕСТА =================\n")


if __name__ == "__main__":
    _run_simple_test()
