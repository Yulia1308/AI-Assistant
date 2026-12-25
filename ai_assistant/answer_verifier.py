# -*- coding: utf-8 -*-
"""
answer_verifier.py

Постобработка ответа LLM для RAG:
  1. verify_answer_numbers  — проверка, что каждое число из ответа есть в тексте
     источника, на который стоит ссылка (иначе — «нет в источниках» или
     «найдено в другом источнике»);
  2. renumber_citations     — ссылки [n] перенумеровываются по порядку первого
     упоминания, несуществующие номера удаляются;
  3. format_warning         — короткое предупреждение для пользователя.

Модуль не зависит от chromadb/GigaChat и тестируется отдельно.
"""

import re
from typing import Dict, List, Optional, Set, Tuple

CIT_RE = re.compile(r'\[\s*(\d+(?:\s*[,;]\s*\d+)*)\s*\]')
_NUM_RE = re.compile(r'(?<![\w])\d+(?:[.,]\d+)?')
_DISPLAY_MATH_RE = re.compile(r'\$\$.*?\$\$', re.DOTALL)
_SENT_SPLIT_RE = re.compile(r'(?<=[.!?])\s+|\n+')
_LIST_MARK_RE = re.compile(r'^\s*\d+[.)]\s+', re.MULTILINE)
_UNIT_AFTER_RE = re.compile(r'^\s?(?:%|°|градус|мм|мкм|см|нм)')


def _parse_cit(group: str) -> List[int]:
    return [int(x) for x in re.split(r'[,;]', group) if x.strip()]


def _norm_number(raw: str) -> Optional[str]:
    try:
        return format(float(raw.replace(',', '.')), '.10g')
    except ValueError:
        return None


_STANDARD_RE = re.compile(r'\b(?:ГОСТ(?:\s*Р)?|ISO|ИСО|ASTM|DIN|EN|ОСТ|СТО|ТУ|МИ)\s*[\d][\w.\-–/:]*', re.IGNORECASE)


def _clean_for_numbers(text: str) -> str:
    """Убрать разметку, из-за которой числа читаются неверно."""
    text = _STANDARD_RE.sub(" ", text)  # «ГОСТ 9.304-87», «ISO 9001» — не значения
    text = _DISPLAY_MATH_RE.sub(' ', text)
    text = text.replace('{,}', ',').replace('\\%', '%').replace('\\,', ' ')
    text = text.replace('\\(', ' ').replace('\\)', ' ').replace('$', ' ')
    text = _LIST_MARK_RE.sub('', text)
    return text


def number_set(text: str) -> Set[str]:
    """Все числа текста в нормализованном виде (запятая = точка)."""
    out = set()
    for m in _NUM_RE.finditer(text or ''):
        v = _norm_number(m.group(0))
        if v is not None:
            out.add(v)
    return out


def significant_numbers(text: str) -> List[Tuple[str, str]]:
    """Числа, которые имеет смысл проверять: (как в тексте, нормализованное)."""
    text = _clean_for_numbers(text)
    res = []
    for m in _NUM_RE.finditer(text):
        raw = m.group(0)
        v = _norm_number(raw)
        if v is None:
            continue
        is_int = ('.' not in raw and ',' not in raw)
        if is_int and len(raw) == 1:
            # одиночные цифры («3 входа», «2 этапа») слишком шумные,
            # проверяем только с процентом/градусом/размерностью
            if not _UNIT_AFTER_RE.match(text[m.end():m.end() + 8]):
                continue
        if is_int and len(raw) == 4 and 1900 <= int(raw) <= 2100:
            continue  # годы
        res.append((raw, v))
    return res


def split_sentences(text: str) -> List[str]:
    return [s for s in _SENT_SPLIT_RE.split(text) if s and s.strip()]


def verify_answer_numbers(answer: str, question: str,
                          source_texts: Dict[int, str]) -> Dict:
    """
    source_texts: {номер источника в контексте: объединённый текст его фрагментов}.
    Возвращает {'checked': int, 'issues': [...]}, где issue =
      {'number', 'status': 'unsupported'|'misattributed', 'sentence', 'cited', 'found_in'}.
    """
    per_source = {n: number_set(t) for n, t in source_texts.items()}
    all_nums: Set[str] = set()
    for s in per_source.values():
        all_nums |= s
    q_nums = number_set(question or '')

    checked = 0
    issues = []
    for sent in split_sentences(answer or ''):
        cited: List[int] = []
        for m in CIT_RE.finditer(sent):
            cited.extend(_parse_cit(m.group(1)))
        body = CIT_RE.sub(' ', sent)
        for raw, val in significant_numbers(body):
            if val in q_nums:
                continue
            checked += 1
            if any(val in per_source.get(c, ()) for c in cited):
                continue
            found_in = sorted(n for n, s in per_source.items() if val in s)
            if found_in:
                if cited:
                    issues.append({'number': raw, 'status': 'misattributed',
                                   'sentence': sent.strip(), 'cited': cited,
                                   'found_in': found_in})
                # предложение без ссылки, число есть в контексте — допускаем
            else:
                issues.append({'number': raw, 'status': 'unsupported',
                               'sentence': sent.strip(), 'cited': cited,
                               'found_in': []})
    return {'checked': checked, 'issues': issues}


def strip_unsupported(answer: str, report: Dict) -> str:
    """Удалить предложения, содержащие числа, которых нет ни в одном источнике."""
    bad = {i['sentence'] for i in report.get('issues', []) if i['status'] == 'unsupported'}
    if not bad:
        return answer
    lines = []
    for line in answer.split('\n'):
        parts = re.split(r'(?<=[.!?])\s+', line)
        kept = [p for p in parts if p.strip() not in bad]
        if kept:
            lines.append(' '.join(kept))
    return '\n'.join(lines)


def renumber_citations(answer: str, valid: Set[int]) -> Tuple[str, Dict[int, int]]:
    """
    Нумерует ссылки по порядку первого упоминания, удаляет номера,
    которых нет среди valid. Возвращает (новый текст, {старый номер: новый}).
    """
    order: List[int] = []
    for m in CIT_RE.finditer(answer):
        for n in _parse_cit(m.group(1)):
            if n in valid and n not in order:
                order.append(n)
    mapping = {old: i + 1 for i, old in enumerate(order)}

    def repl(m):
        new = sorted({mapping[n] for n in _parse_cit(m.group(1)) if n in mapping})
        return '[' + ', '.join(str(x) for x in new) + ']' if new else ''

    return CIT_RE.sub(repl, answer), mapping


def _short(sentence: str, limit: int = 90) -> str:
    s = re.sub(r'\s+([.,;:!?])', r'\1', CIT_RE.sub('', sentence)).strip()
    return s if len(s) <= limit else s[:limit].rstrip() + '…'


def format_warning(report: Dict, max_items: int = 5) -> str:
    """Короткое предупреждение под ответом (пустая строка, если проблем нет)."""
    issues = report.get('issues', [])
    if not issues:
        return ''
    lines = ['Автопроверка чисел: часть значений не подтверждена источниками. '
             'Проверьте их по первоисточнику.']
    seen = set()
    for it in issues:
        key = (it['number'], it['status'])
        if key in seen:
            continue
        seen.add(key)
        if len(seen) > max_items:
            break
        if it['status'] == 'unsupported':
            lines.append(f"• {it['number']} — не найдено ни в одном из источников («{_short(it['sentence'])}»)")
        else:
            lines.append(f"• {it['number']} — есть в другом источнике, чем указано в ссылке («{_short(it['sentence'])}»)")
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Упрощение «математики» вокруг чисел и химических формул
# ---------------------------------------------------------------------------
_INLINE_MATH_RE = re.compile(r'(?<!\$)\$(?![\$\s])([^$\n]{1,80}?)(?<=\S)\$(?![\$\d])|\\\(([^\n]{1,80}?)\\\)')
_SUB = str.maketrans('0123456789+-', '₀₁₂₃₄₅₆₇₈₉₊₋')
_SUP = str.maketrans('0123456789+-', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻')
_COMPLEX_TOKENS = ('\\frac', '\\sum', '\\int', '\\sqrt', '\\cdot', '\\times', '\\left',
                   '\\begin', '\\alpha', '\\beta', '\\rho', '\\sigma', '\\lambda', '\\Delta',
                   '\\eta', '\\mu', '=')


def _simplify_math(expr: str) -> Optional[str]:
    """Вернуть обычный текст для простых выражений (числа, единицы, Al_2O_3); иначе None."""
    e = expr.strip()
    if any(tok in e for tok in _COMPLEX_TOKENS):
        # выражения вида «U = 35 В» упрощаем: переменная и число без сложных команд
        if '=' in e and not any(t in e for t in _COMPLEX_TOKENS if t != '='):
            pass
        else:
            return None
    e = re.sub(r'\\(?:mathrm|text|textrm|mathit)\{([^{}]*)\}', r'\1', e)
    e = e.replace('\\%', '%').replace('\\,', ' ').replace('\\;', ' ').replace('\\ ', ' ')
    e = e.replace('\\approx', '≈').replace('\\pm', '±').replace('\\degree', '°')
    e = e.replace('\\circ', '°').replace('\\mu', 'мк').replace('{,}', ',')
    e = re.sub(r'_\{?([0-9+\-]+)\}?', lambda m: m.group(1).translate(_SUB), e)
    e = re.sub(r'\^\{?([0-9+\-]+)\}?', lambda m: m.group(1).translate(_SUP), e)
    if '\\' in e or '{' in e or '}' in e or '_' in e or '^' in e:
        return None
    e = re.sub(r'\s*=\s*', ' = ', e)
    e = re.sub(r'\s+', ' ', e).strip()
    e = e.replace('−', '–')
    return e or None


def unwrap_simple_math(text: str) -> str:
    """
    Убирает $...$ и \\(...\\) вокруг простых чисел/единиц/химформул, чтобы они не
    рисовались курсивным «математическим» шрифтом. Настоящие формулы ($$...$$ и
    выражения с \\frac, \\sum и т. п.) остаются без изменений.
    """
    def repl(m):
        expr = m.group(1) if m.group(1) is not None else m.group(2)
        simple = _simplify_math(expr)
        return simple if simple is not None else m.group(0)
    return _INLINE_MATH_RE.sub(repl, text)


def is_refusal(answer: str) -> bool:
    """Ответ вида «в найденных источниках этого нет» без единой ссылки
    либо стандартная отговорка GigaChat про «чувствительные темы»."""
    a = (answer or '').lower()
    if ('в найденных источниках' in a and 'нет' in a) and not CIT_RE.search(a):
        return True
    censor = ('чувствительными темами', 'чувствительные темы', 'могут создавать некорректные ответы',
              'ответы на вопросы, связанные с чувствительными', 'генеративные языковые модели',
              'не обладают собственным мнением')
    return any(m in a for m in censor)
