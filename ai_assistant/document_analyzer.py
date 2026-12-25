#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
document_analyzer.py

Расширенный анализатор типа научно-технического документа.
"""

from pathlib import Path
import re

class DocumentAnalyzer:
    """
    Определяет тип документа: article, abstract, review, book, thesis, proceedings.
    """

    # Новые маркеры структуры книг и обзоров
    CHAPTER_MARKERS = [
        r'\bChapter\s+\d+',
        r'\bГлава\s+\d+',
        r'\bCHAPTER\s+\d+',
        r'\bPART\s+\d+',
        r'\bЧасть\s+\d+',
        r'\bSECTION\s+\d+',
        r'\bСекция\s+\d+',
        r'\bSection\s+\d+',
        r'\bРаздел\s+\d+',
    ]
    BOOK_EXTRA_WORDS = 35000
    BOOK_EXTRA_PAGES = 40

    SECTION_MARKERS = [
        'introduction', 'methods', 'methodology', 'results', 'discussion', 'conclusion', 'references',
        'введение', 'методы', 'методика', 'результаты', 'обсуждение', 'выводы', 'заключение', 'литература',
    ]

    THESIS_MARKERS = [
        'диссертация','автореферат','dissertation','thesis','соискание','ученой степени','кандидат','доктор',
    ]
    REVIEW_MARKERS = [
        'обзор','review','ревью','survey','state of the art','современное состояние'
    ]

    ABSTRACT_MAX_WORDS = 2000
    ARTICLE_MIN_WORDS = 2000
    ARTICLE_MAX_WORDS = 25000
    REVIEW_MIN_WORDS = 15000

    def __init__(self):
        pass

    def analyze_document_type(self, text: str, filename: str = "", metadata: dict = None) -> str:
        if not text:
            return 'unknown'

        # Получим длину в словах/страницах
        word_count = len(text.split())
        page_count = None
        if metadata:
            page_count = metadata.get('pages')
        # Попробуем встроенно определить страницы, если вдруг metadata нет
        # (но для книг почти всегда будет подум metadata)

        text_lower = text.lower()

        # 1. Проверка на книгу - ПРИОРИТЕТ - если есть маркер учебника/монографии/книги + длина
        if (self._has_book_markers(text) and 
            (word_count >= self.BOOK_EXTRA_WORDS or (page_count and page_count >= self.BOOK_EXTRA_PAGES))):
            return 'book'
        
        # 2. Проверка на диссертацию/автореферат (если явно dissertation, но нет book-маркера)
        if self._contains_markers(text_lower, self.THESIS_MARKERS):
            if word_count >= 30000:
                return 'thesis'
            return 'abstract'

        if word_count < self.ABSTRACT_MAX_WORDS:
            if 'abstract' in filename.lower() or not self._has_article_structure(text_lower):
                return 'abstract'

        # 3. Проверка на структурированную книгу (явные главы)
        if word_count >= self.BOOK_EXTRA_WORDS or (page_count and page_count >= self.BOOK_EXTRA_PAGES):
            if self._has_chapters(text):
                return 'book'
            # Если очень длинный документ, но без структуры — считаем "review" с пометкой (возможно книга)
            elif word_count >= 40000 or (page_count and page_count >= 100):
                return 'review (very long, possibly book)'

        if word_count >= self.REVIEW_MIN_WORDS:
            if self._contains_markers(text_lower, self.REVIEW_MARKERS):
                return 'review'

        if self.ARTICLE_MIN_WORDS <= word_count <= self.ARTICLE_MAX_WORDS:
            return 'article'

        if word_count > self.ARTICLE_MAX_WORDS:
            return 'review'

        return 'article'

    def should_split_document(self, text: str, doc_type: str) -> bool:
        """
        Нужно ли разбивать документ на части?
        """
        if doc_type.startswith('book') or (doc_type.startswith('review') and self._has_chapters(text)):
            return True
        return False

    def detect_language(self, text: str) -> str:
        """Определяет ru/en по распределению букв."""
        if not text:
            return 'unknown'
        sample = text[:5000]
        cyrillic = len(re.findall(r'[а-яА-ЯёЁ]', sample))
        latin = len(re.findall(r'[a-zA-Z]', sample))
        total = cyrillic + latin
        if not total:
            return 'unknown'
        return 'ru' if (cyrillic / total) > 0.3 else 'en'

    def analyze_structure(self, text: str) -> dict:
        """Структурный анализ (главы, секции, abstract, references)."""
        has_chapters = self._has_chapters(text)
        chapter_count = self._count_chapters(text) if has_chapters else 0
        has_sections = self._has_sections(text)
        section_count = self._count_sections(text) if has_sections else 0
        has_abstract = self._has_abstract(text)
        has_references = self._has_references(text)
        has_book_marker = self._has_book_markers(text)
        return {
            'has_chapters': has_chapters,
            'chapter_count': chapter_count,
            'has_sections': has_sections,
            'section_count': section_count,
            'has_abstract': has_abstract,
            'has_references': has_references,
            'has_book_marker': has_book_marker,
        }

    # --- Helper methods ---

    def _has_chapters(self, text: str) -> bool:
        for pattern in self.CHAPTER_MARKERS:
            if re.search(pattern, text, flags=re.IGNORECASE):
                return True
        return False

    def _count_chapters(self, text: str) -> int:
        count = 0
        for pattern in self.CHAPTER_MARKERS:
            matches = re.findall(pattern, text, flags=re.IGNORECASE)
            count += len(matches)
        return count

    def _has_sections(self, text: str) -> bool:
        l = text.lower()
        return sum(1 for marker in self.SECTION_MARKERS if marker in l) >= 3

    def _count_sections(self, text: str) -> int:
        l = text.lower()
        return sum(1 for marker in self.SECTION_MARKERS if marker in l)

    def _has_article_structure(self, text_lower: str) -> bool:
        key_sections = ['introduction','method','result','введение','метод','результат']
        return sum(1 for s in key_sections if s in text_lower) >= 2

    def _has_abstract(self, text: str) -> bool:
        l = text.lower()
        return any(marker in l for marker in ['abstract','аннотация','резюме'])

    def _has_references(self, text: str) -> bool:
        l = text.lower()
        return any(marker in l for marker in ['references','bibliography','литература','список литературы'])

    def _contains_markers(self, text_lower: str, markers: list) -> bool:
        return any(marker in text_lower for marker in markers)

    def _has_book_markers(self, text: str) -> bool:
        # Проверки типа "монография", "учебник", "пособие", "книга", "энциклопедия"
        bookwords = ["монография","учебник","пособие","книга","энциклопедия","handbook","textbook","encyclopedia"]
        l = text.lower()
        return any(word in l for word in bookwords)

# =====================
#  Тестер: теперь ловит все файлы с info о типе!
# =====================

def _run_analyzer_test():
    from .text_extractor import TextExtractor
    from pathlib import Path

    base_dir = Path(__file__).resolve().parent
    raw_dir = base_dir / "raw_documents"

    extractor = TextExtractor()
    analyzer = DocumentAnalyzer()

    files = []
    for ext in extractor.supported_formats.keys():
        files.extend(raw_dir.glob(f"*{ext}"))
    files = sorted(files, key=lambda x: x.name)

    print("\n============== ТЕСТ DocumentAnalyzer (расширенный) ========\n")
    print(f"Каталог raw_documents: {raw_dir}")
    print(f"Файлов: {len(files)}\n")

    for f in files:
        print("="*60)
        print(f"Файл: {f.name}")
        print("="*60)
        result = extractor.extract(f)
        if not result['success']:
            print(f"Ошибка экстракции: {result['error']}\n")
            continue
        text = result['text']
        meta = result['metadata']
        word_count = meta.get('words')
        page_count = meta.get('pages')
        doc_type = analyzer.analyze_document_type(text, filename=f.name, metadata=meta)
        should_split = analyzer.should_split_document(text, doc_type)
        lang = analyzer.detect_language(text)
        structure = analyzer.analyze_structure(text)
        print(f"Слов: {word_count}, Страниц: {page_count}")
        print(f"Тип документа: {doc_type}")
        print(f"Язык: {lang}")
        print(f"Разбивать на части: {'Да' if should_split else 'Нет'}")
        print("Структура:")
        print(f"  Главы:      {'Да' if structure['has_chapters'] else 'Нет'} ({structure['chapter_count']})")
        print(f"  Разделы:    {'Да' if structure['has_sections'] else 'Нет'} ({structure['section_count']})")
        print(f"  Abstract:   {'Да' if structure['has_abstract'] else 'Нет'}")
        print(f"  References: {'Да' if structure['has_references'] else 'Нет'}")
        print(f"  Книга-маркер: {'Да' if structure['has_book_marker'] else 'Нет'}")
        print()
        print()
    print("=============== ЗАВЕРШЕНИЕ ТЕСТА =========================\n")

if __name__ == "__main__":
    _run_analyzer_test()
