#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
dialog.py

Работа с ходом беседы ассистента:
  * standalone_question: короткий уточняющий вопрос («а на твёрдость?») превращается в
    самостоятельный по предыдущим вопросам беседы, чтобы поиск по статьям понял, о чём речь;
  * should_offer_general: нужно ли предложить ответ GigaChat из общих знаний
    (когда в статьях ответа нет, но вопрос по теме);
  * general_answer: ответ GigaChat из общих знаний (отдельный запрос, без источников).
"""

import re
from typing import Dict, List, Optional

from . import answer_verifier as av
from . import material_extract

GENERAL_TABLE_RULE = (' Если вопрос о характеристиках материала (плотность, теплопроводность, теплоёмкость, '
                      'температура плавления, КТР, твёрдость, модуль упругости, коэффициент Пуассона), выведи ответ '
                      'таблицей markdown: Свойство | Значение | Единицы | Условия | Источник; в последнем столбце '
                      'пиши «GigaChat, общие знания». Значения при разных температурах отдельными строками.')

MAX_HISTORY_TURNS = 3
MAX_FOLLOWUP_WORDS = 3
PRONOUNS = {'это', 'этот', 'эта', 'эти', 'этого', 'этом', 'он', 'она', 'оно', 'они', 'его', 'её', 'ее',
            'их', 'там', 'тогда', 'такой', 'такая', 'такие', 'тот', 'та', 'те', 'также', 'тоже'}
# Вопросительные и служебные слова: в проверке «ничего не потеряно» не учитываются
QUESTION_WORDS = {'какова', 'каков', 'какая', 'какой', 'какие', 'каких', 'какое', 'почему', 'зачем', 'сколько',
                  'можно', 'нужно', 'будет', 'бывает', 'есть', 'если', 'чтобы', 'когда', 'где', 'при', 'для'}
FOLLOWUP_STARTS = ('а ', 'и ', 'но ', 'тогда ', 'ещё ', 'еще ', 'а как', 'what about', 'and ', 'how about')

NO_ANSWER_PREFIXES = ('в найденных источниках этого нет', 'к сожалению, не найдено релевантной')
_CITATION_RE = re.compile(r'\s*\[(?:источник\s*)?\d+(?:\s*[,;]\s*\d+)*\]', re.IGNORECASE)


def clean_history(history, limit: Optional[int] = None) -> List[Dict[str, str]]:
    """Привести историю из запроса к безопасному виду: последние ходы, строки ограниченной длины."""
    out = []
    if not isinstance(history, list):
        return out
    for turn in history[-(limit or MAX_HISTORY_TURNS):]:
        if not isinstance(turn, dict):
            continue
        q = str(turn.get('q') or '').strip()[:400]
        a = str(turn.get('a') or '').strip()[:300]
        if q:
            out.append({'q': q, 'a': a})
    return out


def is_followup_candidate(question: str, history: List[Dict]) -> bool:
    """Похоже ли, что вопрос опирается на предыдущие (короткий, с местоимением или союзом в начале)."""
    if not history:
        return False
    q = (question or '').strip().lower()
    words = re.findall(r'[\w-]+', q, flags=re.UNICODE)
    if not words:
        return False
    if len(words) <= MAX_FOLLOWUP_WORDS:
        return True
    if q.startswith(FOLLOWUP_STARTS):
        return True
    return any(w in PRONOUNS for w in words)


def _stems(text: str) -> set:
    """Основы значимых слов (первые 5 букв, ё=е) без вопросительных слов."""
    words = re.findall(r'[\w-]+', (text or '').lower().replace('ё', 'е'), flags=re.UNICODE)
    return {w[:5] for w in words if len(w) >= 5 and w not in QUESTION_WORDS}


def keeps_own_words(original: str, rewritten: str) -> bool:
    """Переписанный вопрос не должен терять слова самого вопроса (иначе это подмена темы)."""
    rewritten_norm = (rewritten or '').lower().replace('ё', 'е')
    return all(stem in rewritten_norm for stem in _stems(original))


def standalone_question(llm_client, history, question: str) -> str:
    """Переписать уточняющий вопрос в самостоятельный. При любой неудаче вернуть исходный."""
    history = clean_history(history)
    if not llm_client or not is_followup_candidate(question, history):
        return question

    lines = []
    for i, t in enumerate(history, 1):
        lines.append(f'{i}. Вопрос: {t["q"]}')
        if t['a']:
            lines.append(f'   Ответ (начало): {t["a"]}')
    prompt = (
        'Ниже предыдущие вопросы беседы и новый вопрос пользователя. Если новый вопрос опирается на '
        'предыдущие (например, «а на твёрдость?»), перепиши его так, чтобы он был понятен сам по себе, '
        'на том же языке. Если в новом вопросе есть своя тема или предмет (например, другой материал, свойство или метод), он самостоятельный: верни его без изменений. Ничего из нового вопроса не убирай. '
        'Верни ТОЛЬКО текст вопроса, без пояснений и кавычек.\n\n'
        + '\n'.join(lines) + f'\n\nНовый вопрос: {question}')
    try:
        text = llm_client.ask([{'role': 'user', 'content': prompt}], max_tokens=200, temperature=0.1)
    except Exception:
        return question
    text = (text or '').strip().strip('«»"\'').strip()
    if not text or av.is_refusal(text) or len(text) > 6 * len(question) + 150 or '\n' in text:
        return question
    if not keeps_own_words(question, text):
        return question
    return text


def should_offer_general(result: Dict) -> bool:
    """Предложить ответ GigaChat, если вопрос по теме, а в статьях ответа нет."""
    if result.get('off_topic') or result.get('needs_key'):
        return False
    ans = (result.get('answer') or '').strip().lower()
    if not ans:
        return False
    if ans.startswith(NO_ANSWER_PREFIXES):
        return True
    return av.is_refusal(ans) and 'в найденных источниках' in ans


def general_answer(llm_client, question: str, history=None) -> Optional[str]:
    """Ответ из общих знаний GigaChat (без источников). None, если ответа нет."""
    if not llm_client:
        return None
    ctx = ''
    history = clean_history(history)
    if history:
        ctx = 'Предыдущие вопросы беседы: ' + '; '.join(t['q'] for t in history) + '\n\n'
    prompt = (
        'Ты помощник инженера по газотермическому напылению покрытий. Ответь на вопрос из общих знаний, '
        'кратко и по существу, на языке вопроса. Если не уверен в числах, прямо скажи, что значение '
        'нужно проверить. Не придумывай ссылки на статьи и не ставь номера источников в квадратных скобках.'
        + (GENERAL_TABLE_RULE if material_extract.is_properties_question(question) else '') + '\n\n'
        + ctx + f'Вопрос: {question}')
    try:
        text = llm_client.ask([{'role': 'user', 'content': prompt}], max_tokens=800, temperature=0.3)
    except Exception:
        return None
    text = _CITATION_RE.sub('', (text or '').strip())
    return text or None
