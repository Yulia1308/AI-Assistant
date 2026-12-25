#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_advisor.py

Подбор режима сразу под несколько требований (пористость не более ..., твёрдость не менее ...).
Работает поверх двумерных моделей RegimeRegression («дистанция + температура -> свойство»):
для одной группы «метод | материал» берутся модели всех свойств из требований и ищется
точка (дистанция, температура), где выполняются все требования сразу.

Результат:
  * несколько вариантов режима (до 5); варианты, не выполняющие требований, помечены как
    «нереализуем» с причиной;
  * для каждого варианта: прогноз каждого свойства, чувствительность (на сколько меняется
    прогноз при изменении дистанции на 1 мм и температуры на 1 °C), ближайший реальный режим
    из статьи со ссылкой на документ и страницу;
  * предупреждения о надёжности моделей (мало точек, точная подгонка, низкий R²).

LLM не вызывается: всё считается обычным кодом по данным из базы.
"""

from typing import Dict, List, Tuple

# Поле результата -> подпись (как в RegimeRegression.RESULT_FIELDS)
PROPERTY_LABELS = {
    'porosity_percent': 'пористость (%)',
    'hardness': 'твёрдость',
    'bond_strength': 'прочность сцепления',
}
PROPERTY_SHORT = {
    'porosity_percent': 'Пористость',
    'hardness': 'Твёрдость',
    'bond_strength': 'Прочность сцепления',
}
OPS = ('<=', '>=')
OP_TEXT = {'<=': 'не более', '>=': 'не менее'}

# Порог, ниже которого модель считается слабой (доля объяснённой дисперсии)
WEAK_R2 = 0.5
MIN_POINTS_OK = 5
MAX_VARIANTS = 5
GRID = 41


class AdvisorError(ValueError):
    """Ошибка во входных данных (понятное сообщение для пользователя)."""


def list_groups(regression) -> List[Dict]:
    """Группы «метод | материал» с набором свойств, по которым есть двумерные модели."""
    groups: Dict[str, Dict] = {}
    label_to_field = {v: k for k, v in PROPERTY_LABELS.items()}
    for key, model in regression.multivariate_models.items():
        if ' -> ' not in key:
            continue
        group, label = key.rsplit(' -> ', 1)
        field = label_to_field.get(label)
        if not field:
            continue
        g = groups.setdefault(group, {'group': group, 'properties': []})
        g['properties'].append({
            'field': field,
            'name': PROPERTY_SHORT[field],
            'n_points': model['n_points'],
            'r2': model['r2'],
        })
    return sorted(groups.values(), key=lambda g: g['group'])


def _parse_requirements(requirements: List[Dict]) -> List[Dict]:
    if not requirements:
        raise AdvisorError('Добавьте хотя бы одно требование')
    out, seen = [], set()
    for r in requirements:
        field, op = r.get('field'), r.get('op')
        if field not in PROPERTY_LABELS:
            raise AdvisorError(f'Неизвестное свойство: {field}')
        if op not in OPS:
            raise AdvisorError('Условие должно быть «не более» или «не менее»')
        if field in seen:
            raise AdvisorError(f'Свойство «{PROPERTY_SHORT[field]}» указано дважды')
        try:
            value = float(str(r.get('value')).replace(',', '.'))
        except (TypeError, ValueError):
            raise AdvisorError(f'Значение требования «{PROPERTY_SHORT[field]}» должно быть числом')
        seen.add(field)
        out.append({'field': field, 'op': op, 'value': value})
    return out


def _margin(req: Dict, y: float) -> float:
    """Запас по требованию в долях от его величины: >= 0 - выполнено."""
    scale = abs(req['value']) or 1.0
    if req['op'] == '<=':
        return (req['value'] - y) / scale
    return (y - req['value']) / scale


def _frange(lo: float, hi: float, n: int) -> List[float]:
    if n < 2 or hi - lo < 1e-12:
        return [lo]
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def _model_warnings(model: Dict, name: str) -> List[str]:
    w = []
    if model.get('is_exact_fit'):
        w.append(f'{name}: точная подгонка (3 точки), качество модели проверить нечем')
    elif model['n_points'] < MIN_POINTS_OK:
        w.append(f'{name}: мало точек ({model["n_points"]}), прогноз ориентировочный')
    if model['r2'] < WEAK_R2:
        w.append(f'{name}: слабая зависимость (R² = {model["r2"]}), прогноз показывает только тенденцию')
    return w


def advise(regression, group: str, requirements: List[Dict], optimizer=None,
           db=None, max_variants: int = MAX_VARIANTS) -> Dict:
    """
    Подобрать режим под несколько требований.

    Args:
        regression: RegimeRegression с построенными двумерными моделями
        group: «метод | материал»
        requirements: [{'field': 'porosity_percent', 'op': '<=', 'value': 5}, ...]
        optimizer: RegimeOptimizer (для поиска ближайшего реального режима), необязательно
        db: DatabaseManager (для названия документа в ссылке на источник), необязательно
    """
    reqs = _parse_requirements(requirements)

    models = {}
    for r in reqs:
        key = f"{group} -> {PROPERTY_LABELS[r['field']]}"
        model = regression.multivariate_models.get(key)
        if not model:
            raise AdvisorError(
                f'Для «{group}» нет модели свойства «{PROPERTY_SHORT[r["field"]]}» '
                f'(слишком мало режимов в статьях)')
        models[r['field']] = (key, model)

    # Общая область данных: пересечение диапазонов моделей
    d_lo = max(m['distance_range'][0] for _, m in models.values())
    d_hi = min(m['distance_range'][1] for _, m in models.values())
    t_lo = max(m['temperature_range'][0] for _, m in models.values())
    t_hi = min(m['temperature_range'][1] for _, m in models.values())
    if d_lo > d_hi or t_lo > t_hi:
        raise AdvisorError('Диапазоны данных по выбранным свойствам не пересекаются, '
                           'общий режим подобрать нельзя')

    warnings: List[str] = []
    for r in reqs:
        key, m = models[r['field']]
        warnings += _model_warnings(m, PROPERTY_SHORT[r['field']])

    def forecast(d: float, t: float) -> Dict[str, float]:
        out = {}
        for r in reqs:
            _, m = models[r['field']]
            a, b, c = m['coeffs']
            out[r['field']] = a * d + b * t + c
        return out

    # Сетка по общей области
    points = []
    for d in _frange(d_lo, d_hi, GRID):
        for t in _frange(t_lo, t_hi, GRID):
            ys = forecast(d, t)
            margins = {r['field']: _margin(r, ys[r['field']]) for r in reqs}
            points.append({'d': d, 't': t, 'y': ys, 'margins': margins,
                           'min_margin': min(margins.values())})

    feasible = [p for p in points if p['min_margin'] >= 0]

    candidates: List[Tuple[str, Dict]] = []
    if feasible:
        candidates.append(('Наибольший запас по всем требованиям',
                           max(feasible, key=lambda p: p['min_margin'])))
        for r in reqs:
            best = max(feasible, key=lambda p, f=r['field']: p['margins'][f])
            candidates.append((f'Упор на «{PROPERTY_SHORT[r["field"]]}»', best))
        # Ближе к центру области данных
        d_c, t_c = (d_lo + d_hi) / 2, (t_lo + t_hi) / 2
        span_d, span_t = (d_hi - d_lo) or 1.0, (t_hi - t_lo) or 1.0
        candidates.append(('Ближе к центру данных (надёжнее)', min(
            feasible, key=lambda p: ((p['d'] - d_c) / span_d) ** 2 + ((p['t'] - t_c) / span_t) ** 2)))
    else:
        candidates.append(('Лучший из достижимых', max(points, key=lambda p: p['min_margin'])))

    # Разнообразие: дальше всего от уже выбранных допустимых точек (жадный отбор)
    span_d, span_t = (d_hi - d_lo) or 1.0, (t_hi - t_lo) or 1.0

    def _dist(p, q):
        return ((p['d'] - q['d']) / span_d) ** 2 + ((p['t'] - q['t']) / span_t) ** 2

    if feasible:
        chosen = [p for _, p in candidates]
        for _ in range(MAX_VARIANTS):
            far = max(feasible, key=lambda p: min(_dist(p, q) for q in chosen))
            if min(_dist(far, q) for q in chosen) < 0.02:
                break
            chosen.append(far)
            candidates.append(('Другое сочетание параметров', far))

    # Нереализуемый пример: угол области данных, где требования не выполняются
    corners = [{'d': d, 't': t} for d in (d_lo, d_hi) for t in (t_lo, t_hi)]
    bad = []
    for c in corners:
        ys = forecast(c['d'], c['t'])
        margins = {r['field']: _margin(r, ys[r['field']]) for r in reqs}
        if min(margins.values()) < 0:
            bad.append({**c, 'y': ys, 'margins': margins, 'min_margin': min(margins.values())})
    if bad and feasible:
        candidates.append(('Крайнее сочетание параметров', max(bad, key=lambda p: p['min_margin'])))

    variants, seen = [], set()
    ok_cands = [c for c in candidates if c[1]['min_margin'] >= 0]
    bad_cands = [c for c in candidates if c[1]['min_margin'] < 0]
    limit_ok = max_variants - (1 if (bad_cands and feasible) else 0)
    for title, p in ok_cands[:limit_ok] + bad_cands[:max(1, max_variants - limit_ok)]:
        sig = (round(p['d'], 1), round(p['t'], 1))
        if sig in seen:
            continue
        seen.add(sig)
        variants.append(_build_variant(title, p, reqs, models, optimizer, db, group))
        if len(variants) >= max_variants:
            break

    # Допустимые (выполняющие) варианты идут первыми
    variants.sort(key=lambda v: (not v['feasible']))
    for i, v in enumerate(variants, 1):
        v['number'] = i

    result = {
        'group': group,
        'requirements': [
            {**r, 'name': PROPERTY_SHORT[r['field']], 'op_text': OP_TEXT[r['op']]} for r in reqs],
        'feasible': bool(feasible),
        'data_range': {'distance': (d_lo, d_hi), 'temperature': (t_lo, t_hi)},
        'variants': variants,
        'models': [{
            'property': PROPERTY_SHORT[r['field']],
            'key': models[r['field']][0],
            'r2': models[r['field']][1]['r2'],
            'n_points': models[r['field']][1]['n_points'],
            'is_exact_fit': models[r['field']][1].get('is_exact_fit', False),
        } for r in reqs],
        'warnings': warnings,
        'note': ('Модели проверены на тех же данных, по которым построены, поэтому R² показывает, '
                 'насколько линия легла на точки, а не насколько точно она предсказывает новые режимы.'),
    }
    if not feasible:
        best = variants[0]
        failed = [c['name'] for c in best['checks'] if not c['ok']]
        result['unreachable_reason'] = (
            'Недостижимо: при всех сочетаниях дистанции и температуры в пределах данных из статей '
            'требования выполняются не все одновременно. Не выполняется: ' + ', '.join(failed) + '.')
    return result


def _build_variant(title: str, p: Dict, reqs: List[Dict], models: Dict,
                   optimizer, db, group: str) -> Dict:
    checks = []
    for r in reqs:
        y = p['y'][r['field']]
        checks.append({
            'field': r['field'],
            'name': PROPERTY_SHORT[r['field']],
            'forecast': round(y, 3),
            'op_text': OP_TEXT[r['op']],
            'limit': r['value'],
            'ok': _margin(r, y) >= 0,
        })
    feasible = all(c['ok'] for c in checks)

    # Чувствительность: изменение прогноза при +1 мм и +1 °C (модель линейная, поэтому постоянна)
    sensitivity = []
    for r in reqs:
        a, b, _ = models[r['field']][1]['coeffs']
        sensitivity.append({'name': PROPERTY_SHORT[r['field']],
                            'per_mm': round(a, 4), 'per_degC': round(b, 5)})

    variant = {
        'title': title,
        'feasible': feasible,
        'distance': round(p['d'], 2),
        'temperature': round(p['t'], 2),
        'checks': checks,
        'sensitivity': sensitivity,
        'infeasible_reason': None if feasible else (
            'Нереализуем: не выполняется ' + ', '.join(
                f'{c["name"]} ({c["forecast"]}, нужно {c["op_text"]} {c["limit"]})'
                for c in checks if not c['ok'])),
        'similar_real_regime': None,
    }

    if optimizer is not None:
        method, material = (group.split(' | ', 1) + [''])[:2]
        real = optimizer.find_similar_real_regime(method, material, p['d'], p['t'])
        if real:
            doc_title = None
            if db is not None and real.get('doc_id'):
                try:
                    doc = db.get_document(real['doc_id'])
                    doc_title = (doc or {}).get('title')
                except Exception:
                    doc_title = None
            variant['similar_real_regime'] = {
                'distance_mm': real.get('distance_mm'),
                'temperature_c': real.get('temperature_c'),
                'porosity_percent': real.get('porosity_percent'),
                'hardness': real.get('hardness'),
                'doc_id': real.get('doc_id'),
                'doc_title': doc_title,
                'source_page': real.get('source_page'),
            }
    return variant
