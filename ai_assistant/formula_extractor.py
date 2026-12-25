#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
formula_extractor.py

Извлечение математических формул из текста документа с помощью GigaChat.
Формулы возвращаются в виде LaTeX-записи + краткого описания на русском.
"""

import json
import re
from typing import Dict, List, Tuple


class FormulaExtractor:
    """
    Извлекает формулы из научного текста через LLM (GigaChat).
    Работает кусками (chunks), чтобы не терять формулы в длинных документах
    и не превышать лимит контекста модели.
    """

    CHUNK_CHARS = 6000  # размер куска текста, отправляемого за один запрос

    def __init__(self, llm_client):
        """
        Args:
            llm_client: экземпляр GigaChatClient (уже инициализированный)
        """
        self.llm_client = llm_client

    def extract_formulas(self, page_texts: List[Tuple[int, str]], filename: str = "") -> List[Dict]:
        """
        Найти все формулы в тексте документа.

        Args:
            page_texts: список (номер_страницы, текст_страницы) — как у
                RegimeExtractor.extract_regimes. Для форматов без постраничной
                разбивки передавай [(1, весь_текст)].

        Returns:
            список dict вида {'latex': str, 'description': str, 'context': str, 'source_page': str}
        """
        if not page_texts:
            return []

        full_text = "\n\n".join(t for _, t in page_texts)
        if not full_text.strip():
            return []

        if not self.llm_client:
            print("   FormulaExtractor: LLM недоступен, пропуск извлечения формул")
            return []

        if not self._looks_like_has_formulas(full_text):
            return []

        chunks = self._split_into_chunks_by_page(page_texts, self.CHUNK_CHARS)
        all_formulas = []

        for chunk_text, page_range in chunks:
            if not self._looks_like_has_formulas(chunk_text):
                continue
            formulas = self._extract_from_chunk(chunk_text, filename)
            for formula in formulas:
                formula['source_page'] = page_range
            all_formulas.extend(formulas)

        return all_formulas

    def _looks_like_has_formulas(self, text: str) -> bool:
        """
        Дешёвая эвристика перед вызовом LLM: похоже ли, что в тексте
        вообще есть формулы (чтобы не тратить запросы GigaChat впустую).
        """
        markers = ['=', 'формул', 'уравнен', 'где ', 'коэффициент',
                   '∑', '∫', 'α', 'β', 'γ', 'σ', 'ρ', 'η', '²', '³']
        hits = sum(1 for m in markers if m in text)
        return hits >= 3

    def _split_into_chunks_by_page(
            self, page_texts: List[Tuple[int, str]], chunk_chars: int
    ) -> List[Tuple[str, str]]:
        """Собрать чанки из последовательных страниц (см. RegimeExtractor —
        точно та же логика, продублирована здесь, чтобы не создавать
        зависимость между двумя независимыми экстракторами)."""
        chunks = []
        current_pages = []
        current_texts = []
        current_len = 0

        def flush():
            if not current_texts:
                return
            text = '\n\n'.join(current_texts)
            if len(current_pages) == 1:
                page_range = str(current_pages[0])
            else:
                page_range = f"{current_pages[0]}-{current_pages[-1]}"
            chunks.append((text, page_range))

        for page_num, page_text in page_texts:
            if not page_text or not page_text.strip():
                continue
            if current_len + len(page_text) > chunk_chars and current_texts:
                flush()
                current_pages = []
                current_texts = []
                current_len = 0
            current_pages.append(page_num)
            current_texts.append(page_text)
            current_len += len(page_text)

        flush()
        return chunks

    def _extract_from_chunk(self, chunk: str, filename: str) -> List[Dict]:
        """Вызвать GigaChat для одного куска текста."""
        prompt = f"""Ты — эксперт по анализу научно-технических текстов.

ВАЖНО: текст извлечён из PDF автоматической программой (PyPDF2), поэтому
математические формулы почти всегда ИСКАЖЕНЫ — дроби, надстрочные и
подстрочные индексы (m0, ρ0, m2 и т.п.) могут идти вразнобой, символы дробной
черты пропадать, греческие буквы (ρ, σ, η, α) склеиваться с соседними
символами без пробелов. Это нормально — твоя задача РЕКОНСТРУИРОВАТЬ формулу
по смыслу, а не искать идеально читаемую строку.

Как реконструировать:
1. Если рядом есть фраза вида "определялась по формуле", "рассчитывается как",
   "по следующей формуле" — значит, сразу после (или перед) неё почти наверняка
   искажённая формула, даже если символы выглядят как случайный набор букв и цифр.
2. Дальше почти всегда идёт список переменных вида "где m — масса образца;
   m0 — масса подложки; ρ0 — плотность подложки..." — используй ИМЕННО ЭТОТ
   список, чтобы понять, что за формула, и восстановить её в правильном LaTeX,
   даже если сама формула нечитаема.
3. Не пропускай формулу только потому, что не можешь разобрать точный набор
   символов — если понятна физическая величина и переменные, восстанови
   вероятную формулу и укажи в "description", что запись приблизительная.

Найди в приведённом фрагменте текста ВСЕ математические формулы, уравнения
и расчётные выражения (включая формулы с переменными вида P, v, D, S и т.д.).

Файл: {filename}

ТЕКСТ:
{chunk}

Для КАЖДОЙ найденной формулы верни:
- "latex": реконструированная запись формулы в LaTeX
- "description": краткое описание на русском — что вычисляет формула и что означают переменные (перечисли переменные из текста)
- "context": одна-две фразы вокруг формулы для контекста

Если в тексте вообще нет упоминаний формул, расчётов или уравнений — верни пустой список [].

Верни ТОЛЬКО валидный JSON-массив, без пояснений и без markdown-обёрток:
[
  {{"latex": "...", "description": "...", "context": "..."}}
]"""

        try:
            messages = [{"role": "user", "content": prompt}]
            content = self.llm_client.ask(messages, max_tokens=1500, temperature=0.1)

            if not content:
                return []

            return self._parse_json_array(content)

        except Exception as e:
            print(f"   Ошибка извлечения формул: {e}")
            return []

    def _parse_json_array(self, content: str) -> List[Dict]:
        """Очистить и распарсить JSON-массив из ответа LLM."""
        content = re.sub(r'^```\s*json\s*', '', content.strip(), flags=re.IGNORECASE)
        content = re.sub(r'\s*```\s*$', '', content)

        match = re.search(r'\[.*\]', content, re.DOTALL)
        if not match:
            return []

        json_str = match.group(0)

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError:
            fixed = re.sub(r',\s*]', ']', json_str)
            fixed = re.sub(r',\s*}', '}', fixed)
            try:
                data = json.loads(fixed)
            except json.JSONDecodeError:
                return []

        if not isinstance(data, list):
            return []

        result = []
        for item in data:
            if isinstance(item, dict) and item.get('latex'):
                result.append({
                    'latex': str(item.get('latex', '')),
                    'description': str(item.get('description', '')),
                    'context': str(item.get('context', '')),
                })
        return result