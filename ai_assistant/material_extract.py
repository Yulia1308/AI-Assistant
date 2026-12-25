#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
material_extract.py

Из ответа ассистента («Найди плотность, теплопроводность ... никеля») достаёт числовые свойства
материала для записи в справочник: GigaChat возвращает JSON, дальше обычный код приводит единицы
к принятым в базе, проверяет правдоподобие и отбрасывает то, что распознать нельзя.

Единицы в базе: плотность кг/м³, теплопроводность Вт/(м·К), теплоёмкость Дж/(кг·К),
температура плавления °C, КТР 10⁻⁶/К, твёрдость HV.
"""

import json
import re
from typing import Dict, List, Optional

# поле -> (название, единицы в базе, допустимый диапазон)
FIELDS = {
    'density': ('Плотность', 'кг/м³', (500, 23000)),
    'thermal_conductivity': ('Теплопроводность', 'Вт/м·К', (0.01, 450)),
    'heat_capacity': ('Теплоёмкость', 'Дж/кг·К', (100, 5000)),
    'melting_point': ('Температура плавления', '°C', (-40, 4000)),
    'thermal_expansion_coef': ('КТР', '10⁻⁶/К', (0.1, 35)),
    'hardness': ('Твёрдость', 'HV', (10, 3000)),
    'elastic_modulus': ('Модуль упругости', 'ГПа', (1, 1000)),
    'poisson': ('Коэффициент Пуассона', '', (0.0, 0.5)),
}

NAME_SYNONYMS = {
    'density': ('плотност', 'density'),
    'thermal_conductivity': ('теплопроводност', 'thermal conductivity', 'conductivity'),
    'heat_capacity': ('теплоёмкост', 'теплоемкост', 'heat capacity', 'specific heat'),
    'melting_point': ('плавлен', 'melting'),
    'thermal_expansion_coef': ('ктр', 'расширен', 'expansion', 'ктлр'),
    'hardness': ('твёрдост', 'твердост', 'hardness', 'hv'),
    'elastic_modulus': ('модуль упругост', 'модуль юнга', 'elastic modulus', 'young'),
    'poisson': ('пуассон', 'poisson'),
}

# русские названия элементов -> обозначение (как материалы названы в базе)
ELEMENT_NAMES = {
    'никель': 'Ni', 'алюминий': 'Al', 'хром': 'Cr', 'молибден': 'Mo', 'вольфрам': 'W',
    'титан': 'Ti', 'гафний': 'Hf', 'углерод': 'C', 'железо': 'Fe', 'медь': 'Cu', 'кобальт': 'Co',
    'ниобий': 'Nb', 'тантал': 'Ta', 'цирконий': 'Zr', 'иттрий': 'Y', 'кремний': 'Si', 'бор': 'B',
}


def _norm(text: str) -> str:
    return (text or '').lower().replace('ё', 'е').strip()


def field_for_name(name: str) -> Optional[str]:
    n = _norm(name)
    for field, keys in NAME_SYNONYMS.items():
        if any(_norm(k) in n for k in keys):
            return field
    return None


_SUPERSCRIPTS = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁻', '0123456789-')


def _unit_key(unit: str) -> str:
    """Упрощённая запись единицы: без пробелов, точек, скобок, «·», «/», «^», в нижнем регистре, минус сохраняется."""
    return re.sub(r'[\s·*/().^]+', '', _norm(unit).translate(_SUPERSCRIPTS))


_ZERO_UNITS = ('', '1')


def convert(field: str, value: float, unit: str) -> Optional[float]:
    """Привести значение к единицам базы по приложению Д. None - единицы не распознаны (идёт в «проверить»)."""
    u = _unit_key(unit)
    if field == 'density':
        if u in ('кгм3', 'kgm3', ''):
            return value
        if u in ('гсм3', 'gcm3', 'гмл', 'gml', 'тм3', 'tm3'):
            return value * 1000
        return None
    if field == 'thermal_conductivity':
        if u in ('втмк', 'wmk', 'втм-1к-1', 'втм°c', 'втм°с', 'wm°c', ''):
            return value
        if u in ('втсмк', 'wcmk'):
            return value * 100
        if u in ('калсмс°c', 'калсмс°с', 'калсмсc', 'калсмск', 'calcms°c'):
            return value * 418.7
        return None
    if field == 'heat_capacity':
        if u in ('джкгк', 'jkgk', ''):
            return value
        if u in ('кджкгк', 'kjkgk', 'джгк', 'jgk'):
            return value * 1000
        if u in ('калг°c', 'калг°с', 'калгк', 'calg°c'):
            return value * 4187
        return None                      # в том числе Дж/(моль·К): молярная теплоёмкость автоматически не переводится
    if field == 'melting_point':
        if u in ('c', 'с', '°c', '°с', 'градc', 'градс', ''):
            return value
        if u in ('k', 'к'):
            return value - 273.15
        if u in ('°f', 'f'):
            return (value - 32) * 5 / 9
        return None
    if field == 'thermal_expansion_coef':
        if u in ('', 'ppmк', 'ppmk', 'ppm°c', 'ppm°с', 'мкмммк', 'мкммк', 'µmmk', 'μmmk', 'мкмм°c'):
            return value
        if u.startswith('10-6') and u[4:] in ('', 'к', 'k', '1к', '1k', '°c', '°с', 'c', 'с', 'к-1', 'k-1', '°c-1'):
            return value
        if u in ('1e-6к', '1e-6k'):
            return value
        if u in ('1к', '1k', 'к-1', 'k-1', '°c-1', '1°c', '°с-1'):
            return value * 1e6 if value < 1e-2 else value
        return None
    if field == 'hardness':
        if u in ('hv', 'hv10', 'hv0.3', 'hv03', 'кгсмм2', ''):
            return value
        return None
    if field == 'elastic_modulus':
        if u in ('гпа', 'gpa', ''):
            return value
        if u in ('мпа', 'mpa'):
            return value / 1000
        if u in ('па', 'pa'):
            return value / 1e9
        if u in ('кгсмм2', 'kgfmm2'):
            return value * 0.00981
        return None
    if field == 'poisson':
        if u in _ZERO_UNITS:
            return value
        return None
    return None


_INTERVAL_RE = re.compile(r'(-?\d+(?:[.,]\d+)?)\s*(?:°\s*[CС]?|[CС])?\s*[–—-]\s*(-?\d+(?:[.,]\d+)?)\s*(?:°\s*)?(?:[CС]|K|К)(?![A-Za-zА-Яа-я])')


def interval_low(condition: str) -> Optional[float]:
    """Нижняя граница температурного интервала («20–800 °C» → 20) в °C; None, если интервала нет."""
    m = _INTERVAL_RE.search(condition or '')
    if not m:
        return None
    lo = float(m.group(1).replace(',', '.'))
    return round(lo - 273.15, 2) if re.search(r'(K|К)\s*$', m.group(0)) else lo


_TEMP_RE = re.compile(r'(-?\d+(?:[.,]\d+)?)\s*(?:°\s*)?(C|С|K|К)(?![A-Za-zА-Яа-я])')


def parse_temp(condition: str) -> Optional[float]:
    """Температура из текста условий («при 20 °C», «при 1273 K») в °C; None, если не указана."""
    if _INTERVAL_RE.search(condition or ''):
        return None
    m = _TEMP_RE.search(condition or '')
    if not m:
        return None
    t = float(m.group(1).replace(',', '.'))
    return round(t - 273.15, 2) if m.group(2) in ('K', 'К') else t


TABLE_RULE = ('10. Вопрос о характеристиках материала (плотность, теплопроводность, теплоёмкость, температура '
              'плавления, КТР, твёрдость, модуль упругости, коэффициент Пуассона): выведи ответ таблицей markdown '
              'со столбцами «Материал | Свойство | Значение | Единицы | Условия | Источник». В столбце «Материал» пиши '
              'материал так, как он назван в источнике, с уточнением (сплав на основе никеля, основа, подслой, '
              'покрытие), не заменяй сплав чистым элементом. В «Условиях» пиши температуру или состояние из '
              'источника, например «при комнатной температуре». В последнем столбце ссылка на '
              'номер источника [N]. Одна строка на одно значение, значения при разных температурах отдельными '
              'строками. В ячейках только короткие значения, без предложений и без тегов <br>. Если значения '
              'характеристики в контексте нет, не выводи для неё строку (перечисли такие характеристики одной '
              'фразой под таблицей). Не подставляй число другой характеристики: например, КТР (10⁻⁶/К) не '
              'является теплопроводностью (Вт/(м·К)), а плотность покрытия не равна плотности материала. '
              'Указывай, к какому материалу относится значение (основа, подслой, покрытие).')
_PROP_WORDS = ('плотност', 'теплопроводност', 'теплоемк', 'теплоёмк', 'температур плавлен', 'плавлен', 'ктр',
               'коэффициент теплового расширения', 'твердост', 'твёрдост', 'модул упругост', 'модуль упругост',
               'модуль юнга', 'пуассон', 'density', 'thermal conductivity',
               'heat capacity', 'melting point', 'hardness', 'elastic modulus', 'poisson')


def is_properties_question(question: str) -> bool:
    """Вопрос о характеристиках материала: ответ нужно выводить таблицей, чтобы её можно было сохранить."""
    q = _norm(question)
    return any(_norm(w) in q for w in _PROP_WORDS)


def build_prompt(question: str, answer: str) -> str:
    return (
        'Из ответа ассистента выпиши числовые свойства ОДНОГО материала. Верни ТОЛЬКО JSON без пояснений:\n'
        '{"material": "название материала как в ответе, с уточнением (сплав, основа, подслой), если оно есть", "properties": ['
        '{"name": "плотность", "value": 8900, "unit": "кг/м³", "condition": "при 20 °C", "page": "5", "source_num": 1}]}\n'
        'Правила: бери только числа, которые есть в ответе, ничего не придумывай. value - одно число. '
        'condition - условия измерения (температура и т.п.), если указаны, иначе пустая строка. '
        'source_num - номер источника из квадратных скобок рядом со значением, если он есть, иначе null. '
        'page - страница источника, если она указана, иначе пустая строка. Значения при разных температурах '
        'выписывай отдельными элементами. '
        'Если числовых свойств материала в ответе нет, верни {"material": "", "properties": []}.\n\n'
        f'Вопрос: {question}\n\nОтвет:\n{answer}')


def parse_json(text: str) -> Optional[Dict]:
    if not text:
        return None
    start = text.find('{')
    if start < 0:
        return None
    body = text[start:]
    end = body.rfind('}')
    candidates = [body[:end + 1]] if end >= 0 else []
    # модель могла оборвать ответ на середине: берём всё до последнего целого свойства и закрываем скобки
    cut = body.rfind('},')
    if cut >= 0:
        candidates.append(body[:cut + 1] + ']}')
    for cand in candidates:
        cand = re.sub(r',\s*([}\]])', r'\1', cand)      # лишние запятые перед закрывающей скобкой
        try:
            data = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _to_float(v) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = v.strip().replace(',', '.').replace(' ', '')
        t = t.replace('×10', 'e').replace('·10', 'e').replace('⁻', '-')
        try:
            return float(t)
        except ValueError:
            return None
    return None


def normalize(data: Dict) -> Dict:
    """Привести ответ модели к строкам для записи. Нераспознанное попадает в skipped."""
    rows, skipped, seen = [], [], set()
    for item in (data.get('properties') or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '')
        field = field_for_name(name)
        if not field:
            skipped.append(f'«{name}»: это свойство не хранится в справочнике')
            continue
        value = _to_float(item.get('value'))
        if value is None:
            skipped.append(f'{FIELDS[field][0]}: значение не распознано')
            continue
        converted = convert(field, value, str(item.get('unit') or ''))
        if converted is None:
            skipped.append(f'{FIELDS[field][0]}: единицы «{item.get("unit")}» не распознаны')
            continue
        lo, hi = FIELDS[field][2]
        if not (lo <= converted <= hi):
            skipped.append(f'{FIELDS[field][0]}: значение {converted:g} {FIELDS[field][1]} выглядит неправдоподобно')
            continue
        condition = str(item.get('condition') or '').strip()
        key = (field, _norm(condition))
        if key in seen:
            skipped.append(f'{FIELDS[field][0]}: найдено несколько значений при одних условиях, взято первое')
            continue
        seen.add(key)
        sn = item.get('source_num')
        rows.append({
            'field': field, 'title': FIELDS[field][0], 'unit': FIELDS[field][1],
            'value': round(converted, 6), 'condition': condition, 'temp_c': parse_temp(condition),
            'page': str(item.get('page') or '').strip(),
            'source_num': sn if isinstance(sn, int) else None,
        })
    return {'material': str(data.get('material') or '').strip(), 'rows': rows, 'skipped': skipped}


def extract_material_values(llm_client, question: str, answer: str) -> Dict:
    """Запрос к GigaChat и нормализация. При сбое вернёт пустой результат с причиной."""
    empty = {'material': '', 'rows': [], 'skipped': []}
    if not llm_client:
        return {**empty, 'error': 'GigaChat недоступен'}
    data = None
    for _attempt in range(2):                      # ответ модели иногда приходит в неверном виде: один повтор
        try:
            text = llm_client.ask([{'role': 'user', 'content': build_prompt(question, answer)}],
                                  max_tokens=1500, temperature=0.0)
        except Exception:
            return {**empty, 'error': 'Не удалось получить данные от GigaChat'}
        data = parse_json(text)
        if data is not None:
            break
    if data is None:
        return {**empty, 'error': 'Не удалось выделить значения из ответа. Нажмите «Повторить».'}
    return normalize(data)


def match_material(name: str, materials: List[Dict]) -> Optional[int]:
    """Найти материал в базе по названию из вопроса: точно, по русскому названию элемента, по вхождению."""
    n = _norm(name)
    if not n:
        return None
    by_name = {_norm(m['name']): m['material_id'] for m in materials}
    if n in by_name:
        return by_name[n]
    symbol = ELEMENT_NAMES.get(n) or next((s for k, s in ELEMENT_NAMES.items() if n.startswith(k[:-1])), None)
    if symbol and _norm(symbol) in by_name:
        return by_name[_norm(symbol)]
    for key, mid in by_name.items():
        if len(key) >= 3 and (key in n or n in key):
            return mid
    return None
