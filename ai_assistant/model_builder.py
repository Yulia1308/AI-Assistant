#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
model_builder.py

Модели «параметры режима -> свойство покрытия» по любым параметрам, с честной оценкой точности
(этап 1.1 плана).

Что делает:
  * для каждой связки «метод + материал + свойство» перебирает все параметры (ключи из
    params_norm_json, значения уже в основных единицах) и все пары параметров, по которым есть
    достаточно режимов с обоими значениями;
  * строит модели: по одному параметру - полином 1-й или 2-й степени, по паре параметров - линейную;
  * не строит модель, если точек меньше, чем коэффициентов + MARGIN («недостаточно данных»);
  * кроме R² считает ошибку прогноза с поочерёдным исключением режимов (leave-one-out): один режим
    убирается, модель строится по остальным и предсказывает убранный; ошибки усредняются;
  * ставит пометку надёжности по R² и ошибке прогноза вместе («надёжная», «слабая», «высокий риск»).

Пороги (фиксируются в отчёте):
  MARGIN = 3: точек должно быть не меньше, чем коэффициентов + 3.
  надёжная:     R² >= 0.6 и ошибка прогноза <= 0.6 разброса данных (стандартного отклонения свойства);
  слабая:       R² >= 0.3 и ошибка прогноза <= 1.0 разброса данных;
  высокий риск: всё остальное (в том числе модель, которая на новых режимах хуже, чем «всегда среднее»).
"""

import json
import math
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

MARGIN = 3
RELIABLE_R2, RELIABLE_RATIO = 0.6, 0.6
WEAK_R2, WEAK_RATIO = 0.3, 1.0
MIN_DISTINCT = 3          # сколько разных значений параметра нужно, чтобы считать, что он варьировался

PROPERTIES = {
    'porosity_percent': ('Пористость', '%'),
    'hardness': ('Твёрдость', 'HV'),
    'bond_strength': ('Прочность сцепления', 'МПа'),
}

RELIABLE, WEAK, RISKY = 'надёжная', 'слабая', 'высокий риск'


# ---------------------------------------------------------------------------
# Значения свойств

HORIZONTAL_SPACE = r'[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]'


def _num(text: str) -> float:
    groups = re.split(rf'{HORIZONTAL_SPACE}+', text)
    if len(groups) > 1:
        leading = groups[0].lstrip('+-')
        trailing = re.split(r'[.,eE]', groups[-1], maxsplit=1)[0]
        if len(leading) > 3 or len(trailing) != 3 or any(len(group) != 3 for group in groups[1:-1]):
            raise ValueError('Некорректная группировка цифр')
    return float(''.join(groups).replace(',', '.'))


def _norm_text(text) -> str:
    s = str(text if text is not None else '').replace('\xa0', ' ').replace('\u202f', ' ')
    for d in '‒–—―−':
        s = s.replace(d, '-')
    return s.replace('÷', '-')


MEASUREMENT_NUMBER = rf'[+-]?\d+(?:{HORIZONTAL_SPACE}+\d+)*(?:[.,]\d+)?(?:[eE][+-]?\d+)?'


def _measurement(text, unit):
    text = _norm_text(text)
    if re.search(r'более|менее|свыше|^\s*до\s|[<>≤≥]', text, re.I):
        return None
    text = re.sub(r'([+-])\s+(?=\d)', r'\1', text)
    number = MEASUREMENT_NUMBER
    match = re.search(
        rf'(?<![\w.,+\-])(?P<value>{number})(?:\s*-\s*(?P<end>{number}))?'
        rf'(?:\s*±\s*(?P<spread>{number}))?\s*{unit}', text, re.I,
    )
    if not match or re.search(rf'\d{HORIZONTAL_SPACE}+$', text[:match.start()]):
        return None
    try:
        values = [_num(match[name]) for name, value in match.groupdict().items()
                  if name in ('value', 'end', 'spread', 'trailing_spread') and value is not None]
    except ValueError:
        return None
    return match if all(math.isfinite(v) and v >= 0 for v in values) else None


def _measurement_value(match):
    value = _num(match['value'])
    return value / 2 + _num(match['end']) / 2 if match['end'] is not None else value


def parse_hv(text) -> Optional[float]:
    """Твёрдость по Виккерсу без учёта нагрузки и погрешности."""
    details = hardness_details(text)
    return details['value_hv'] if details is not None else None


def hardness_details(text):
    match = _measurement(
        text, rf'HV(?:\s*(?P<load>\d+(?:[.,]\d+)?)|\b)'
        rf'(?:\s*±\s*(?P<trailing_spread>{MEASUREMENT_NUMBER})(?![\w.,]))?',
    )
    if not match:
        return None
    if re.match(r'\s*±', match.string[match.end():]) or (match['spread'] and match['trailing_spread']):
        return None
    spread = match['spread'] or match['trailing_spread']
    return {'value_hv': _measurement_value(match),
            'spread_hv': _num(spread) if spread is not None else None,
            'load_label': match['load']}


def parse_mpa(text) -> Optional[float]:
    """Прочность сцепления в МПа по единице первого найденного измерения."""
    match = _measurement(text, r'(?P<unit>MPa|МПа|GPa|ГПа)\b')
    if not match:
        return None
    multiplier = 1000 if match['unit'].lower() in ('gpa', 'гпа') else 1
    value = _measurement_value(match) * multiplier
    return value if math.isfinite(value) else None


def property_value(regime: Dict, prop: str) -> Optional[float]:
    raw = regime.get(prop)
    if raw is None or raw == '':
        return None
    if prop == 'porosity_percent':
        try:
            value = float(raw)
            return value if 0 <= value <= 100 else None
        except (TypeError, ValueError):
            return None
    return parse_hv(raw) if prop == 'hardness' else parse_mpa(raw)


def regime_params(regime: Dict) -> Dict[str, Tuple[float, str]]:
    """{ключ параметра: (значение, единицы)} из params_norm_json; берутся только числа (не границы и не списки)."""
    raw = regime.get('params_norm_json') or regime.get('params_norm')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    out = {}
    for key, rec in (raw or {}).items():
        if re.search(r' \(\d+\)$', key):         # повтор того же параметра в одном режиме
            continue
        if rec.get('value') is None or rec.get('kind') not in ('exact', 'range', 'approx'):
            continue
        if rec.get('issues'):                     # запись с причиной для проверки в модель не берём
            continue
        out[key] = (float(rec['value']), rec.get('unit') or '')
    return out


# ---------------------------------------------------------------------------
# Подгонка

def _design(cols: List['np.ndarray'], kind: str) -> 'np.ndarray':
    n = len(cols[0])
    if kind == 'poly1':
        return np.column_stack([cols[0], np.ones(n)])
    if kind == 'poly2':
        return np.column_stack([cols[0] ** 2, cols[0], np.ones(n)])
    return np.column_stack([cols[0], cols[1], np.ones(n)])           # linear2


def _fit_raw(cols, y, kind):
    """Подгонка в стандартизованных переменных (устойчиво) и перевод коэффициентов в исходные единицы."""
    mu = [float(c.mean()) for c in cols]
    sd = [float(c.std()) or 1.0 for c in cols]
    z = [(c - m) / s for c, m, s in zip(cols, mu, sd)]
    A = _design(z, kind)
    beta, *_ = np.linalg.lstsq(A, y, rcond=None)
    if kind == 'poly1':
        a, c0 = beta
        k1 = a / sd[0]
        return [float(k1), float(c0 - k1 * mu[0])]
    if kind == 'poly2':
        a, b, c0 = beta
        s, m = sd[0], mu[0]
        k2 = a / s ** 2
        k1 = b / s - 2 * a * m / s ** 2
        k0 = c0 - b * m / s + a * m ** 2 / s ** 2
        return [float(k2), float(k1), float(k0)]
    a, b, c0 = beta
    k1, k2 = a / sd[0], b / sd[1]
    return [float(k1), float(k2), float(c0 - k1 * mu[0] - k2 * mu[1])]


def predict_with(kind: str, coeffs: List[float], xs: List[float]) -> float:
    if kind == 'poly1':
        return coeffs[0] * xs[0] + coeffs[1]
    if kind == 'poly2':
        return coeffs[0] * xs[0] ** 2 + coeffs[1] * xs[0] + coeffs[2]
    return coeffs[0] * xs[0] + coeffs[1] * xs[1] + coeffs[2]


N_COEFFS = {'poly1': 2, 'poly2': 3, 'linear2': 3}


def min_points_for(kind: str) -> int:
    return N_COEFFS[kind] + MARGIN


def fit_model(xs_cols: List[List[float]], ys: List[float], kind: str) -> Optional[Dict]:
    """
    Построить одну модель и оценить её точность. None - если данных не хватает или параметр не менялся.
    xs_cols - значения параметров (один или два списка), ys - значения свойства.
    """
    if np is None:
        raise RuntimeError('нужен numpy (pip install numpy)')
    cols = [np.array(c, dtype=float) for c in xs_cols]
    y = np.array(ys, dtype=float)
    n = len(y)
    if n < min_points_for(kind):
        return None
    need_distinct = 2 if kind == 'linear2' else MIN_DISTINCT
    if any(len({round(float(v), 9) for v in c}) < need_distinct for c in cols):
        return None
    # у пары параметров не должны быть коллинеарны (иначе второй параметр ничего не добавляет)
    if kind == 'linear2' and np.linalg.matrix_rank(_design(cols, kind)) < 3:
        return None

    coeffs = _fit_raw(cols, y, kind)
    pred = np.array([predict_with(kind, coeffs, [c[i] for c in cols]) for i in range(n)])
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    ss_res = float(np.sum((y - pred) ** 2))
    if ss_tot < 1e-12:
        return None                      # свойство во всех режимах одинаково: нечего объяснять
    r2 = 1 - ss_res / ss_tot

    errs = []
    for i in range(n):
        keep = [j for j in range(n) if j != i]
        sub = [c[keep] for c in cols]
        co = _fit_raw(sub, y[keep], kind)
        errs.append(predict_with(kind, co, [c[i] for c in cols]) - y[i])
    errs = np.array(errs)
    loo_rmse = float(np.sqrt(np.mean(errs ** 2)))
    loo_r2 = 1 - float(np.sum(errs ** 2)) / ss_tot
    sd_y = float(y.std())
    ratio = loo_rmse / sd_y if sd_y > 1e-12 else float('inf')

    return {'kind': kind, 'coeffs': coeffs, 'r2': round(r2, 4), 'loo_rmse': round(loo_rmse, 4),
            'loo_r2': round(loo_r2, 4), 'sd_y': round(sd_y, 4), 'ratio': round(ratio, 4), 'n_points': n}


def reliability(r2: float, ratio: float) -> str:
    if r2 >= RELIABLE_R2 and ratio <= RELIABLE_RATIO:
        return RELIABLE
    if r2 >= WEAK_R2 and ratio <= WEAK_RATIO:
        return WEAK
    return RISKY


def fnum(x, nd: Optional[int] = None) -> str:
    """Число для показа в тексте: запятая, без лишних знаков (693.333 -> 693,3; 0.7288 -> 0,73)."""
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return str(x)
    if nd is None:
        nd = 1 if abs(x) >= 100 else 2
    from decimal import Decimal, ROUND_HALF_UP
    d = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP)   # 2136.85 -> 2136,9
    t = f'{d:,.{nd}f}'
    if '.' in t:
        t = t.rstrip('0').rstrip('.')
    t = t.replace(',', '\u00a0').replace('.', ',')                                         # тысячи пробелом, дробная запятая
    return t if t not in ('-0', '') else '0'


def _coef(v: float) -> str:
    """Коэффициент уравнения: 4 значащие цифры, запятая."""
    t = f'{v:.4g}'
    return t.replace('.', ',') if 'e' not in t else f'{v:.3e}'.replace('.', ',')


def equation_text(model: Dict) -> str:
    names = [p['key'] for p in model['params']]
    c = [_coef(v) for v in model['coeffs']]
    y = model['property_label']
    if model['kind'] == 'poly1':
        return f'{y} = {c[0]}·[{names[0]}] + {c[1]}'
    if model['kind'] == 'poly2':
        return f'{y} = {c[0]}·[{names[0]}]² + {c[1]}·[{names[0]}] + {c[2]}'
    return f'{y} = {c[0]}·[{names[0]}] + {c[1]}·[{names[1]}] + {c[2]}'


# ---------------------------------------------------------------------------
# Сборка моделей по всем режимам

def _usable(regime: Dict) -> bool:
    method = (regime.get('method') or '').strip()
    material = (regime.get('coating_material') or '').strip()
    if not method or not material:
        return False
    from .regime_regression import RegimeRegression
    return RegimeRegression.is_regression_regime(regime)


def build_models(regimes: List[Dict], min_points_override: int = None) -> Dict:
    """
    Построить все модели по списку режимов.

    Возвращает {'models': [...], 'skipped': [...], 'summary': {...}}.
    skipped - связки, где данных не хватило (с числом точек), чтобы в отчёте было видно, что исчезло.
    """
    groups: Dict[Tuple[str, str], List[Dict]] = {}
    for r in regimes:
        if _usable(r):
            groups.setdefault((r['method'].strip(), r['coating_material'].strip()), []).append(r)

    models, skipped = [], []
    records = {r.get('regime_id'): r for r in regimes}
    for (method, material), rows in sorted(groups.items()):
        for prop, (label, unit_y) in PROPERTIES.items():
            data = []                                   # (regime_id, y, {param: (value, unit)})
            for r in rows:
                y = property_value(r, prop)
                if y is None:
                    continue
                data.append((r.get('regime_id'), y, regime_params(r)))
            if not data:
                continue
            keys = sorted({(k, u) for _, _, p in data for k, (v, u) in p.items()})
            # --- по одному параметру ---
            single = {}
            for key, unit in keys:
                pts = _dedupe([(rid, y, [p[key][0]]) for rid, y, p in data
                               if key in p and p[key][1] == unit], records)
                single[(key, unit)] = pts
                best = _best_single(pts, key, unit, method, material, prop, label, unit_y)
                if best:
                    models.append(best)
                elif len(pts) >= 2 and _varies(pts, 0):
                    skipped.append({'method': method, 'material': material, 'property': label,
                                    'params': [key], 'n_points': len(pts), 'reason': _skip_reason(pts, 'poly1')})
            # --- по паре параметров ---
            for i in range(len(keys)):
                for j in range(i + 1, len(keys)):
                    (k1, u1), (k2, u2) = keys[i], keys[j]
                    pts = _dedupe([(rid, y, [p[k1][0], p[k2][0]]) for rid, y, p in data
                                   if k1 in p and k2 in p and p[k1][1] == u1 and p[k2][1] == u2], records)
                    if len(pts) < 2 or not (_varies(pts, 0) and _varies(pts, 1)):
                        continue
                    fit = fit_model([[q[2][0] for q in pts], [q[2][1] for q in pts]], [q[1] for q in pts], 'linear2')
                    if fit is None:
                        skipped.append({'method': method, 'material': material, 'property': label,
                                        'params': [k1, k2], 'n_points': len(pts), 'reason': _skip_reason(pts, 'linear2')})
                        continue
                    models.append(_pack(fit, method, material, prop, label, unit_y,
                                        [(k1, u1), (k2, u2)], pts))
    for model in models:
        model['n_articles'] = len({records[rid]['doc_id'] for rid in model['regime_ids']
                                   if rid in records and records[rid].get('doc_id')
                                   and records[rid].get('source_kind') != 'own'})
    summary = {
        'models': len(models), 'skipped': len(skipped),
        'by_reliability': {r: sum(1 for m in models if m['reliability'] == r) for r in (RELIABLE, WEAK, RISKY)},
        'groups_with_models': sorted({(m['method'], m['material']) for m in models}),
    }
    return {'models': models, 'skipped': skipped, 'summary': summary}


def _skip_reason(pts, kind) -> str:
    if len(pts) < min_points_for(kind):
        return f'недостаточно данных: {len(pts)} точек, нужно не меньше {min_points_for(kind)}'
    return 'параметры почти не менялись или свойство одинаково во всех режимах'


def _dedupe(points, records):
    seen, out = set(), []
    for rid, y, xs in points:
        row = records.get(rid, {})
        if 'experiment_id' in row:
            sig = ('experiment', row['experiment_id'])
        else:
            sig = ('observation', rid)
        if sig in seen:
            continue
        seen.add(sig)
        out.append((rid, y, xs))
    return out


def _varies(points, idx) -> bool:
    return len({round(p[2][idx], 9) for p in points}) >= 2


def _best_single(pts, key, unit, method, material, prop, label, unit_y):
    cands = []
    for kind in ('poly1', 'poly2'):
        fit = fit_model([[q[2][0] for q in pts]], [q[1] for q in pts], kind)
        if fit:
            cands.append(fit)
    if not cands:
        return None
    # проще лучше: сложную модель берём, только если ошибка прогноза заметно меньше
    cands.sort(key=lambda f: (f['loo_rmse'], N_COEFFS[f['kind']]))
    best = cands[0]
    simple = next((f for f in cands if f['kind'] == 'poly1'), None)
    if simple and best['kind'] == 'poly2' and best['loo_rmse'] > 0.9 * simple['loo_rmse']:
        best = simple
    return _pack(best, method, material, prop, label, unit_y, [(key, unit)], pts)


def _pack(fit, method, material, prop, label, unit_y, params, pts) -> Dict:
    ranges = {}
    for idx, (key, unit) in enumerate(params):
        vals = [q[2][idx] for q in pts]
        ranges[key] = (min(vals), max(vals))
    ys = [q[1] for q in pts]
    rel = reliability(fit['r2'], fit['ratio'])
    model = {
        'method': method, 'material': material, 'property': prop, 'property_label': label, 'unit_y': unit_y,
        'params': [{'key': k, 'unit': u} for k, u in params], 'kind': fit['kind'], 'coeffs': fit['coeffs'],
        'r2': fit['r2'], 'loo_rmse': fit['loo_rmse'], 'loo_r2': fit['loo_r2'], 'sd_y': fit['sd_y'],
        'n_points': fit['n_points'], 'regime_ids': [q[0] for q in pts],
        'ranges': ranges, 'y_range': (min(ys), max(ys)), 'reliability': rel,
    }
    model['equation'] = equation_text(model)
    model['reliability_note'] = (f'R² = {fnum(fit["r2"], 2)}, RMSE {fnum(fit["loo_rmse"])} {unit_y} '
                                 f'(разброс данных ± {fnum(fit["sd_y"])} {unit_y})')
    return model


def predict(model: Dict, values: Dict[str, float]) -> float:
    return predict_with(model['kind'], model['coeffs'], [values[p['key']] for p in model['params']])


# ---------------------------------------------------------------------------
# Хранение моделей в базе

def ensure_model_table(con) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS regression_models (
        model_id INTEGER PRIMARY KEY AUTOINCREMENT, method TEXT, material TEXT, property TEXT,
        params_json TEXT, kind TEXT, coeffs_json TEXT, r2 REAL, loo_rmse REAL, loo_r2 REAL, sd_y REAL,
        n_points INTEGER, regime_ids_json TEXT, ranges_json TEXT, reliability TEXT, data_mode TEXT,
        created_at TEXT)""")
    con.commit()


def save_models(con, result: Dict, data_mode: str = 'all') -> int:
    """Заменить сохранённые модели свежими. Возвращает число записанных."""
    ensure_model_table(con)
    con.execute('DELETE FROM regression_models WHERE data_mode = ?', (data_mode,))
    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    for m in result['models']:
        con.execute("""INSERT INTO regression_models (method, material, property, params_json, kind, coeffs_json,
            r2, loo_rmse, loo_r2, sd_y, n_points, regime_ids_json, ranges_json, reliability, data_mode, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (m['method'], m['material'], m['property'], json.dumps(m['params'], ensure_ascii=False),
                     m['kind'], json.dumps(m['coeffs']), m['r2'], m['loo_rmse'], m['loo_r2'], m['sd_y'],
                     m['n_points'], json.dumps(m['regime_ids']), json.dumps(m['ranges'], ensure_ascii=False),
                     m['reliability'], data_mode, now))
    con.commit()
    return len(result['models'])


def load_regimes(con) -> List[Dict]:
    """Режимы из базы в виде словарей (для построения моделей без DatabaseManager)."""
    con.row_factory = __import__('sqlite3').Row
    rows = [dict(r) for r in con.execute('SELECT * FROM spray_regimes')]
    con.row_factory = None
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='regime_source_links'").fetchone():
        from .regime_sources import mark_observations
        return mark_observations(con, rows)
    return rows
