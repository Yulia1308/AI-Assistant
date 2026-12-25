"""
График зависимости "параметр процесса -> свойство покрытия" по данным из базы.

Точки берутся из тех же режимов, что и для регрессии, поэтому каждая точка
подписана источником (документ и страница). Поверх точек рисуется кривая модели.
"""

import io
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def collect_points(rr, key: str, regimes: List[Dict]) -> List[Tuple[float, float, str]]:
    """Точки (x, y, подпись источника) для ключа вида 'метод | материал | параметр -> свойство'."""
    try:
        method, material, rest = [s.strip() for s in key.split(' | ', 2)]
        param, label = [s.strip() for s in rest.split(' -> ', 1)]
    except ValueError:
        return []

    field = next((f for f, l in rr.RESULT_FIELDS.items() if l == label), None)
    if field is None:
        return []

    points = []
    for r in regimes:
        if not rr.is_regression_regime(r):
            continue
        if (r.get('method') or 'не указан') != method:
            continue
        if (r.get('coating_material') or 'не указан') != material:
            continue
        raw = r.get(field)
        if raw in (None, ''):
            continue
        y = raw if field == 'porosity_percent' else rr._parse_numeric(raw)
        x = rr._parse_numeric((r.get('parameters') or {}).get(param))
        if x is None or y is None:
            continue
        src = str(r.get('doc_id') or '?')
        if r.get('source_page'):
            src += f", стр. {r['source_page']}"
        points.append((float(x), float(y), src))
    return points


def render_png(rr, key: str, regimes: List[Dict]) -> Optional[bytes]:
    model = rr.models.get(key)
    points = collect_points(rr, key, regimes)
    if model is None or not points:
        return None

    xs = np.array([p[0] for p in points])
    ys = np.array([p[1] for p in points])
    sources = sorted({p[2] for p in points})

    fig, ax = plt.subplots(figsize=(7, 4.2), dpi=110)
    ax.scatter(xs, ys, color='#1f5fa8', zorder=3, label='данные из статей')

    lo, hi = model['x_range']
    grid = np.linspace(lo, hi, 100)
    ax.plot(grid, np.polyval(model['coeffs'], grid), color='#c0392b',
            label=f"модель (степень {model['degree']}, R2 = {model['r2']})")

    param, label = key.split(' | ')[2].split(' -> ')
    ax.set_xlabel(param)
    ax.set_ylabel(label)
    ax.set_title(key.split(' | ')[0] + ', ' + key.split(' | ')[1], fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)

    shown = sources[:4]
    footer = 'Источники: ' + '; '.join(s if len(s) < 45 else s[:42] + '...' for s in shown)
    if len(sources) > len(shown):
        footer += f' и ещё {len(sources) - len(shown)}'
    fig.text(0.01, 0.01, footer, fontsize=7, color='#555555', ha='left', va='bottom')
    fig.tight_layout(rect=(0, 0.05, 1, 1))

    buf = io.BytesIO()
    fig.savefig(buf, format='png')
    plt.close(fig)
    return buf.getvalue()
