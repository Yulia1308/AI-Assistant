# -*- coding: utf-8 -*-
"""
model_sync.py

Пересчёт моделей после изменения режимов (этап 3.4 плана): исправление, удаление, «проверено»,
отклонение, добавление собственных экспериментов, удаление документа.

Модели строятся заново для трёх срезов данных (все режимы / только проверенные / только собственные
эксперименты) и записываются в таблицу regression_models. Функция возвращает, что изменилось:
какие модели появились, исчезли (данных стало меньше минимума - «недостаточно данных») и у каких
изменились R², ошибка прогноза или число точек. Модели сохранённых подборов сравниваются
по подписи данных (selection_store), поэтому старые подборы получают предупреждение сами.
"""

import json
from typing import Dict, List

from . import model_builder
from . import regime_store

EPS = 1e-9


def _snapshot(con, mode: str) -> Dict:
    model_builder.ensure_model_table(con)
    out = {}
    for method, material, prop, params_json, r2, rmse, n, rel in con.execute(
            "SELECT method, material, property, params_json, r2, loo_rmse, n_points, reliability "
            "FROM regression_models WHERE data_mode = ?", (mode,)):
        try:
            params = tuple(p['key'] if isinstance(p, dict) else p[0] for p in json.loads(params_json or '[]'))
        except (ValueError, TypeError, KeyError, IndexError):
            params = ()
        out[(method, material, prop, params)] = {'r2': r2, 'rmse': rmse, 'n_points': n, 'reliability': rel}
    return out


def _diff(old: Dict, new: Dict, mode: str) -> List[Dict]:
    changes = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a is None:
            kind = 'new'
        elif b is None:
            kind = 'removed'
        else:
            same = (abs((a['r2'] or 0) - (b['r2'] or 0)) < EPS and
                    abs((a['rmse'] or 0) - (b['rmse'] or 0)) < EPS and a['n_points'] == b['n_points'])
            if same:
                continue
            kind = 'changed'
        method, material, prop, params = key
        changes.append({'mode': mode, 'method': method, 'material': material, 'property': prop,
                        'params': list(params), 'kind': kind, 'before': a, 'after': b})
    return changes


def recompute(db) -> Dict:
    """Пересчитать и сохранить модели для всех срезов данных. Возвращает описание изменений."""
    con = db.connection
    model_builder.ensure_model_table(con)
    regimes = db.get_all_regimes()
    changes: List[Dict] = []
    counts: Dict[str, Dict] = {}
    skipped_all: List[Dict] = []
    for mode in regime_store.MODES:
        old = _snapshot(con, mode)
        result = model_builder.build_models(regime_store.filter_regimes(regimes, mode))
        model_builder.save_models(con, result, mode)
        changes += _diff(old, _snapshot(con, mode), mode)
        counts[mode] = {'models': len(result['models']), 'skipped': len(result['skipped']),
                        'points': len(regime_store.filter_regimes(regimes, mode))}
        if mode == 'all':
            skipped_all = result['skipped']
    groups = sorted({(c['method'], c['material']) for c in changes})
    return {'changes': changes, 'counts': counts, 'affected_groups': [list(g) for g in groups],
            'insufficient': [s for s in skipped_all if 'недостаточно' in (s.get('reason') or '')]}


def _label(prop: str) -> str:
    try:
        return model_builder.PROPERTIES[prop][0].lower()
    except (KeyError, IndexError, TypeError):
        return prop


def summarize(sync: Dict, limit: int = 4) -> str:
    """Короткий текст о пересчёте: по каждой связке «метод | материал» и свойству - сколько моделей
    изменилось и как поменялась лучшая (с наибольшим R² после пересчёта)."""
    ch = [c for c in sync.get('changes', []) if c['mode'] == 'all']
    if not ch:
        return 'Модели пересчитаны: результаты не изменились.'
    groups: Dict = {}
    for c in ch:
        groups.setdefault((c['method'], c['material'], c['property']), []).append(c)
    parts = []
    for (method, material, prop), items in list(groups.items())[:limit]:
        name = f"{method} | {material}, {_label(prop)}"
        removed = [c for c in items if c['kind'] == 'removed']
        new = [c for c in items if c['kind'] == 'new']
        alive = [c for c in items if c['after']]
        best = max(alive, key=lambda c: c['after']['r2'] or 0) if alive else None
        bits = []
        if best and best['kind'] == 'changed':
            b, a = best['before'], best['after']
            bits.append(f"лучшая модель ({', '.join(best['params'])}): R² {b['r2']:.2f} → {a['r2']:.2f}, "
                        f"точек {b['n_points']} → {a['n_points']}")
        elif best and best['kind'] == 'new':
            bits.append(f"построена модель ({', '.join(best['params'])}), R² = {best['after']['r2']:.2f}")
        if removed:
            bits.append(f"моделей больше нет (данных недостаточно): {len(removed)}")
        parts.append(f"{name}: изменилось моделей {len(items)}" + (f"; {'; '.join(bits)}" if bits else ''))
    more = f' Ещё связок с изменениями: {len(groups) - limit}.' if len(groups) > limit else ''
    return 'Модели пересчитаны. ' + '. '.join(parts) + '.' + more
