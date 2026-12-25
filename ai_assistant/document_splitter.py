#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
document_splitter.py (ИСПРАВЛЕННАЯ ВЕРСИЯ)

Разбивает документы на chunks по абзацам с контролем минимального размера.
"""

import re
from typing import Dict, List, Optional
from dataclasses import dataclass, field


@dataclass
class Chunk:
    """Структура для хранения одного chunk."""
    text: str
    index: int
    start_char: int
    end_char: int
    section: Optional[str] = None
    metadata: Dict = field(default_factory=dict)
    
    @property
    def word_count(self) -> int:
        return len(self.text.split())
    
    @property
    def char_count(self) -> int:
        return len(self.text)


class DocumentSplitter:
    """
    Разбивает документы на chunks для индексации в RAG.
    Использует разбиение по абзацам с контролем размера.
    """

    def __init__(
        self,
        chunk_size: int = 800,
        chunk_overlap: int = 150,
        min_chunk_size: int = 200
    ):
        """
        Args:
            chunk_size: целевой размер chunk в словах
            chunk_overlap: перекрытие между chunks в словах
            min_chunk_size: минимальный размер chunk (меньшие объединяются)
        """
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.min_chunk_size = min_chunk_size

    def split_document(
        self,
        text: str,
        doc_type: str = 'article',
        metadata: Dict = None
    ) -> List[Chunk]:
        """
        Разбить документ на chunks по абзацам.
        """
        if not text or not text.strip():
            return []

        metadata = metadata or {}

        # Разбить на абзацы
        paragraphs = self._split_into_paragraphs(text)
        
        if not paragraphs:
            return []

        # Собрать chunks из абзацев
        chunks = self._build_chunks_from_paragraphs(paragraphs, metadata)
        
        return chunks

    def _split_into_paragraphs(self, text: str) -> List[str]:
        """
        Разбить текст на абзацы.
        Абзац = блок текста, разделённый пустыми строками или двойными переносами.
        """
        # Нормализовать переносы строк
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        
        # Разбить по двойным переносам или более
        raw_paragraphs = re.split(r'\n\s*\n+', text)
        
        # Очистить и отфильтровать
        paragraphs = []
        for p in raw_paragraphs:
            # Заменить одиночные переносы на пробелы (склеить строки внутри абзаца)
            p = re.sub(r'\s*\n\s*', ' ', p)
            p = re.sub(r'\s+', ' ', p).strip()
            
            # Отфильтровать слишком короткие (менее 30 символов)
            if len(p) >= 30:
                paragraphs.append(p)
        
        return paragraphs

    def _build_chunks_from_paragraphs(
        self,
        paragraphs: List[str],
        metadata: Dict
    ) -> List[Chunk]:
        """
        Собрать chunks из абзацев, объединяя короткие.
        """
        chunks = []
        current_texts = []
        current_word_count = 0
        chunk_index = 0
        char_offset = 0

        for para in paragraphs:
            para_words = len(para.split())
            
            # Если добавление абзаца превысит лимит и уже есть накопленный текст
            if current_word_count + para_words > self.chunk_size and current_texts:
                # Создать chunk из накопленного
                chunk_text = '\n\n'.join(current_texts)
                
                # Проверить минимальный размер
                if len(chunk_text.split()) >= self.min_chunk_size:
                    chunk = Chunk(
                        text=chunk_text,
                        index=chunk_index,
                        start_char=char_offset,
                        end_char=char_offset + len(chunk_text),
                        section=metadata.get('section'),
                        metadata=metadata.copy()
                    )
                    chunks.append(chunk)
                    chunk_index += 1
                    char_offset += len(chunk_text) + 2
                    
                    # Оставить overlap
                    overlap_texts = self._get_overlap_paragraphs(current_texts, self.chunk_overlap)
                    current_texts = overlap_texts
                    current_word_count = sum(len(t.split()) for t in current_texts)
                # Если слишком короткий — продолжаем накапливать
            
            current_texts.append(para)
            current_word_count += para_words

        # Последний chunk
        if current_texts:
            chunk_text = '\n\n'.join(current_texts)
            
            # Если слишком короткий и есть предыдущий chunk — объединить
            if chunks and len(chunk_text.split()) < self.min_chunk_size:
                last_chunk = chunks[-1]
                last_chunk.text = last_chunk.text + '\n\n' + chunk_text
                last_chunk.end_char = char_offset + len(chunk_text)
            else:
                chunk = Chunk(
                    text=chunk_text,
                    index=chunk_index,
                    start_char=char_offset,
                    end_char=char_offset + len(chunk_text),
                    section=metadata.get('section'),
                    metadata=metadata.copy()
                )
                chunks.append(chunk)

        return chunks

    def _get_overlap_paragraphs(
        self,
        paragraphs: List[str],
        target_words: int
    ) -> List[str]:
        """
        Получить последние абзацы для overlap.
        """
        overlap = []
        word_count = 0
        
        for para in reversed(paragraphs):
            para_words = len(para.split())
            if word_count + para_words > target_words:
                break
            overlap.insert(0, para)
            word_count += para_words
        
        return overlap

    def get_statistics(self, chunks: List[Chunk]) -> Dict:
        """Статистика по chunks."""
        if not chunks:
            return {
                'total_chunks': 0,
                'total_words': 0,
                'avg_words_per_chunk': 0,
                'min_words': 0,
                'max_words': 0,
            }

        word_counts = [c.word_count for c in chunks]
        return {
            'total_chunks': len(chunks),
            'total_words': sum(word_counts),
            'avg_words_per_chunk': round(sum(word_counts) / len(chunks), 1),
            'min_words': min(word_counts),
            'max_words': max(word_counts),
        }


# =====================
#  Тестер
# =====================

def _run_splitter_test() -> None:
    from pathlib import Path
    from .text_extractor import TextExtractor
    from .document_analyzer import DocumentAnalyzer

    base_dir = Path(__file__).resolve().parent
    raw_dir = base_dir / "raw_documents"

    text_extractor = TextExtractor()
    doc_analyzer = DocumentAnalyzer()
    splitter = DocumentSplitter(
        chunk_size=800,
        chunk_overlap=150,
        min_chunk_size=200
    )

    test_files = [
        "An_investigation_of_the_effect_of_therma-1.pdf",
        "Защитные_покрытия.pdf",
        "ВЛИЯНИЕ_СОСТАВА _ТЕХНОЛОГИИ_НАНЕСЕНИЯ.docx",
    ]

    print("\n================= ТЕСТ DocumentSplitter (исправленный) =================\n")
    print(f"Параметры: chunk_size={splitter.chunk_size}, overlap={splitter.chunk_overlap}, min={splitter.min_chunk_size}")
    print(f"Каталог: {raw_dir}\n")

    for fname in test_files:
        file_path = raw_dir / fname
        print("=" * 70)
        print(f"Файл: {fname}")
        print("=" * 70)

        if not file_path.exists():
            print(f" Файл не найден\n")
            continue

        extract_result = text_extractor.extract(file_path)
        if not extract_result['success']:
            print(f"Ошибка: {extract_result['error']}\n")
            continue

        text = extract_result['text']
        meta = extract_result['metadata']
        doc_type = doc_analyzer.analyze_document_type(text, filename=fname, metadata=meta)

        print(f"Слов: {meta['words']}, Страниц: {meta['pages']}, Тип: {doc_type}")

        chunks = splitter.split_document(text=text, doc_type=doc_type)
        stats = splitter.get_statistics(chunks)

        print(f"\nСтатистика:")
        print(f"   Chunks: {stats['total_chunks']}")
        print(f"   Среднее слов: {stats['avg_words_per_chunk']}")
        print(f"   Мин/Макс: {stats['min_words']} / {stats['max_words']}")

        # Показать первые 2 chunks
        print(f"\nПримеры chunks:")
        for i, chunk in enumerate(chunks[:2]):
            print(f"\n   --- Chunk {chunk.index} ({chunk.word_count} слов) ---")
            preview = chunk.text[:400].replace('\n', ' ')
            print(f"   {preview}...")

        print()

    print("=" * 70)
    print("ТЕСТ ЗАВЕРШЁН")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    _run_splitter_test()
