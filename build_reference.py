#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_reference.py

Один раз создать справочники методов и материалов и привязать к ним уже извлечённые режимы
(этап 0.2 плана). Режимы получают method_id / coating_id / substrate_id, исходные написания
сохраняются в method_raw / coating_raw / substrate_raw, в текстовых столбцах остаётся основное
название. Скрипт можно запускать повторно.

Запуск из корня проекта:  python build_reference.py
"""

import collections
import json
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from ai_assistant import reference  # noqa: E402

DB_PATH = os.path.join(ROOT, 'ai_assistant', 'chroma_db', 'documents.db')
REPORT = os.path.join(ROOT, 'ОТЧЁТ_СПРАВОЧНИКИ.txt')


def _groups(con, table, idc, col_id, col_raw):
    """основное название -> {исходное написание: сколько режимов}"""
    out = collections.defaultdict(collections.Counter)
    names = dict(con.execute(f'SELECT {idc}, name FROM {table}'))
    for rid, raw in con.execute(f'SELECT {col_id}, {col_raw} FROM spray_regimes WHERE {col_id} IS NOT NULL'):
        out[names[rid]][raw] += 1
    return out


def main(db_path: str = DB_PATH):
    backup = db_path + '.bak_reference'
    if not os.path.exists(backup):
        shutil.copy2(db_path, backup)
        print('Копия базы:', backup)
    con = sqlite3.connect(db_path)
    rep = reference.migrate_regimes(con)

    lines = [f"Режимов: {rep['regimes']}", '',
             f"Методов:            было {rep['before_methods']}, стало {rep['after_methods']}",
             f"Материалов покрытия: было {rep['before_coatings']}, стало {rep['after_coatings']}",
             f"Материалов основы:   было {rep['before_substrates']}, стало {rep['after_substrates']}", '']

    for title, table, idc, col_id, col_raw in (
            ('МЕТОДЫ: что с чем объединено', reference.METHODS, 'method_id', 'method_id', 'method_raw'),
            ('МАТЕРИАЛЫ ПОКРЫТИЯ: что с чем объединено', reference.MATERIALS, 'material_id', 'coating_id', 'coating_raw'),
            ('МАТЕРИАЛЫ ОСНОВЫ: что с чем объединено', reference.MATERIALS, 'material_id', 'substrate_id', 'substrate_raw')):
        lines.append(title + ' (только группы, где было больше одного написания)')
        g = _groups(con, table, idc, col_id, col_raw)
        for name, c in sorted(g.items()):
            if len(c) > 1:
                lines.append(f'  {name}: ' + '; '.join(f'«{k}» ×{v}' for k, v in c.most_common()))
        lines.append('')

    lines.append('ДОБАВЛЕНО КАК ОТДЕЛЬНЫЕ (нет в словаре, не подтверждено, решение за человеком):')
    for table, label in ((reference.METHODS, 'метод'), (reference.MATERIALS, 'материал')):
        for (name,) in con.execute(f'SELECT name FROM {table} WHERE confirmed = 0 ORDER BY name'):
            lines.append(f'  {label}: {name}')
    lines += ['', 'НЕ ПРИВЯЗАНО (слишком общее или несколько в одной записи; режимы попали в «проверить вручную»):']
    for reason, n in sorted(rep['pending'].items()):
        lines.append(f'  ×{n}  {reason}')
    text = '\n'.join(lines)
    print(text)
    with open(REPORT, 'w', encoding='utf-8') as f:
        f.write(text)
    print('\nОтчёт сохранён:', REPORT)


if __name__ == '__main__':
    main(*sys.argv[1:2])
