#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
units.py

Единые единицы измерения для параметров режимов напыления.

Параметры хранятся как «ключ: значение с единицами» (например, «дистанция напыления»: «12 см»).
Здесь такая запись разбирается и переводится в основные единицы (дистанция в мм, температура в °C,
ток в А и т.д.). Исходная запись и исходные единицы сохраняются рядом, чтобы перевод можно было
проверить. Правила (какие ключи считать одним параметром, основные единицы, коэффициенты, допустимые
диапазоны) лежат в units_config.json и дополняются без изменения программы.

Главное правило: если программа не уверена, она ничего не угадывает, а возвращает причину для
ручной проверки (поле issues).
"""

import ast
import json
import os
import re
from typing import Dict, List, Optional, Tuple

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'units_config.json')

_config_cache: Optional[Dict] = None


def load_config(path: str = None, reload: bool = False) -> Dict:
    global _config_cache
    if path is not None:
        with open(path, encoding='utf-8') as f:
            return _compile_config(json.load(f))
    if _config_cache is None or reload:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            _config_cache = _compile_config(json.load(f))
    return _config_cache


def _compile_config(cfg: Dict) -> Dict:
    for rule in cfg['parameters']:
        rule['_pat'] = [re.compile(p) for p in rule['patterns']]
        rule['_exc'] = [re.compile(p) for p in rule.get('exclude', [])]
    unit_index: Dict[str, List[Tuple[str, float]]] = {}
    for dim, d in cfg['dimensions'].items():
        for name, factor in d['units'].items():
            unit_index.setdefault(name, []).append((dim, factor))
    cfg['_unit_index'] = unit_index
    cfg['_gas'] = {g: [re.compile(p) for p in pats] for g, pats in cfg.get('gas_names', {}).items()}
    return cfg


# ---------------------------------------------------------------------------
# Разбор записи «число(а) + единицы»

_DASHES = '‒–—―−﹣－'
_NUM = r'\d+(?:[.,]\d+)?'
_APPROX_RE = re.compile(r'^\s*(?:≈|~|около|порядка|approx\.?|about|ca\.?)', re.I)
_UPPER_RE = re.compile(r'^\s*(?:до|менее|не более|не выше|<|≤|below|up to|max\.?)(?=\s|\d|$)', re.I)
_LOWER_RE = re.compile(r'^\s*(?:более|свыше|не менее|не ниже|>|≥|above|min\.?)(?=\s|\d|$)', re.I)
_SCI_RE = re.compile(r'(\d+(?:[.,]\d+)?)\s*[·×xX*]\s*10\s*\^?\s*([\-+]?\d+|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)')
_SUP = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺', '0123456789-+')


def _to_float(token: str) -> float:
    return float(token.replace(',', '.'))


def _prepare(text) -> str:
    s = str(text).replace('\xa0', ' ').strip()
    for d in _DASHES:
        s = s.replace(d, '-')
    s = s.replace('÷', '-')
    s = re.sub(r'мм\s*рт\.?\s*ст\.?|mm\s*Hg', 'Торр', s, flags=re.I)
    # 1,5·10³ -> 1500
    def sci(m):
        try:
            return format(_to_float(m.group(1)) * 10 ** int(m.group(2).translate(_SUP)), '.15f').rstrip('0').rstrip('.') or '0'
        except (ValueError, OverflowError):
            return m.group(0)
    s = _SCI_RE.sub(sci, s)
    s = re.sub(r'(?<![\w.,])(\d+(?:[.,]\d+)?)[eE]([+-]?\d+)(?!\d)', sci, s)
    # Пробел между группами цифр однозначен. Запятая может быть десятичной.
    s = re.sub(r'(?<=\d)[ \u202f](?=\d{3}(?:\D|$))', '', s)
    # «2500K», «800°C», «55л/мин» -> число, пробел, единицы
    s = re.sub(r'(?<=\d)(?=[A-Za-zА-Яа-яµμ°º℃″])(?![eE][+\-]?\d)', ' ', s)
    return s


def _numbers(s: str) -> List[Tuple[float, int, int]]:
    out = []
    for m in re.finditer(r'(?<![\w.])' + _NUM + r'(?![\w])|(?<![\w.])' + _NUM + r'(?=\s*[A-Za-zА-Яа-яµμ°º℃″])', s):
        out.append((_to_float(m.group(0)), m.start(), m.end()))
    return out


def _unit_tokens(s: str) -> List[str]:
    """Кандидаты в единицы: слова, оставшиеся после удаления чисел и служебных слов."""
    t = re.sub(r"[\[\]()'\";±≈~<>≤≥=]", ' ', s)
    t = re.sub(r'\b(от|до|и|по|не|более|менее|около|порядка|свыше|from|to|about|approx|up)\b', ' ', t, flags=re.I)
    tokens = []
    for tok in re.split(r'[\s;,]+', t):
        tok = tok.strip(':;').rstrip(',')
        if not tok or re.fullmatch(r'[\d.,+\-]+', tok):
            continue
        tok = tok.strip('-+')
        if tok:
            tokens.append(tok)
    return tokens


def _normalize_unit_token(tok: str) -> str:
    return tok.replace('−', '-').replace('⁻¹', '-1').replace('^-1', '-1').replace('м³', 'м3')\
              .replace('³', '3').replace('²', '2').replace('мкм.', 'мкм')


def _find_unit(tokens: List[str], cfg: Dict) -> Tuple[Optional[str], Optional[List[Tuple[str, float]]]]:
    """Первый токен, который является известной единицей: (запись единицы, [(измерение, коэффициент)])."""
    index = cfg['_unit_index']
    for tok in tokens:
        t = _normalize_unit_token(tok)
        for cand in (t, t.rstrip('.'),):
            if cand in index:
                return cand, index[cand]
        low = t.lower()
        for name, v in index.items():
            if name.lower() == low and low not in ('c', 'с', 'k', 'к', 'f'):
                return name, v
    return None, None


def parse_quantity(raw) -> Dict:
    """
    Разобрать запись значения из статьи.

    Возвращает словарь: kind (exact / range / approx / upper / lower / list / truncated / text),
    value (одно число для модели или None), min, max, sd, numbers (все найденные числа),
    unit_text (найденная единица), tokens (прочие слова), raw (исходная запись).
    Значения возвращаются в ИСХОДНЫХ единицах; перевод делает normalize_value.
    """
    cfg = load_config()
    raw_text = '' if raw is None else str(raw)
    res = {'raw': raw_text, 'kind': 'text', 'value': None, 'min': None, 'max': None, 'sd': None,
           'numbers': [], 'unit_text': None, 'unit_options': None, 'tokens': []}
    if not raw_text.strip():
        return res

    # список значений в виде ['651 m/s', '644 m/s']
    stripped = raw_text.strip()
    if stripped.startswith('[') and stripped.endswith(']'):
        try:
            items = ast.literal_eval(stripped)
            if isinstance(items, (list, tuple)):
                parts = [parse_quantity(x) for x in items]
                nums = [n for p in parts for n in p['numbers']]
                unit = next((p['unit_text'] for p in parts if p['unit_text']), None)
                opts = next((p['unit_options'] for p in parts if p['unit_options']), None)
                res.update(kind='list' if nums else 'text', numbers=nums, unit_text=unit, unit_options=opts)
                if nums:
                    res['min'], res['max'] = min(nums), max(nums)
                return res
        except (ValueError, SyntaxError):
            pass

    s = _prepare(raw_text)
    tokens = _unit_tokens(s)
    unit, opts = _find_unit(tokens, cfg)
    res['unit_text'], res['unit_options'] = unit, opts
    res['tokens'] = [t for t in tokens if _normalize_unit_token(t) != unit]
    if unit:
        # цифры внутри единицы («g·min-1», «м3/ч») не считаются числами значения
        for t in tokens:
            if _normalize_unit_token(t) == unit:
                s = s.replace(t, ' ', 1)
                break
    nums = _numbers(s)
    res['numbers'] = [n for n, _, _ in nums]

    if not nums:
        return res

    values = res['numbers']
    first_start = nums[0][1]
    lead = s[:first_start]

    # обрезанная запись: «-230 А», «-23 см» (первое число диапазона потерялось)
    if lead.strip() == '-' or re.match(r'^\s*-\s*$', lead):
        res['kind'] = 'truncated'
        res['min'] = res['max'] = values[0]
        return res
    # «А, 500 А, 600 А»: перед первым числом висит только единица, значит, часть значений потеряна
    if len(values) > 1 and re.search(r'^[^\d]+,\s*$', lead + ',') and lead.strip() and unit and lead.strip().strip(',') == unit:
        res['kind'] = 'list'
        res['min'], res['max'] = min(values), max(values)
        return res

    if _UPPER_RE.match(s):
        res.update(kind='upper', max=values[-1])
        return res
    if _LOWER_RE.match(s):
        res.update(kind='lower', min=values[0])
        return res

    # a ± b
    m = re.search(r'(' + _NUM + r')\s*±\s*(' + _NUM + r')', s)
    if m:
        res.update(kind='exact', value=_to_float(m.group(1)), sd=_to_float(m.group(2)))
        return res

    # диапазон: «280-300», «от 300 до 3600», «4-8», «(2-10)», «280 to 300»
    rng = re.search(r'(' + _NUM + r')\s*(?:-|…|\.\.\.|до|to)\s*(' + _NUM + r')', s)
    if rng and (len(values) == 2 or re.search(r'от\s+' + _NUM + r'\s+до', s)):
        a, b = _to_float(rng.group(1)), _to_float(rng.group(2))
        if a > b:
            a, b = b, a
        res.update(kind='range', min=a, max=b, value=round((a + b) / 2, 6))
        return res

    if len(values) == 1:
        res.update(kind='approx' if _APPROX_RE.match(s) else 'exact', value=values[0])
        return res

    res.update(kind='list', min=min(values), max=max(values))
    return res


# ---------------------------------------------------------------------------
# Перевод единиц

def _temp_kind(unit: str, cfg: Dict) -> Optional[str]:
    for kind, names in cfg['temperature_units'].items():
        if unit in names:
            return kind
    return None


def _to_celsius(x: float, kind: str) -> float:
    if kind == 'kelvin':
        return x - 273.15
    if kind == 'fahrenheit':
        return (x - 32) * 5 / 9
    return x


def _convert(x: float, factor_from: float, factor_to: float) -> float:
    return x * factor_from / factor_to


def match_rule(key: str) -> Optional[Dict]:
    """Правило параметра по названию ключа (первое подходящее)."""
    cfg = load_config()
    k = str(key).lower().replace('ё', 'е').replace('_', ' ').strip()
    for rule in cfg['parameters']:
        if any(p.search(k) for p in rule['_pat']) and not any(p.search(k) for p in rule['_exc']):
            return rule
    return None


def gas_of(key: str, raw: str = '') -> Optional[str]:
    """Вид газа по названию ключа или значению (хранится отдельно от расхода)."""
    cfg = load_config()
    text = f'{key} {raw}'.lower()
    for gas, pats in cfg['_gas'].items():
        if any(p.search(text) for p in pats):
            return gas
    return None


def _fmt(x: Optional[float]) -> Optional[float]:
    if x is None:
        return None
    return round(x, 6) if abs(x) < 1e-3 else round(x, 4)


def normalize_value(key: str, raw) -> Dict:
    """
    Привести одно значение к основным единицам.

    Возвращает запись: key (основной ключ), orig_key, raw, kind, value/min/max/sd (в основных единицах),
    unit (основная), orig_unit (единицы из статьи), converted (True, если число изменилось),
    gas (для расходов), issues (причины для ручной проверки; пусто - всё в порядке).
    """
    cfg = load_config()
    q = parse_quantity(raw)
    rule = match_rule(key)
    rec = {'key': rule['key'] if rule else str(key), 'orig_key': str(key), 'raw': q['raw'],
           'kind': q['kind'], 'value': None, 'min': None, 'max': None, 'sd': q['sd'],
           'unit': '', 'orig_unit': q['unit_text'] or '', 'converted': False, 'issues': []}
    issues = rec['issues']

    gas = gas_of(key, q['raw']) if rule and rule['dimension'] == 'flow' else None
    if gas:
        rec['gas'] = gas

    if q['kind'] == 'text' or re.search(r'увелич|уменьш|повыш|снижен|в\s+\d[\d\-,. ]*\s*раз', q['raw'], re.I):
        rec['kind'] = 'text'
        rec['unit'] = q['unit_text'] or ''
        return rec
    if q['kind'] == 'truncated':
        issues.append('запись обрезана (потеряно первое число диапазона)')
        rec['unit'] = q['unit_text'] or ''
        return rec

    if re.search(r'(?<![\d.,])[1-9]\d*[,.]\d{3}(?![\d.,])', q['raw']) and ',' in q['raw']:
        issues.append('неоднозначный разделитель: десятичная запятая или разделитель тысяч')
        return rec
    if str(key).strip().casefold() in ('пористость', 'porosity') and '%' not in q['raw'] and '%' not in str(key):
        issues.append('неясно, пористость указана в долях или процентах')
        return rec

    vals = {'value': q['value'], 'min': q['min'], 'max': q['max'], 'sd': q['sd']}
    unit_text, options = q['unit_text'], q['unit_options']

    # --- известный параметр: единицы обязательны и должны подходить по смыслу ---
    if rule:
        dim = rule['dimension']
        main_unit = rule['unit']
        rec['unit'] = main_unit
        if dim == 'count':
            if q['kind'] in ('exact', 'approx', 'range', 'list'):
                rec.update({k: vals[k] for k in ('value', 'min', 'max')})
            return _finish(rec, rule, cfg)
        if dim == 'temperature':
            return _normalize_temperature(rec, vals, unit_text, rule, cfg)
        if not unit_text:
            left = ' '.join(q['tokens'][:3])
            issues.append(f'не распознаны единицы: «{left}»' if left else 'не распознаны единицы: в записи их нет')
            return rec
        match = [(d, f) for d, f in (options or []) if d == dim]
        if not match:
            dims = ', '.join(sorted({d for d, _ in (options or [])})) or '—'
            issues.append(f'единицы «{unit_text}» не подходят для параметра «{rule["key"]}» (ожидалась величина: {dim}, найдена: {dims})')
            return rec
        f_from = match[0][1]
        f_to = cfg['dimensions'][dim]['units'].get(main_unit)
        if f_to is None:
            issues.append(f'в словаре нет основной единицы «{main_unit}»')
            return rec
        for k in ('value', 'min', 'max', 'sd'):
            if vals[k] is not None:
                rec[k] = vals[k] if f_from == f_to else _fmt(_convert(vals[k], f_from, f_to))
        rec['converted'] = abs(f_from - f_to) > 1e-12
        # давление без уточнения «в камере»: малые значения в Па/мбар относятся к камере, а не к газу
        if rule['key'] == 'Давление газа' and rec['value'] is not None and rec['value'] < 0.05 \
                and re.match(r'^\s*давление\s*$', str(key), re.I):
            alt = next(r for r in cfg['parameters'] if r['key'] == 'Давление в камере')
            to2 = cfg['dimensions']['pressure']['units']['кПа']
            for k in ('value', 'min', 'max', 'sd'):
                if vals[k] is not None:
                    rec[k] = _fmt(_convert(vals[k], f_from, to2))
            rec.update(key=alt['key'], unit='кПа')
            rule = alt
        return _finish(rec, rule, cfg)

    # --- неизвестный параметр: кроме температуры, ничего не пересчитываем ---
    rec['unit'] = unit_text or ''
    rec.update({k: vals[k] for k in ('value', 'min', 'max')})
    if not unit_text and 'температур' in str(key).lower():
        top = max([v for v in (vals['value'], vals['min'], vals['max']) if v is not None] or [0])
        if top > cfg.get('temperature_no_unit_review_above', 1500):
            issues.append(f'температура {top:g} без единиц (возможно, кельвины): не угадываю, нужна проверка')
    if unit_text and options and any(d == 'temperature' for d, _ in options):
        kind = _temp_kind(unit_text, cfg)
        if kind in ('kelvin', 'fahrenheit'):
            for k in ('value', 'min', 'max'):
                if vals[k] is not None:
                    rec[k] = _fmt(_to_celsius(vals[k], kind))
            rec['unit'] = '°C'
            rec['converted'] = True
    return rec


def _normalize_temperature(rec: Dict, vals: Dict, unit_text: Optional[str], rule: Dict, cfg: Dict) -> Dict:
    issues = rec['issues']
    threshold = cfg.get('temperature_no_unit_review_above', 1500)
    kind = _temp_kind(unit_text, cfg) if unit_text else None
    if kind is None:
        biggest = max([v for v in (vals['value'], vals['min'], vals['max']) if v is not None] or [0])
        if unit_text:
            issues.append(f'не распознаны единицы температуры: «{unit_text}»')
        elif biggest > threshold:
            issues.append(f'температура {biggest:g} без единиц (возможно, кельвины): не угадываю, нужна проверка')
        else:
            issues.append('температура без единиц: не угадываю, нужна проверка')
        return rec
    # отрицательные кельвины невозможны: значит, запись обрезана
    for k in ('value', 'min', 'max'):
        if vals[k] is not None:
            rec[k] = _fmt(_to_celsius(vals[k], kind))
    if kind == 'kelvin' and any(v is not None and v < 0 for v in (vals['value'], vals['min'], vals['max'])):
        issues.append('отрицательная температура в кельвинах: запись, вероятно, обрезана')
    for k in ('sd',):
        if vals[k] is not None:
            rec[k] = _fmt(vals[k] * (5 / 9 if kind == 'fahrenheit' else 1))
    rec['converted'] = kind in ('kelvin', 'fahrenheit')
    return _finish(rec, rule, cfg)


def _finish(rec: Dict, rule: Dict, cfg: Dict) -> Dict:
    """Проверка правдоподобия по ориентировочному диапазону (значение не удаляется, только пометка)."""
    lo, hi = rule.get('range', (None, None))
    if lo is None:
        return rec
    for name in ('value', 'min', 'max'):
        v = rec[name]
        if v is None:
            continue
        # для нижней/верхней границы проверяем только соответствующее число
        if v < lo or v > hi:
            rec['issues'].append(f'значение {v:g} {rec["unit"]} вне ориентировочного диапазона {lo:g}–{hi:g} {rec["unit"]}')
            break
    return rec


# ---------------------------------------------------------------------------
# Режим целиком

def normalize_parameters(parameters: Dict) -> Dict:
    """
    Привести словарь параметров режима к основным единицам.

    Возвращает {'params': {основной ключ: запись}, 'issues': [{'key', 'reason'}]}.
    Если два исходных ключа дают один основной, второй получает пометку « (2)».
    """
    params: Dict[str, Dict] = {}
    issues: List[Dict] = []
    for key, raw in (parameters or {}).items():
        rec = normalize_value(key, raw)
        name = rec['key']
        n = 2
        while name in params:
            name = f"{rec['key']} ({n})"
            n += 1
        rec['key'] = name
        for reason in rec['issues']:
            issues.append({'key': rec['orig_key'], 'reason': reason})
        params[name] = rec
    return {'params': params, 'issues': issues}


def issues_text(issues: List[Dict]) -> List[str]:
    return [f"{i['key']}: {i['reason']}" for i in issues]
