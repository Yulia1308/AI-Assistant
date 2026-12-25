#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_models.py

Построить модели «параметры режима -> свойство» по любым параметрам (этап 1.1 плана), сохранить
их в таблицу regression_models и вывести отчёт: сколько моделей было по прежнему правилу
(от 2 точек) и сколько осталось после введения минимума точек, по каким материалам данных хватает.

Запуск из корня проекта:  python build_models.py
"""

import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from ai_assistant import model_builder as M  # noqa: E402
from ai_assistant.regime_regression import RegimeRegression  # noqa: E402

DB_PATH = os.path.join(ROOT, 'ai_assistant', 'chroma_db', 'documents.db')
REPORT = os.path.join(ROOT, 'ОТЧЁТ_МОДЕЛИ.txt')


class _Source:
    """Минимальная замена DatabaseManager для старого RegimeRegression."""

    def __init__(self, regimes):
        self._regimes = regimes

    def get_all_regimes(self):
        out = []
        for r in self._regimes:
            r = dict(r)
            try:
                r['parameters'] = json.loads(r.get('parameters_json') or '{}')
            except ValueError:
                r['parameters'] = {}
            out.append(r)
        return out


def main(db_path: str = DB_PATH):
    con = sqlite3.connect(db_path)
    regimes = M.load_regimes(con)

    old = RegimeRegression(_Source(regimes))
    old.fit_all(min_points=2)
    old.fit_all_multivariate(min_points=3)
    n_old = len(old.models) + len(old.multivariate_models)

    result = M.build_models(regimes)
    M.save_models(con, result)
    models = result['models']
    s = result['summary']

    lines = [f'Режимов: {len(regimes)}', '',
             f'Моделей по прежнему правилу (от 2 точек, только один параметр или дистанция+температура): {n_old}',
             f'Моделей после введения минимума точек (коэффициентов + {M.MARGIN}): {len(models)}',
             f'  надёжных: {s["by_reliability"][M.RELIABLE]}, слабых: {s["by_reliability"][M.WEAK]}, '
             f'с высоким риском: {s["by_reliability"][M.RISKY]}',
             f'Связок, где данных не хватило: {len(result["skipped"])}', '',
             'Пороги надёжности: надёжная - R² >= %.1f и ошибка прогноза <= %.1f разброса данных; слабая - R² >= %.1f '
             'и ошибка <= %.1f разброса; остальное - высокий риск.' % (M.RELIABLE_R2, M.RELIABLE_RATIO, M.WEAK_R2, M.WEAK_RATIO),
             '', 'По каким связкам «метод + материал» есть модели:']
    for method, material in s['groups_with_models']:
        cnt = sum(1 for m in models if (m['method'], m['material']) == (method, material))
        lines.append(f'  {method} | {material}: моделей {cnt}')
    lines += ['', 'Модели:']
    for m in sorted(models, key=lambda m: (m['method'], m['material'], m['property_label'], -m['r2'])):
        names = ' + '.join(p['key'] for p in m['params'])
        lines.append(f"  [{m['reliability']}] {m['method']} | {m['material']} | {m['property_label']} <- {names} "
                     f"({'линейная' if m['kind'] in ('poly1', 'linear2') else 'квадратичная'}, {m['n_points']} точек): "
                     f"{m['reliability_note']}")
    lines += ['', 'Связки, где модель не построена (первые 40):']
    for sk in sorted(result['skipped'], key=lambda x: -x['n_points'])[:40]:
        lines.append(f"  {sk['method']} | {sk['material']} | {sk['property']} <- {' + '.join(sk['params'])}: {sk['reason']}")
    text = '\n'.join(lines)
    print(text)
    with open(REPORT, 'w', encoding='utf-8') as f:
        f.write(text)
    print('\nОтчёт сохранён:', REPORT)


if __name__ == '__main__':
    main(*sys.argv[1:2])
