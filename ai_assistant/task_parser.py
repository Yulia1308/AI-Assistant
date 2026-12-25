# -*- coding: utf-8 -*-
"""
task_parser.py

Задание подбора режима текстом (задача 2.4). Технолог пишет задачу словами:
«Нужно покрытие из ПР-НХ16СР3 плазменным напылением, пористость не более 5 %, твёрдость не ниже 600 HV».
Из текста извлекаются материал, метод и требования; сначала это делает GigaChat (JSON), при его отказе
или неверном ответе - простые правила. Результат проверяется по справочникам (этап 0) и по моделям
(этап 1) и показывается таблицей на подтверждение: неизвестное помечается. Подбор запускается только
после подтверждения технологом.
"""

import json
import re
from typing import Dict, List, Optional

from . import model_builder as MB
from . import reference as REF
from .regime_advisor import OP_TEXT

PROPERTY_WORDS = (
    ('porosity_percent', ('пористост', 'porosity')),
    ('hardness', ('твёрдост', 'твердост', 'hardness', 'микротвёрдост', 'микротвердост')),
    ('bond_strength', ('прочност', 'сцеплен', 'адгези', 'bond', 'adhesion')),
)
LE_WORDS = ('не более', 'не выше', 'не больше', 'не превышает', 'не превышать', 'менее', 'ниже', 'до ', '≤', '<=', '<')
GE_WORDS = ('не менее', 'не ниже', 'не меньше', 'не хуже', 'минимум', 'от ', 'более', 'выше', '≥', '>=', '>')
UNIT_OK = {'porosity_percent': ('%',), 'hardness': ('hv',), 'bond_strength': ('мпа', 'mpa')}
_NUM = r'(\d+(?:[.,]\d+)?)'
_UNIT = r'\s*(%|hv[\d.,]*|мпа|mpa|гпа|gpa|кгс/мм2|кгс/мм²)?'


def _llm_json(llm, text: str) -> Optional[Dict]:
    if not llm:
        return None
    prompt = (
        'Извлеки из текста задания материал покрытия, метод напыления и требования к покрытию '
        '(свойство, знак, значение, единицы). Свойство - одно из: porosity_percent (пористость), '
        'hardness (твёрдость), bond_strength (прочность сцепления). Знак: "<=" для «не более», «не выше», '
        '"≥" заменяй на ">=" для «не менее», «не ниже». Верни ТОЛЬКО JSON вида '
        '{"material": "...", "method": "...", "requirements": [{"property": "...", "op": "<=", "value": 5, "unit": "%"}]}. '
        'Если чего-то нет в тексте, ставь null. Ничего не выдумывай.\n\nТекст: ' + text)
    try:
        raw = llm.ask([{'role': 'user', 'content': prompt}], max_tokens=400, temperature=0.0)
    except Exception:
        return None
    m = re.search(r'\{.*\}', raw or '', flags=re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _rules(text: str) -> Dict:
    """Запасной разбор без языковой модели: свойства, знаки и числа; метод и материал ищутся по справочникам."""
    low = text.lower().replace('ё', 'е')
    reqs = []
    for field, words in PROPERTY_WORDS:
        for w in words:
            pos = low.find(w.replace('ё', 'е'))
            if pos < 0:
                continue
            tail = low[pos: pos + 80]
            m = re.search(r'((?:не\s+)?(?:более|менее|выше|ниже|больше|меньше|превыша\w*|хуже)|минимум|до|от|[≤≥<>]=?)?\s*'
                          + _NUM + _UNIT, tail[len(w):])
            if not m:
                continue
            op_word = (m.group(1) or '').strip()
            op = None
            for words_ in (LE_WORDS, GE_WORDS):
                for ow in words_:
                    if op_word and (op_word == ow.strip() or op_word.startswith(ow.strip())):
                        op = '<=' if words_ is LE_WORDS else '>='
                        break
                if op:
                    break
            if op is None:
                op = '<=' if field == 'porosity_percent' else '>='
            reqs.append({'property': field, 'op': op, 'value': float(m.group(2).replace(',', '.')),
                         'unit': (m.group(3) or '').upper() if (m.group(3) or '').lower().startswith('hv') else m.group(3)})
            break
    return {'material': None, 'method': None, 'requirements': reqs}


def _words(text: str) -> List[str]:
    return [w[:6] for w in re.findall(r'[а-яёa-z]{4,}', (text or '').lower().replace('ё', 'е'))]


def candidates(con, table: str, text: Optional[str]) -> List[str]:
    """Названия из справочника, подходящие к написанию в задании (точное совпадение или общие основы слов)."""
    if not text:
        return []
    idx = REF._load_index(con, table)
    k = REF.key_of(text)
    if k in idx:
        return [idx[k]['name']]
    hits = []
    for key, rec in idx.items():
        if len(key) >= 4 and key in REF.key_of(text):
            hits.append((len(key) + 100, rec['name']))
    mine = set(_words(text))
    if mine:
        for rec in {r['name']: r for r in idx.values()}.values():
            theirs = set(_words(rec['name']))
            common = mine & theirs
            if common:
                hits.append((len(common), rec['name']))
    best, seen = [], set()
    for _, name in sorted(hits, key=lambda x: -x[0]):
        if name not in seen:
            seen.add(name)
            best.append(name)
    return best[:6]


_ABBR_RE = re.compile(r'\b[A-Z][A-Z\-]{2,8}\b')
_PHRASE_RE = re.compile(r'([а-яёa-z\-]+\s+(?:напылени\w+|наплавк\w+|металлизаци\w+|осаждени\w+))', re.I)


def _method_phrase(text: str) -> Optional[str]:
    """Метод словами из задания: аббревиатура (APS, HVOF) или «плазменным напылением»."""
    m = _PHRASE_RE.search(text)
    if m:
        return m.group(1)
    m = _ABBR_RE.search(text)
    return m.group(0) if m else None


def _find_in_text(con, table: str, text: str) -> Optional[str]:
    """Название метода/материала, которое прямо встречается в тексте задания."""
    idx = REF._load_index(con, table)
    ktext = REF.key_of(text)
    best = None
    for key, rec in idx.items():
        if len(key) >= 5 and key in ktext and (best is None or len(key) > len(best[0])):
            best = (key, rec['name'])
    return best[1] if best else None


def _unit_for(field: str, unit: Optional[str], value: float):
    """Привести единицы к единицам модели. Возвращает (значение, единица, сообщение или None)."""
    base = MB.PROPERTIES[field][1]
    u = (unit or '').strip().lower()
    if not u:
        return value, base, f'единицы не указаны, считаю в {base}'
    if field == 'porosity_percent':
        return (value, base, None) if u == '%' else (value, base, f'единицы «{unit}» не подходят, ожидается %')
    if field == 'hardness':
        return (value, base, None) if u.startswith('hv') else (value, base, f'единицы «{unit}» не поддержаны, ожидается HV')
    if u in ('мпа', 'mpa'):
        return value, base, None
    if u in ('гпа', 'gpa'):
        return value * 1000, base, 'ГПа пересчитаны в МПа'
    return value, base, f'единицы «{unit}» не поддержаны, ожидается МПа'


def parse_task(llm, con, text: str, groups: List[Dict]) -> Dict:
    """Разобрать задание и проверить. groups - результат regime_selector.list_groups (где есть модели)."""
    text = (text or '').strip()
    if not text:
        raise ValueError('Опишите задачу словами')
    data = _llm_json(llm, text)
    source = 'llm'
    rule = _rules(text)
    if not data or not isinstance(data.get('requirements'), list) or not data['requirements']:
        data, source = rule, 'rules'
        data['material'] = data['method'] = None
    if not data.get('method'):
        data['method'] = _find_in_text(con, REF.METHODS, text) or _method_phrase(text)
    if not data.get('material'):
        data['material'] = _find_in_text(con, REF.MATERIALS, text)

    out = {'source': source, 'text': text}
    models = {(g['method'], g['material']): {p['field'] for p in g['properties']} for g in groups}
    all_methods = sorted({g['method'] for g in groups})
    all_materials = sorted({g['material'] for g in groups})

    for name, table, options in (('method', REF.METHODS, all_methods), ('material', REF.MATERIALS, all_materials)):
        raw = data.get(name)
        cands = candidates(con, table, raw)
        field = {'raw': raw, 'value': None, 'status': 'error', 'message': None, 'options': options}
        if not raw and len(options) == 1:
            field.update(value=options[0], status='warn',
                         message='в задании не найден; предложен единственный вариант, по которому есть модели. Проверьте, что это он')
        elif not raw:
            field['message'] = 'не указан в задании, выберите'
        elif cands and cands[0] in options and (len(cands) == 1 or REF.key_of(cands[0]) == REF.key_of(raw)):
            field.update(value=cands[0], status='ok')
        elif cands:
            usable = [c for c in cands if c in options]
            if len(usable) == 1:
                field.update(value=usable[0], status='warn', message=f'«{raw}» понято как «{usable[0]}», проверьте')
            elif usable:
                field.update(value=usable[0], status='warn', message=f'«{raw}» подходит к нескольким записям, выберите: ' + '; '.join(usable))
            else:
                field.update(value=cands[0], status='warn', message=f'«{cands[0]}» есть в справочнике, но по нему нет моделей')
        else:
            field['message'] = f'«{raw}» нет в справочнике'
        out[name] = field

    reqs, seen = [], set()
    for r in data.get('requirements') or []:
        field = r.get('property')
        row = {'field': field, 'name': None, 'op': r.get('op'), 'op_text': None, 'value': None, 'unit': None,
               'status': 'ok', 'message': None}
        if field not in MB.PROPERTIES:
            row.update(status='error', message='неизвестное свойство, выберите из списка')
            reqs.append(row)
            continue
        row['name'] = MB.PROPERTIES[field][0]
        op = r.get('op')
        if op in ('≤', '<', '<='):
            op = '<='
        elif op in ('≥', '>', '>='):
            op = '>='
        row['op'] = op
        if op not in OP_TEXT:
            row.update(status='error', message='не понят знак «не более / не менее»')
        else:
            row['op_text'] = OP_TEXT[op]
        try:
            value = float(str(r.get('value')).replace(',', '.'))
        except (TypeError, ValueError):
            row.update(status='error', message='значение не число')
            reqs.append(row)
            continue
        value, unit, note = _unit_for(field, r.get('unit'), value)
        row.update(value=value, unit=unit)
        if note and row['status'] == 'ok':
            row.update(status='warn', message=note)
        if field in seen:
            row.update(status='error', message='свойство указано дважды')
        seen.add(field)
        reqs.append(row)
    out['requirements'] = reqs

    method, material = out['method']['value'], out['material']['value']
    group_fields = models.get((method, material))
    out['group_ok'] = group_fields is not None
    if method and material and group_fields is None:
        out['group_message'] = (f'Для «{method} | {material}» моделей нет. Есть для: '
                                + '; '.join(f'{m} | {t}' for m, t in sorted(models)) + '.')
    if group_fields is not None:
        for row in reqs:
            if row['field'] in MB.PROPERTIES and row['field'] not in group_fields:
                row.update(status='error', message='по этому свойству для выбранной группы нет модели')
    out['ready'] = (out['method']['status'] != 'error' and out['material']['status'] != 'error' and out['group_ok']
                    and bool(reqs) and all(r['status'] != 'error' for r in reqs))
    return out
