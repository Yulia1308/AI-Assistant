# -*- coding: utf-8 -*-
"""
advisor.py

Советник по результату подбора режима (задача 2.4). Числа считает программа по моделям, GigaChat только
объясняет готовые числа. Для вопросов «что будет, если увеличить параметр на 20» новый прогноз считается
здесь по модели и передаётся советнику готовым числом. Числа в ответе советника сверяются с данными расчёта:
чего там нет, помечается как непроверенное.
"""

import json
import re
from typing import Dict, List, Optional

from . import model_builder as MB

UP = ('увелич', 'повыс', 'поднят', 'подним', 'прибав', 'больше на', 'добав')
DOWN = ('уменьш', 'снизи', 'понизи', 'сократ', 'меньше на', 'убав')
CHANGE = UP + DOWN + ('измен',)
_NUM = r'(\d+(?:[.,]\d+)?)'
ALLOWED_SMALL_INT = 10          # номера вариантов и пунктов списков не считаются числами расчёта

INSTRUCTION = (
    'Ты советник по подбору режима газотермического напыления. Отвечай только на основе приведённых '
    'ниже данных расчёта. Если нужного числа в данных нет, так и скажи, ничего не придумывай. Говоря о '
    'прогнозе, указывай R² и ошибку прогноза модели. Не добавляй чисел, которых нет в данных. '
    'Отвечай кратко, на русском.')


def _variant(result: Dict, number: Optional[int]) -> Optional[Dict]:
    variants = result.get('variants') or []
    by = {v['number']: v for v in variants}
    return by.get(number) or next((v for v in variants if v['feasible']), variants[0] if variants else None)


def build_context(result: Dict, final: Dict, variant_number: Optional[int] = None) -> Dict:
    v = _variant(result, variant_number)
    return {
        'метод': result['method'], 'материал': result['material'],
        'требования': [f'{r["name"]} {r["op_text"]} {r["value"]:g} {r["unit"]}' for r in result['requirements']],
        'выбранный_вариант': None if v is None else {
            'номер': v['number'], 'название': v['title'], 'выполнены_требования': v['feasible'],
            'параметры': [f'{p["key"]} = {p["value"]:g} {p["unit"]}' for p in v['params']],
            'прогноз': [f'{c["name"]}: {c["forecast"]:g} {c["unit"]} ({c["op_text"]} {c["limit"]:g}, '
                        f'{"выполнено" if c["ok"] else "не выполнено"})' for c in v['checks']],
            'чувствительность': [f'{s["name"]}: ' + '; '.join(f'{k}: {x:+g} на единицу' for k, x in s['per_param'].items())
                                 for s in v['sensitivity']],
            'ближайший_реальный_режим': v.get('similar_real_regime')},
        'все_варианты': [{'номер': w['number'], 'название': w['title'], 'выполнены': w['feasible'],
                          'параметры': [f'{p["key"]} = {p["value"]:g} {p["unit"]}' for p in w['params']],
                          'прогноз': [f'{c["name"]}: {c["forecast"]:g} {c["unit"]}' for c in w['checks']]}
                         for w in result['variants']],
        'модели': [{'свойство': m['property'], 'уравнение': m['equation'], 'R2': m['r2'],
                    'ошибка_прогноза': f'± {m["loo_rmse"]:g} {m["unit_y"]}', 'точек': m['n_points'],
                    'надёжность': m['reliability']} for m in result['models']],
        'область_данных': {k: f'{r["min"]:g}-{r["max"]:g} {r["unit"]}' for k, r in (result.get('param_ranges') or {}).items()},
        'итоговый_режим': final.get('rows') if final else None,
        'предупреждения': result.get('warnings'),
        'недостижимо': result.get('unreachable_reason'),
    }


def _stem(text: str) -> str:
    return re.sub(r'[^а-яa-z]', '', (text or '').lower().replace('ё', 'е'))[:5]


def whatif(result: Dict, question: str, variant_number: Optional[int] = None) -> Optional[Dict]:
    """Если вопрос вида «что будет, если увеличить дистанцию на 10», посчитать новый прогноз по моделям."""
    q = (question or '').lower().replace('ё', 'е')
    if 'если' not in q and 'что будет' not in q and 'как изменится' not in q:
        return None
    if not any(w in q for w in CHANGE):
        return None
    v = _variant(result, variant_number)
    if v is None:
        return None
    direction = -1 if any(w in q for w in DOWN) else 1
    m = re.search(r'(?:на|до)\s+' + _NUM, q)
    exact = bool(m and re.search(r'до\s+' + _NUM, q))
    if not m:
        return {'ok': False, 'reason': 'не указано, на сколько изменить параметр',
                'params': [p['key'] for p in v['params']]}
    amount = float(m.group(1).replace(',', '.'))
    target = None
    words = set(re.findall(r'[а-яa-z]{3,}', q))
    stems = {w[:5] for w in words}
    for p in v['params']:
        key_words = [w for w in re.findall(r'[а-яёa-z]{3,}', p['key'].lower().replace('ё', 'е'))]
        if any(kw[:5] in stems for kw in key_words if kw not in ('напыления',)):
            target = p
            break
    if target is None:
        return {'ok': False, 'reason': 'этого параметра нет в моделях подбора',
                'params': [p['key'] for p in v['params']]}
    new_value = amount if exact else target['value'] + direction * amount
    rng = (result.get('param_ranges') or {}).get(target['key'])
    point = {p['key']: p['value'] for p in v['params']}
    if rng and not (rng['min'] - 1e-9 <= new_value <= rng['max'] + 1e-9):
        return {'ok': False, 'param': target['key'], 'from': target['value'], 'to': round(new_value, 3),
                'reason': f'значение выходит за область данных из статей ({rng["min"]:g}-{rng["max"]:g} {rng["unit"]}), прогноз не считается'}
    changed = dict(point)
    changed[target['key']] = new_value
    rows = []
    for mdl in result['models']:
        keys = mdl['params']
        before = MB.predict_with(mdl['kind'], mdl['coeffs'], [point[k] for k in keys])
        after = MB.predict_with(mdl['kind'], mdl['coeffs'], [changed[k] for k in keys])
        req = next((r for r in result['requirements'] if r['field'] == mdl['field']), None)
        ok = None
        if req:
            ok = after <= req['value'] if req['op'] == '<=' else after >= req['value']
        rows.append({'name': mdl['property'], 'unit': mdl['unit_y'],
                     'before': round(before, 2), 'after': round(after, 2),
                     'depends_on_param': target['key'] in keys, 'ok': ok,
                     'r2': mdl['r2'], 'error': mdl['loo_rmse'], 'reliability': mdl['reliability']})
    return {'ok': True, 'param': target['key'], 'unit': target['unit'], 'from': target['value'],
            'to': round(new_value, 3), 'forecasts': rows}


def whatif_text(w: Dict) -> str:
    if not w.get('ok'):
        return 'Пересчёт невозможен: ' + w.get('reason', '') + (
            '. Параметры в расчёте: ' + ', '.join(w['params']) if w.get('params') else '')
    lines = [f'Если изменить «{w["param"]}» с {w["from"]:g} до {w["to"]:g} {w["unit"]}:']
    for r in w['forecasts']:
        tail = '' if r['ok'] is None else ('; требование выполняется' if r['ok'] else '; требование не выполняется')
        if r['depends_on_param']:
            lines.append(f'- {r["name"]}: было {r["before"]:g}, станет {r["after"]:g} {r["unit"]} '
                         f'(R² модели {r["r2"]}, ошибка ± {r["error"]:g}){tail}')
        else:
            lines.append(f'- {r["name"]}: не меняется ({r["after"]:g} {r["unit"]}), модель от этого параметра не зависит')
    return '\n'.join(lines)


def _numbers_in(obj) -> set:
    nums = set()
    text = json.dumps(obj, ensure_ascii=False, default=str)
    for t in re.findall(r'-?\d+(?:[.,]\d+)?', text):
        try:
            nums.add(float(t.replace(',', '.')))
        except ValueError:
            pass
    return nums


def unverified_numbers(answer: str, *sources) -> List[str]:
    """Числа в ответе советника, которых нет в данных расчёта (с допуском на округление)."""
    allowed = set()
    for s in sources:
        allowed |= _numbers_in(s)
    bad = []
    for t in re.findall(r'(?<![\w.])-?\d+(?:[.,]\d+)?', answer or ''):
        try:
            x = float(t.replace(',', '.'))
        except ValueError:
            continue
        if abs(x) <= ALLOWED_SMALL_INT and float(x).is_integer():
            continue
        if any(abs(x - a) <= max(0.011, abs(a) * 0.006) or abs(abs(x) - abs(a)) <= max(0.011, abs(a) * 0.006) for a in allowed):
            continue
        bad.append(t)
    return sorted(set(bad))


def ask(llm, result: Dict, final: Dict, question: str, variant_number: Optional[int] = None,
        history: Optional[List[Dict]] = None) -> Dict:
    question = (question or '').strip()
    if not question:
        raise ValueError('Вопрос не может быть пустым')
    ctx = build_context(result, final, variant_number)
    w = whatif(result, question, variant_number)
    parts = [INSTRUCTION, '', 'Данные расчёта (JSON):', json.dumps(ctx, ensure_ascii=False)]
    if w is not None:
        parts += ['', 'Готовый пересчёт по модели для вопроса (используй именно эти числа):', whatif_text(w)]
    if history:
        parts += ['', 'Предыдущие вопросы к советнику: ' + '; '.join(h['q'] for h in history[-3:] if h.get('q'))]
    parts += ['', f'Вопрос: {question}']
    answer = None
    if llm:
        try:
            answer = (llm.ask([{'role': 'user', 'content': '\n'.join(parts)}], max_tokens=700, temperature=0.2) or '').strip()
        except Exception:
            answer = None
    llm_ok = bool(answer)
    if not llm_ok:
        answer = whatif_text(w) if w is not None else 'Советник сейчас недоступен, попробуйте позже.'
    bad = unverified_numbers(answer, ctx, w, question) if llm_ok else []
    if bad:
        answer += ('\n\nВнимание: числа ' + ', '.join(bad) + ' не найдены в данных расчёта, проверьте их вручную.')
    return {'answer': answer, 'whatif': w, 'unverified_numbers': bad, 'from_llm': llm_ok}
