#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_selector.py

Подбор режима под несколько требований по моделям model_builder (этапы 1.2-1.4 плана).

Как работает:
  1. Для каждого требования («пористость не более 5 %», «твёрдость не менее 600 HV») выбирается лучшая
     модель этого свойства по ошибке прогноза. Модели с пометкой «высокий риск» не используются, пока
     пользователь явно не разрешит это (allow_risky).
  2. Берутся все параметры, входящие в выбранные модели, и строится сетка значений только внутри
     диапазона данных (пересечение диапазонов моделей по каждому параметру).
  3. В каждой точке сетки считается прогноз каждого свойства; остаются точки, где выполнены все требования.
  4. Лучшая точка - с наибольшим запасом по самому «тесному» требованию (запас = доля от величины
     требования). Правило одно для всех моделей. Остальные варианты - заметно отличающиеся точки.
  5. Если подходящих точек нет, выводится «недостижимо»: какое требование не выполняется, каков лучший
     достижимый прогноз по нему и при каком режиме.
  6. Для каждого варианта ищется ближайший реальный режим из статей (тот же метод и материал, расстояние
     по всем параметрам варианта, каждый приведён к диапазону 0-1).

Числа считает программа по моделям; языковая модель здесь не участвует.
"""

import math
import itertools
import json
from typing import Dict, List, Optional, Tuple

from . import model_builder as MB
from .regime_advisor import AdvisorError, OP_TEXT, OPS

MAX_VARIANTS = 5
MIN_VARIANT_DISTANCE = 0.15       # варианты ближе этого (в долях диапазона) считаются дублями
GRID_BY_DIMENSION = {1: 101, 2: 41, 3: 17, 4: 9, 5: 6}
DEFAULT_GRID_STEP = None          # None = автоматически по числу параметров

PROPERTY_ORDER = ['porosity_percent', 'hardness', 'bond_strength']


def _nice(x):
    """Округление для показа: 693.333 -> 693.3, 4.067 -> 4.07, 2136.85 -> 2136.9."""
    if not isinstance(x, (int, float)):
        return x
    return round(x, 1 if abs(x) >= 100 else 2)


def _margin(req: Dict, y: float) -> float:
    scale = abs(req['value']) or 1.0
    return (req['value'] - y) / scale if req['op'] == '<=' else (y - req['value']) / scale


def parse_requirements(requirements: List[Dict]) -> List[Dict]:
    if not isinstance(requirements, list) or not requirements:
        raise AdvisorError('Добавьте хотя бы одно требование')
    out, seen = [], set()
    for r in requirements:
        if not isinstance(r, dict):
            raise AdvisorError('Каждое требование должно содержать свойство, условие и число')
        field, op = r.get('field'), r.get('op')
        if not isinstance(field, str) or field not in MB.PROPERTIES:
            raise AdvisorError(f'Неизвестное свойство: {field}')
        if not isinstance(op, str) or op not in OPS:
            raise AdvisorError('Условие должно быть «не более» или «не менее»')
        if field in seen:
            raise AdvisorError(f'Свойство «{MB.PROPERTIES[field][0]}» указано дважды')
        try:
            value = float(str(r.get('value')).replace(',', '.'))
        except (TypeError, ValueError):
            raise AdvisorError(f'Значение требования «{MB.PROPERTIES[field][0]}» должно быть числом')
        if not math.isfinite(value):
            raise AdvisorError(f'Значение требования «{MB.PROPERTIES[field][0]}» должно быть конечным числом')
        seen.add(field)
        out.append({'field': field, 'op': op, 'value': value, 'name': MB.PROPERTIES[field][0],
                    'unit': MB.PROPERTIES[field][1], 'op_text': OP_TEXT[op]})
    return out


def list_groups(models: List[Dict]) -> List[Dict]:
    """Группы «метод | материал» и свойства, по которым есть модели (с лучшей надёжностью)."""
    order = {MB.RELIABLE: 0, MB.WEAK: 1, MB.RISKY: 2}
    groups: Dict[Tuple[str, str], Dict] = {}
    for m in models:
        g = groups.setdefault((m['method'], m['material']),
                              {'group': f"{m['method']} | {m['material']}", 'method': m['method'],
                               'material': m['material'], 'properties': {}})
        cur = g['properties'].get(m['property'])
        if cur is None or (order[m['reliability']], m['loo_rmse'] / (m['sd_y'] or 1)) < (order[cur['reliability']], cur['ratio']):
            g['properties'][m['property']] = {
                'field': m['property'], 'name': m['property_label'], 'unit': m['unit_y'],
                'reliability': m['reliability'], 'n_points': m['n_points'], 'n_articles': m.get('n_articles'), 'r2': m['r2'],
                'loo_rmse': m['loo_rmse'], 'ratio': m['loo_rmse'] / (m['sd_y'] or 1)}
        g['properties'][m['property']]['models'] = g['properties'][m['property']].get('models', 0) + 1
    out = []
    for g in groups.values():
        props = sorted(g['properties'].values(), key=lambda p: PROPERTY_ORDER.index(p['field']))
        out.append({**{k: g[k] for k in ('group', 'method', 'material')}, 'properties': props})
    return sorted(out, key=lambda g: g['group'])


def _pick_model(models: List[Dict], prop: str, allow_risky: bool) -> Dict:
    cands = [m for m in models if m['property'] == prop]
    if not cands:
        raise AdvisorError(f'Для свойства «{MB.PROPERTIES[prop][0]}» нет моделей: слишком мало режимов в статьях')
    ok = [m for m in cands if allow_risky or m['reliability'] != MB.RISKY]
    if not ok:
        best = min(cands, key=lambda m: m['loo_rmse'] / (m['sd_y'] or 1))
        raise AdvisorError(
            f'Для свойства «{MB.PROPERTIES[prop][0]}» есть только модели с высоким риском '
            f'(лучшая: {best["reliability_note"]}). Включите «использовать и ненадёжные модели», '
            f'если нужен ориентировочный результат.')
    return min(ok, key=lambda m: (m['loo_rmse'] / (m['sd_y'] or 1), -m['r2']))


def _frange(lo: float, hi: float, n: int) -> List[float]:
    if n < 2 or hi - lo < 1e-12:
        return [lo]
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def _joint_domains(models, regimes):
    """For two-parameter models, retain the convex hull of their training points."""
    import numpy as np
    from scipy.spatial import ConvexHull, QhullError

    records = {row['regime_id']: MB.regime_params(row) for row in regimes}
    domains = []
    for model in models:
        keys = [param['key'] for param in model['params']]
        if len(keys) != 2:
            continue
        training = [records.get(rid, {}) for rid in model['regime_ids']]
        samples = [[row[key][0] for key in keys] for row in training if all(key in row for key in keys)]
        if len(samples) < 3:
            continue
        lo = np.array([model['ranges'][key][0] for key in keys])
        span = np.array([model['ranges'][key][1] for key in keys]) - lo
        if not span.all():
            continue
        try:
            hull = ConvexHull((np.array(samples) - lo) / span)
        except QhullError:
            continue
        domains.append((keys, lo, span, hull.equations))
    return domains


def advise(regimes: List[Dict], method: str, material: str, requirements: List[Dict],
           allow_risky: bool = False, grid_step: Optional[int] = None, db=None,
           models_result: Optional[Dict] = None, substrate: Optional[str] = None) -> Dict:
    reqs = parse_requirements(requirements)
    result_models = models_result or MB.build_models(regimes)
    group_models = [m for m in result_models['models'] if m['method'] == method and m['material'] == material]
    if not group_models:
        raise AdvisorError(f'Для «{method} | {material}» не построено ни одной модели (мало режимов в статьях)')

    chosen = {r['field']: _pick_model(group_models, r['field'], allow_risky) for r in reqs}

    # параметры и общая область данных
    param_info: Dict[str, Dict] = {}
    for m in chosen.values():
        for p in m['params']:
            lo, hi = m['ranges'][p['key']]
            cur = param_info.setdefault(p['key'], {'unit': p['unit'], 'lo': lo, 'hi': hi})
            cur['lo'], cur['hi'] = max(cur['lo'], lo), min(cur['hi'], hi)
    keys = sorted(param_info)
    for k in keys:
        if param_info[k]['lo'] > param_info[k]['hi']:
            raise AdvisorError(f'Диапазоны данных по параметру «{k}» в выбранных моделях не пересекаются, '
                               'общий режим подобрать нельзя')

    n_steps = grid_step or GRID_BY_DIMENSION.get(len(keys), 5)
    axes = [_frange(param_info[k]['lo'], param_info[k]['hi'], n_steps) for k in keys]

    warnings: List[str] = []
    risky_used = [m for m in chosen.values() if m['reliability'] == MB.RISKY]
    if risky_used:
        warnings.append('Использованы модели с высоким риском: прогноз ориентировочный, ошибка сопоставима с разбросом данных.')
    for m in chosen.values():
        article_note = (' Качество прогноза на другой статье не проверено.' if m.get('n_articles') == 1 else '')
        warnings.append(f'{m["property_label"]}: модель «{m["reliability"]}», {m["reliability_note"]}, '
                        f'точек {m["n_points"]}.{article_note}')
    id_sets = [set(m['regime_ids']) for m in chosen.values()]
    if len(id_sets) > 1:
        inter, union = set.intersection(*id_sets), set.union(*id_sets)
        if len(inter) / max(len(union), 1) < 0.5:
            warnings.append('Требования проверены по разным наборам режимов: свойства измерены в разных статьях или на разных режимах.')

    def forecast(point: Dict[str, float]) -> Dict[str, float]:
        return {f: MB.predict(m, point) for f, m in chosen.items()}

    domains = _joint_domains(chosen.values(), regimes)
    if domains:
        warnings.append('Для двухпараметрических моделей подбор ограничен областью совместных измерений.')
    observed = (MB.regime_params(row) for row in regimes
                if row.get('method') == method and row.get('coating_material') == material)
    sample_combos = (tuple(row[k][0] for k in keys) for row in observed
                     if all(k in row and param_info[k]['lo'] <= row[k][0] <= param_info[k]['hi'] for k in keys))
    points = []
    for combo in itertools.chain(itertools.product(*axes), sample_combos):
        pt = dict(zip(keys, combo))
        if any(((equations[:, :2] @ (([pt[k] for k in domain_keys] - lo) / span))
                + equations[:, 2] > 1e-8).any() for domain_keys, lo, span, equations in domains):
            continue
        ys = forecast(pt)
        if any(not math.isfinite(y) or y < 0 or (f == 'porosity_percent' and y > 100)
               for f, y in ys.items()):
            continue
        margins = {r['field']: _margin(r, ys[r['field']]) for r in reqs}
        points.append({'p': pt, 'y': ys, 'margins': margins, 'min_margin': min(margins.values())})
    if not points:
        raise AdvisorError('В проверенной области не найдено физически допустимых прогнозов')
    feasible = [q for q in points if q['min_margin'] >= 0]

    def spans(q):
        return [(q['p'][k] - param_info[k]['lo']) / ((param_info[k]['hi'] - param_info[k]['lo']) or 1.0) for k in keys]

    def dist(a, b):
        return max(abs(x - y) for x, y in zip(spans(a), spans(b)))

    candidates: List[Tuple[str, Dict]] = []
    if feasible:
        best = max(feasible, key=lambda q: q['min_margin'])
        candidates.append(('Наибольший запас по самому тесному требованию', best))
        for k in keys:
            candidates.append((f'Наименьшее значение: {k}', min(feasible, key=lambda q, k=k: (q['p'][k], -q['min_margin']))))
            candidates.append((f'Наибольшее значение: {k}', max(feasible, key=lambda q, k=k: (q['p'][k], q['min_margin']))))
        for r in reqs:
            candidates.append((f'Упор на «{r["name"]}»', max(feasible, key=lambda q, f=r['field']: q['margins'][f])))
    else:
        candidates.append(('Лучший из достижимых', max(points, key=lambda q: q['min_margin'])))

    chosen_pts: List[Tuple[str, Dict]] = []
    for title, q in candidates:
        if all(dist(q, o) >= MIN_VARIANT_DISTANCE for _, o in chosen_pts):
            chosen_pts.append((title, q))
        if len(chosen_pts) >= MAX_VARIANTS - 1 and feasible:
            break
    # 1-2 близких варианта, не выполняющих требования (с причиной)
    if feasible:
        infeasible = sorted((q for q in points if q['min_margin'] < 0), key=lambda q: -q['min_margin'])
        added = 0
        for q in infeasible:
            if all(dist(q, o) >= MIN_VARIANT_DISTANCE for _, o in chosen_pts):
                chosen_pts.append(('Близкий вариант, требования не выполнены', q))
                added += 1
            if added >= 1 or len(chosen_pts) >= MAX_VARIANTS:
                break

    variants = []
    for title, q in chosen_pts:
        variants.append(_build_variant(title, q, reqs, chosen, keys, param_info, regimes, method, material,
                                       substrate, db))
    variants.sort(key=lambda v: (not v['feasible'], v['number'] if 'number' in v else 0))
    for i, v in enumerate(variants, 1):
        v['number'] = i

    result = {
        'group': f'{method} | {material}', 'method': method, 'material': material,
        'requirements': reqs, 'feasible': bool(feasible), 'allow_risky': allow_risky,
        'param_ranges': {k: {'unit': param_info[k]['unit'], 'min': param_info[k]['lo'], 'max': param_info[k]['hi']}
                         for k in keys},
        'variants': variants,
        'models': [{'property': m['property_label'], 'field': f, 'equation': m['equation'].replace('+ -', '- '), 'r2': m['r2'],
                    'loo_rmse': m['loo_rmse'], 'unit_y': m['unit_y'], 'n_points': m['n_points'], 'n_articles': m.get('n_articles'),
                    'reliability': m['reliability'], 'params': [p['key'] for p in m['params']],
                    'kind': m['kind'], 'coeffs': m['coeffs'], 'ranges': m['ranges'], 'regime_ids': m['regime_ids'],
                    'note': m['reliability_note']} for f, m in chosen.items()],
        'warnings': warnings,
        'rule': 'Лучший вариант - с наибольшим запасом по самому тесному требованию; запас считается в долях величины требования.',
        'note': ('Прогноз требует экспериментальной проверки. '
                 'Ошибка прогноза оценена исключением каждого режима по очереди.'),
    }
    if not feasible:
        best = variants[0]
        failed = [c for c in best['checks'] if not c['ok']]
        result['unreachable_reason'] = (
            'Недостижимо на проверенной сетке: требования выполняются не все '
            'одновременно. Не выполняется: ' + '; '.join(
                f'{c["name"]} (лучший достижимый прогноз {comparison_text(c)[0]} {c["unit"]}, '
                f'нужно {c["op_text"]} {comparison_text(c)[1]}) '
                f'при режиме: ' + ', '.join(f'{p["key"]} = {p["value"]} {p["unit"]}' for p in best['params'])
                for c in failed) + '.')
    return result


def _build_variant(title, q, reqs, chosen, keys, param_info, regimes, method, material, substrate, db) -> Dict:
    checks = []
    for r in reqs:
        y = q['y'][r['field']]
        checks.append({'field': r['field'], 'name': r['name'], 'unit': r['unit'], 'forecast': _nice(y), 'forecast_raw': y,
                       'op_text': r['op_text'], 'limit': r['value'], 'ok': _margin(r, y) >= 0})
    feasible = all(c['ok'] for c in checks)

    sens = []
    for r in reqs:
        m = chosen[r['field']]
        row = {'name': r['name'], 'unit': r['unit'], 'per_param': {}}
        for p in m['params']:
            k = p['key']
            span = (param_info[k]['hi'] - param_info[k]['lo']) or 1.0
            h = span * 0.01
            hi_pt = dict(q['p']); hi_pt[k] = q['p'][k] + h
            lo_pt = dict(q['p']); lo_pt[k] = q['p'][k] - h
            row['per_param'][k] = round((MB.predict(m, hi_pt) - MB.predict(m, lo_pt)) / (2 * h), 6)
        sens.append(row)

    variant = {
        'title': title, 'feasible': feasible,
        'params': [{'key': k, 'unit': param_info[k]['unit'], 'value': round(q['p'][k], 3)} for k in keys],
        'checks': checks, 'sensitivity': sens,
        'infeasible_reason': None if feasible else 'Нереализуем: не выполняется ' + ', '.join(
            f'{c["name"]} ({comparison_text(c)[0]} {c["unit"]}, нужно {c["op_text"]} {comparison_text(c)[1]})' for c in checks if not c['ok']),
        'similar_real_regime': find_similar_regime(regimes, method, material, q['p'], param_info, substrate, db),
    }
    return variant


def find_similar_regime(regimes: List[Dict], method: str, material: str, point: Dict[str, float],
                        param_info: Dict[str, Dict], substrate: Optional[str] = None, db=None) -> Optional[Dict]:
    """
    Ближайший реальный режим из статей: тот же метод и материал (и та же основа, если она задана).
    Расстояние - по всем параметрам варианта, каждый приведён к диапазону 0-1; режим, у которого
    известны не все параметры, штрафуется за каждый недостающий.
    """
    best, best_d = None, None
    for r in regimes:
        if (r.get('method') or '').strip() != method or (r.get('coating_material') or '').strip() != material:
            continue
        if substrate and (r.get('substrate_material') or '').strip() != substrate:
            continue
        have = MB.regime_params(r)
        total, used = 0.0, 0
        for k, info in param_info.items():
            span = (info['hi'] - info['lo']) or 1.0
            if k in have and have[k][1] == info['unit']:
                total += ((have[k][0] - point[k]) / span) ** 2
                used += 1
            else:
                total += 1.0                                   # штраф за отсутствующий параметр
        if used == 0:
            continue
        d = total ** 0.5
        if best_d is None or d < best_d:
            best, best_d = r, d
    if best is None:
        return None
    doc_title = None
    if db is not None and best.get('doc_id'):
        try:
            doc_title = (db.get_document(best['doc_id']) or {}).get('title')
        except Exception:
            doc_title = None
    if best.get('source_kind') == 'own' and doc_title in (None, '', 'own_experiments'):
        doc_title = 'Собственный эксперимент'
    return {
        'regime_id': best.get('regime_id'), 'doc_id': best.get('doc_id'), 'doc_title': doc_title,
        'source_page': best.get('source_page'), 'source_kind': best.get('source_kind'), 'substrate': best.get('substrate_material') or None,
        'params': [{'key': k, 'value': v, 'unit': u} for k, (v, u) in sorted(MB.regime_params(best).items())],
        'porosity_percent': best.get('porosity_percent'), 'hardness': best.get('hardness') or None,
        'bond_strength': best.get('bond_strength') or None, 'distance': round(best_d, 3),
    }


def final_table(result: Dict, variant_number: Optional[int] = None) -> Dict:
    """Итоговая таблица выбранного варианта: у каждого значения указан источник (задание / модель / реальный режим)."""
    variants = result.get('variants') or []
    by_num = {v['number']: v for v in variants}
    feasible = [v for v in variants if v['feasible']]
    v = by_num.get(variant_number) or (feasible[0] if feasible else (variants[0] if variants else None))
    if v is None:
        return {'variant': None, 'rows': []}
    models = {m['field']: m for m in result['models']}
    rows = [['Метод напыления', result['method'], 'Задание технолога'],
            ['Материал покрытия', result['material'], 'Задание технолога']]
    model_text = {}
    for m in result['models']:
        for p in m['params']:
            model_text.setdefault(p, []).append(f'{m["property"]}: R² = {MB.fnum(m["r2"], 2)}, RMSE {MB.fnum(m["loo_rmse"])} {m["unit_y"]}')
    for p in v['params']:
        rows.append([p['key'], f'{MB.fnum(p["value"])} {p["unit"]}', 'Подбор по модели (' + '; '.join(model_text.get(p['key'], [])) + ')'])
    real = v.get('similar_real_regime')
    where = ''
    if real:
        title = f'«{real["doc_title"]}»' if real.get('doc_title') else ('Собственный эксперимент' if real.get('source_kind') == 'own' else 'Статья без названия')
        where = ('Собственный эксперимент' if real.get('source_kind') == 'own' else
                 f'Ближайший реальный режим, {title}' + (f', стр. {real["source_page"]}' if real.get('source_page') else ''))
        modeled = {p['key'] for p in v['params']}
        for p in real['params']:
            if p['key'] not in modeled:
                rows.append([p['key'], f'≈ {MB.fnum(p["value"])} {p["unit"]}', where])
        if real.get('substrate'):
            rows.append(['Материал основы', real['substrate'], where])
    for c in v['checks']:
        forecast_text, limit_text = comparison_text(c)
        rows.append([f'Ожидаемая {c["name"].lower()}', f'{forecast_text} {c["unit"]} ({c["op_text"]} {limit_text}; '
                     f'{"выполнено" if c["ok"] else "НЕ выполнено"})',
                     'Прогноз модели (' + (model_text_for(models.get(c['field'])) or '') + ')'])
    if real:
        for label, field, unit in (('пористость', 'porosity_percent', '%'), ('твёрдость', 'hardness', ''),
                                   ('прочность сцепления', 'bond_strength', '')):
            val = real.get(field)
            if val not in (None, ''):
                rows.append([f'{label.capitalize()} ближайшего реального режима', f'{MB.fnum(val) if isinstance(val, (int, float)) else val} {unit}'.strip(), where])
    return {'variant': v['number'], 'rows': rows}


def comparison_text(check):
    forecast = check.get('forecast_raw', check['forecast'])
    limit = check['limit']
    texts = MB.fnum(forecast), MB.fnum(limit)
    if forecast != limit and texts[0] == texts[1]:
        return tuple(str(value).replace('.', ',') for value in (forecast, limit))
    return texts[0], exact_limit_text(limit)


def exact_limit_text(value):
    return str(value).removesuffix(".0").replace(".", ",")


def model_text_for(m: Optional[Dict]) -> str:
    if not m:
        return ''
    return f'{m["note"]}, {m["reliability"]}'
