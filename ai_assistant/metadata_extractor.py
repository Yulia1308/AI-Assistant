#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
metadata_extractor.py

Модуль для извлечения структурированных метаданных из научно-технических
документов с использованием GigaChat API.

Поддерживает:
- Разные промпты для статей, рефератов, книг
- Обрезку текста по лимиту контекста GigaChat
- Retry logic с паузами между попытками
- Валидацию JSON-ответов
"""

import os
import json
import time
import re
from pathlib import Path
from typing import Dict, Optional, List
from dotenv import load_dotenv

# Загрузить .env
load_dotenv()

from .gigachat_client import GigaChatClient


class MetadataExtractor:
    """
    Извлекает метаданные из научных документов через GigaChat.
    """

    # Лимит символов текста, передаваемого в промпт.
    # GigaChat-Pro: ~32k токенов ≈ ~24 000 слов ≈ ~120 000 символов.
    # Оставляем запас на системный промпт и ответ → берём 80 000 символов.
    MAX_TEXT_CHARS = 80_000

    # Для книг анализируем только начало (оглавление + первые главы)
    BOOK_SAMPLE_CHARS = 50_000

    def __init__(self, api_key: str = None, model: str = None):
        """
        Args:
            api_key: GigaChat Authorization Key (Base64).
                     Если None — берётся из GIGACHAT_AUTHORIZATION_KEY.
            model: модель GigaChat. Если None — берётся из GIGACHAT_MODEL
                   или используется 'GigaChat-Pro' по умолчанию.
        """
        auth_key = api_key or os.getenv('GIGACHAT_AUTHORIZATION_KEY')

        if not auth_key:
            raise ValueError(
                "GIGACHAT_AUTHORIZATION_KEY не установлен. "
                "Добавьте его в .env или передайте явно в api_key."
            )

        gigachat_model = model or os.getenv('GIGACHAT_MODEL', 'GigaChat-Pro')
        gigachat_scope = os.getenv('GIGACHAT_SCOPE', 'GIGACHAT_API_PERS')

        self.client = GigaChatClient(
            authorization_key=auth_key,
            model=gigachat_model,
            scope=gigachat_scope
        )

        print(f"   MetadataExtractor: GigaChat ({gigachat_model})")

    def extract_metadata(
        self,
        full_text: str,
        filename: str,
        doc_type: str = 'article'
    ) -> Dict:
        """
        Извлечь метаданные из текста документа.

        Args:
            full_text: текст документа
            filename: имя файла (для промпта и fallback-заголовка)
            doc_type: тип документа ('article', 'abstract', 'book', 'review', 'thesis')

        Returns:
            dict с метаданными или структурой ошибки
        """
        if not full_text or not full_text.strip():
            return self._error_metadata(filename, "Пустой текст документа")

        # Построить промпт (внутри — обрезка текста по лимиту)
        prompt = self._build_prompt(full_text, filename, doc_type)

        # Вызвать GigaChat с retry
        metadata = self._call_llm_with_retry(prompt, filename)

        return metadata

    # =========================================================
    #  Построение промптов
    # =========================================================

    def _build_prompt(self, full_text: str, filename: str, doc_type: str) -> str:
        """Выбрать промпт по типу документа."""
        if doc_type == 'abstract':
            return self._build_abstract_prompt(full_text, filename)
        elif doc_type == 'book':
            return self._build_book_prompt(full_text, filename)
        else:
            # article, review, thesis — стандартный промпт для статей
            return self._build_article_prompt(full_text, filename)

    def _build_article_prompt(self, full_text: str, filename: str) -> str:
        """Промпт для научных статей и обзоров."""
        # Обрезаем текст, если превышает лимит
        text = self._truncate_text(full_text, self.MAX_TEXT_CHARS)

        return f"""Ты - научный редактор и эксперт по анализу технической документации.
Проанализируй текст научной статьи и сформируй структурированные метаданные.

Имя файла: {filename}

Текст статьи:
{text}

Верни ТОЛЬКО валидный JSON без каких-либо пояснений и без markdown-обёрток:
{{
  "title": "полное название статьи",
  "authors": ["Автор 1", "Автор 2"],
  "doi": "DOI или null",
  "citation": "библиографическое описание в стиле Vancouver",
  "abstract": "СТРУКТУРИРОВАННАЯ АННОТАЦИЯ на русском языке (см. формат ниже)",
  "keywords": ["ключевое слово 1", "ключевое слово 2"],
  "publication_date": 2021,
  "journal": "название журнала или null",
  "document_type": "article",
  "language": "ru или en",
  "topic_category": "technologies|materials|modeling|applications|characterization",
  "confidence": 0.85
}}

ТРЕБОВАНИЯ К ПОЛЮ "abstract" (структурированная аннотация на РУССКОМ):

Цель работы: [Краткое описание цели исследования]

Суть исследования:
- [Основной подход/метод]
- [Используемые материалы/технологии]
- [Условия проведения экспериментов]

Основные результаты:
- [Главный результат 1 с численными данными если есть]
- [Главный результат 2]
- [Дополнительные находки]

Выводы:
- [Основной вывод]
- [Практическое значение]

Математическая модель:
[Если в статье есть математическая модель: краткое описание + ключевые уравнения]
[Если модели нет: "Не представлена"]

ВАЖНО:
1. Аннотация должна быть содержательной (минимум 150-200 слов)
2. Включить все численные данные из результатов
3. Если статья на английском — аннотацию писать на русском
4. confidence: 0.0-1.0 (насколько уверен в извлечённых данных)

Верни ТОЛЬКО валидный JSON без дополнительных пояснений."""

    def _build_abstract_prompt(self, full_text: str, filename: str) -> str:
        """Промпт для авторефератов диссертаций."""
        text = self._truncate_text(full_text, self.MAX_TEXT_CHARS)

        return f"""Проанализируй автореферат диссертации и извлеки метаданные.

Имя файла: {filename}

Текст автореферата:
{text}

Верни ТОЛЬКО валидный JSON без каких-либо пояснений и без markdown-обёрток:
{{
  "title": "полное название диссертации",
  "authors": ["ФИО автора диссертации"],
  "doi": null,
  "citation": "библиографическое описание диссертации",
  "abstract": "ПОЛНОЕ СОДЕРЖАНИЕ автореферата: цель работы, научная новизна, основные результаты, выводы, практическая значимость. Минимум 500 слов.",
  "keywords": ["ключевое слово 1", "ключевое слово 2"],
  "publication_date": 2021,
  "institution": "название ВУЗа или института",
  "document_type": "thesis_abstract",
  "language": "ru",
  "scientific_degree": "кандидат или доктор наук",
  "specialty": "шифр и название специальности",
  "scientific_advisor": "ФИО научного руководителя",
  "topic_category": "technologies|materials|modeling|applications|characterization",
  "confidence": 0.9
}}

ВАЖНО:
1. Поле "abstract" должно содержать РАЗВЁРНУТОЕ изложение автореферата (цель, новизна, результаты, выводы)
2. Обязательно указать научного руководителя если есть
3. Указать специальность и учёную степень
4. Название диссертации — ПОЛНОЕ, без сокращений

Верни ТОЛЬКО JSON без дополнительного текста."""

    def _build_book_prompt(self, full_text: str, filename: str) -> str:
        """Промпт для книг и учебных пособий."""
        # Для книг анализируем только начало (оглавление + первые главы)
        text_sample = self._truncate_text(full_text, self.BOOK_SAMPLE_CHARS)

        return f"""Проанализируй научную книгу / учебное пособие / монографию.

Имя файла: {filename}

Начало текста книги (первые страницы):
{text_sample}

Верни ТОЛЬКО валидный JSON без каких-либо пояснений и без markdown-обёрток:
{{
  "title": "полное название книги",
  "authors": ["Автор 1", "Автор 2"],
  "doi": "DOI или ISBN или null",
  "citation": "библиографическое описание",
  "abstract": "РАЗВЁРНУТАЯ АННОТАЦИЯ книги на русском (300-500 слов): цели, структура, основные темы, для кого предназначена",
  "keywords": ["ключевое слово 1", "ключевое слово 2"],
  "publication_date": 2020,
  "publisher": "издательство или null",
  "document_type": "book",
  "language": "ru или en",
  "topic_category": "technologies|materials|modeling|applications|characterization",
  "confidence": 0.85
}}

ТРЕБОВАНИЯ:
1. Для книги/пособия аннотация должна быть развёрнутой (300-500 слов)
2. Описать структуру книги (основные разделы/главы)
3. Указать целевую аудиторию
4. Если книга на английском — аннотацию на русском

Верни ТОЛЬКО JSON."""

    # =========================================================
    #  Вызов GigaChat с retry
    # =========================================================

    def _call_llm_with_retry(
        self,
        prompt: str,
        filename: str,
        max_retries: int = 3
    ) -> Dict:
        """
        Вызов GigaChat с повторными попытками при ошибке.

        В отличие от оригинала с OpenRouter, здесь нет смены модели между
        попытками — у нас одна модель GigaChat. При сбое делаем паузу и
        пробуем снова (токен мог протухнуть — клиент обновит автоматически).
        """
        last_error = None

        for attempt in range(1, max_retries + 1):
            try:
                print(f"   GigaChat ({self.client.model}), попытка {attempt}/{max_retries}...")

                messages = [{"role": "user", "content": prompt}]
                content = self.client.ask(
                    messages=messages,
                    max_tokens=2000,   # достаточно для JSON с аннотацией
                    temperature=0.1    # низкая температура для точного JSON
                )

                if not content:
                    raise ValueError("GigaChat вернул пустой ответ")

                # Очистить и распарсить JSON
                metadata = self._parse_json_response(content)

                if metadata and self._validate_metadata(metadata):
                    metadata['_extraction_model'] = self.client.model
                    metadata['_filename'] = filename
                    print(f"   Метаданные извлечены успешно")
                    return metadata
                else:
                    raise ValueError("Невалидная структура метаданных в ответе GigaChat")

            except Exception as e:
                last_error = str(e)
                print(f"   Попытка {attempt} неудачна: {last_error[:120]}")

                if attempt < max_retries:
                    pause = 2 * attempt  # 2с, 4с, ...
                    print(f"   ⏳ Пауза {pause}с перед повтором...")
                    time.sleep(pause)

        print(f"   Все {max_retries} попытки исчерпаны, метаданные не извлечены")
        return self._error_metadata(filename, last_error)

    # =========================================================
    #  Парсинг и валидация JSON
    # =========================================================

    def _parse_json_response(self, content: str) -> Optional[Dict]:
        """
        Очистить и распарсить JSON из ответа LLM.
        GigaChat иногда оборачивает JSON в ```json ... ```.
        """
        if not content:
            return None

        # Убрать markdown-обёртки ```json ... ```
        content = re.sub(r'^```\s*json\s*', '', content, flags=re.IGNORECASE)
        content = re.sub(r'\s*```\s*$', '', content)

        # Убрать возможный текст до первой фигурной скобки
        content = re.sub(r'^[^{]*', '', content, count=1)

        # Найти JSON-объект
        match = re.search(r'\{.*\}', content, re.DOTALL)
        if not match:
            return None

        json_str = match.group(0)

        try:
            return json.loads(json_str)
        except json.JSONDecodeError:
            # Попробуем исправить типичные ошибки
            json_str = self._fix_json_errors(json_str)
            try:
                return json.loads(json_str)
            except json.JSONDecodeError:
                return None

    def _fix_json_errors(self, json_str: str) -> str:
        """Попытка исправить типичные ошибки в JSON."""
        # Заменить одинарные кавычки на двойные (кроме экранированных)
        json_str = re.sub(r"(?<![\\])'", '"', json_str)

        # Убрать trailing commas перед } и ]
        json_str = re.sub(r',\s*}', '}', json_str)
        json_str = re.sub(r',\s*]', ']', json_str)

        return json_str

    def _validate_metadata(self, metadata: Dict) -> bool:
        """Проверить, что метаданные содержат обязательные поля."""
        required_fields = ['title']

        for field in required_fields:
            if field not in metadata or not metadata[field]:
                print(f"   DEBUG: Отсутствует поле '{field}'")
                return False

        # title должен быть непустой строкой минимальной длины
        if not isinstance(metadata.get('title'), str) or len(metadata['title']) < 5:
            print(f"   DEBUG: title слишком короткий: '{metadata.get('title')}'")
            return False

        # abstract — желателен, но не блокирует
        abstract = metadata.get('abstract', '')
        if not abstract or len(str(abstract)) < 20:
            print(f"   DEBUG: abstract слишком короткий ({len(str(abstract))} символов)")

        return True

    # =========================================================
    #  Вспомогательные методы
    # =========================================================

    def _truncate_text(self, text: str, max_chars: int) -> str:
        """
        Обрезать текст до max_chars символов с пометкой об обрезке.
        GigaChat имеет ограниченный контекст, поэтому длинные документы
        нужно обрезать до того, как они попадут в промпт.
        """
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "\n\n[... текст обрезан из-за ограничений контекста ...]"

    def _error_metadata(self, filename: str, error_msg: str) -> Dict:
        """Вернуть структуру ошибки в формате, совместимом с БД."""
        return {
            'title': f"[Ошибка извлечения] {filename}",
            'authors': [],
            'doi': None,
            'citation': None,
            'abstract': f"Не удалось извлечь метаданные: {error_msg}",
            'keywords': [],
            'publication_date': None,
            'journal': None,
            'document_type': 'unknown',
            'language': 'unknown',
            'topic_category': 'unknown',
            'confidence': 0.0,
            '_extraction_model': None,
            '_filename': filename,
            '_error': error_msg
        }


# =====================
#  Тестер
# =====================

def _run_extractor_test() -> None:
    """
    Тест MetadataExtractor на файлах из raw_documents.
    """
    from .text_extractor import TextExtractor
    from .document_analyzer import DocumentAnalyzer

    base_dir = Path(__file__).resolve().parent
    raw_dir = base_dir / "raw_documents"

    text_extractor = TextExtractor()
    doc_analyzer = DocumentAnalyzer()

    try:
        metadata_extractor = MetadataExtractor()
    except Exception as e:
        print(f"Не удалось инициализировать MetadataExtractor: {e}")
        return

    # Выберем несколько файлов для теста (не все, чтобы не тратить API)
    test_files = [
        "An_investigation_of_the_effect_of_therma-1.pdf",   # Статья EN
        "ВЛИЯНИЕ_СОСТАВА _ТЕХНОЛОГИИ_НАНЕСЕНИЯ.docx",       # Статья RU
        "autoref_Khomenko.pdf",                             # Автореферат RU
    ]

    print("\n================= ТЕСТ MetadataExtractor (GigaChat) =================\n")
    print(f"Каталог: {raw_dir}\n")

    for fname in test_files:
        file_path = raw_dir / fname
        print("=" * 70)
        print(f"Файл: {fname}")
        print("=" * 70)

        if not file_path.exists():
            print(f" Файл не найден, пропускаем\n")
            continue

        # 1. Извлечь текст
        print("Извлечение текста...")
        extract_result = text_extractor.extract(file_path)

        if not extract_result['success']:
            print(f"Ошибка извлечения текста: {extract_result['error']}\n")
            continue

        text = extract_result['text']
        meta = extract_result['metadata']
        print(f"   Слов: {meta['words']}, Страниц: {meta['pages']}, Символов: {meta['chars']}")

        # 2. Определить тип документа
        doc_type = doc_analyzer.analyze_document_type(text, filename=fname, metadata=meta)
        print(f"   Тип документа: {doc_type}")

        # 3. Извлечь метаданные через GigaChat
        print("Извлечение метаданных через GigaChat...")
        metadata = metadata_extractor.extract_metadata(
            full_text=text,
            filename=fname,
            doc_type=doc_type
        )

        # 4. Вывод результатов
        print("\nРЕЗУЛЬТАТ:")
        print(f"   Название:    {str(metadata.get('title', 'N/A'))[:80]}...")
        print(f"   Авторы:      {', '.join(metadata.get('authors', []))[:60]}")
        print(f"   DOI:         {metadata.get('doi', 'N/A')}")
        print(f"   Год:         {metadata.get('publication_date', 'N/A')}")
        print(f"   Журнал:      {metadata.get('journal', 'N/A')}")
        print(f"   Тип:         {metadata.get('document_type', 'N/A')}")
        print(f"   Язык:        {metadata.get('language', 'N/A')}")
        print(f"   Категория:   {metadata.get('topic_category', 'N/A')}")
        print(f"   Ключевые:    {', '.join(metadata.get('keywords', []))[:60]}")
        print(f"   Уверенность: {metadata.get('confidence', 'N/A')}")
        print(f"   Модель:      {metadata.get('_extraction_model', 'N/A')}")

        abstract = metadata.get('abstract', '')
        print(f"\n   Аннотация ({len(str(abstract))} символов):")
        print(f"   {str(abstract)[:500]}...")

        if metadata.get('_error'):
            print(f"\n   Ошибка: {metadata['_error']}")

        print()

    print("================= ЗАВЕРШЕНИЕ ТЕСТА =================\n")


if __name__ == "__main__":
    _run_extractor_test()
