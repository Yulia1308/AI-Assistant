# -*- coding: utf-8 -*-
"""
regime_plot_selection.py

График результата подбора (этап 1.4 плана): режимы из статей на плоскости двух параметров модели,
цвет точки - значение свойства, отмечены варианты подбора (рекомендованный - звездой). Для модели
с одним параметром - привычный график «параметр - свойство» с кривой модели. Под графиком отдельным
списком выдаются статьи со страницами.
"""

import io
import json
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from . import model_builder as MB


def _source(r: Dict, doc_titles: Dict[str, str]) -> Dict:
    title = doc_titles.get(r.get('doc_id')) or str(r.get('doc_id') or '?')
    if r.get('source_kind') == 'own' and title in ('?', 'own_experiments'):
        title = 'Собственный эксперимент'
    return {'doc_id': r.get('doc_id'), 'title': title, 'page': r.get('source_page'),
            'regime_id': r.get('regime_id'), 'own': r.get('source_kind') == 'own'}


def render(result: Dict, regimes: List[Dict], field: str, variant_number: Optional[int] = None,
           doc_titles: Optional[Dict[str, str]] = None) -> Tuple[Optional[bytes], List[Dict]]:
    """Вернуть (png, список статей) для модели свойства field из результата подбора."""
    model = next((m for m in result['models'] if m['field'] == field), None)
    if model is None:
        return None, []
    doc_titles = doc_titles or {}
    by_id = {r.get('regime_id'): r for r in regimes}
    pts = []
    for rid in model['regime_ids']:
        r = by_id.get(rid)
        if not r:
            continue
        params = MB.regime_params(r)
        y = MB.property_value(r, field)
        if y is None or any(k not in params for k in model['params']):
            continue
        pts.append((r, [params[k][0] for k in model['params']], y))
    if not pts:
        return None, []

    variants = result.get('variants') or []
    chosen = next((v for v in variants if v['number'] == variant_number), None) or \
        next((v for v in variants if v['feasible']), None) or (variants[0] if variants else None)

    fig, ax = plt.subplots(figsize=(7, 4.6), dpi=110)
    unit_y = model['unit_y']
    title = f"{result['method']} | {result['material']}: {model['property']}"
    if len(model['params']) >= 2:
        k1, k2 = model['params'][:2]
        xs = np.array([p[1][0] for p in pts]); ys = np.array([p[1][1] for p in pts]); cs = np.array([p[2] for p in pts])
        own = np.array([bool(p[0].get('source_kind') == 'own') for p in pts])
        sc = ax.scatter(xs[~own], ys[~own], c=cs[~own], cmap='viridis', s=55, zorder=3, edgecolor='#333', linewidth=0.5,
                        vmin=cs.min(), vmax=cs.max())
        if own.any():
            ax.scatter(xs[own], ys[own], c=cs[own], cmap='viridis', s=70, marker='s', zorder=3, edgecolor='#c0392b',
                       linewidth=1.5, vmin=cs.min(), vmax=cs.max(), label='собственный эксперимент')
        cb = fig.colorbar(sc, ax=ax)
        cb.set_label(f"{model['property']}, {unit_y}")
        for v in variants:
            vals = {p['key']: p['value'] for p in v['params']}
            if k1 not in vals or k2 not in vals:
                continue
            is_chosen = chosen is not None and v['number'] == chosen['number']
            ax.scatter([vals[k1]], [vals[k2]], marker='*' if is_chosen else 'D', s=260 if is_chosen else 70,
                       color='#c0392b' if v['feasible'] else '#999999', zorder=5, edgecolor='white', linewidth=0.8)
            ax.annotate(str(v['number']), (vals[k1], vals[k2]), textcoords='offset points', xytext=(6, 6), fontsize=8)
        ax.set_xlabel(f"{k1}, {_unit(model, k1, result)}"); ax.set_ylabel(f"{k2}, {_unit(model, k2, result)}")
    else:
        k = model['params'][0]
        xs = np.array([p[1][0] for p in pts]); ys = np.array([p[2] for p in pts])
        ax.scatter(xs, ys, color='#1f5fa8', zorder=3, label='данные из статей')
        lo, hi = model['ranges'][k]
        grid = np.linspace(lo, hi, 100)
        ax.plot(grid, [MB.predict_with(model['kind'], model['coeffs'], [g]) for g in grid], color='#c0392b', label='модель')
        for v in variants:
            vals = {p['key']: p['value'] for p in v['params']}
            if k in vals:
                is_chosen = chosen is not None and v['number'] == chosen['number']
                ax.scatter([vals[k]], [MB.predict_with(model['kind'], model['coeffs'], [vals[k]])],
                           marker='*' if is_chosen else 'D', s=220 if is_chosen else 60,
                           color='#c0392b' if v['feasible'] else '#999999', zorder=5)
        ax.set_xlabel(f"{k}, {_unit(model, k, result)}"); ax.set_ylabel(f"{model['property']}, {unit_y}")
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=0.3)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(fontsize=8)
    fig.text(0.01, 0.01, 'Звезда - рекомендованный вариант, ромбы - остальные варианты (серые - не выполняют требований).',
             fontsize=7, color='#555555')
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    buf = io.BytesIO()
    fig.savefig(buf, format='png')
    plt.close(fig)

    seen, sources = set(), []
    for r, _, _ in pts:
        s = _source(r, doc_titles)
        sig = (s['doc_id'], s['page'])
        if sig not in seen:
            seen.add(sig)
            sources.append(s)
    return buf.getvalue(), sources


def _unit(model: Dict, key: str, result: Dict) -> str:
    return (result.get('param_ranges', {}).get(key) or {}).get('unit', '')
