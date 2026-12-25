#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
reference.py

Справочники методов напыления и материалов (этап 0.2). У каждого метода и материала есть одно
основное название и список синонимов; режимы ссылаются на них по номеру (method_id, coating_id,
substrate_id), а исходное написание из статьи сохраняется в *_raw.

Автоматически объединяются только записи, совпадающие после упрощения написания: регистр, пробелы,
все виды дефисов, знак %, скобки, нижние индексы (Y₂O₃ = Y2O3), русские и латинские буквы-двойники
(С/C, А/A). Остальное решает словарь (reference_seed.py, правится в самой базе) или человек: запись,
которой нет в словаре, добавляется как отдельный материал/метод с пометкой «не подтверждено»,
а слишком общие и составные записи («металлы», «NiCr, NiAl») не привязываются и идут в проверку.
"""

import json
import re
import unicodedata
from typing import Dict, List, Optional

METHODS = 'ref_methods'
MATERIALS = 'ref_materials'
_TABLES = {METHODS: ('method_id', 'метод'), MATERIALS: ('material_id', 'материал')}

_LOOKALIKE = str.maketrans({'а': 'a', 'с': 'c', 'о': 'o', 'е': 'e', 'р': 'p', 'х': 'x', 'к': 'k',
                            'м': 'm', 'т': 't', 'н': 'h', 'в': 'b', 'у': 'y', 'і': 'i'})
_MULTI_RE = re.compile(r';|,\s| и | или |/(?!\d)', re.I)
_ELEMENT_RE = re.compile(r'^[A-Z][a-z]?$')


class ReferenceError_(ValueError):
    """Понятная пользователю ошибка справочника."""


def key_of(name) -> str:
    """Упрощённое написание для сравнения названий (см. описание модуля)."""
    s = unicodedata.normalize('NFKC', str(name or '')).lower().replace('ё', 'е')
    s = re.sub(r'(\d),(\d)', r'\1.\2', s)
    s = s.translate(_LOOKALIKE)
    return re.sub(r'[^0-9a-zа-я.&]+', '', s)   # «&» оставляем: A&S (тип порошка) не равно As (мышьяк)


def _clean(raw) -> str:
    return re.sub(r'\s+', ' ', str(raw or '')).strip()


def ensure_reference_tables(con) -> None:
    cur = con.cursor()
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {METHODS} (
        method_id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, kind TEXT,
        synonyms_json TEXT DEFAULT '[]', confirmed INTEGER DEFAULT 0, note TEXT)""")
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {MATERIALS} (
        material_id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, kind TEXT,
        synonyms_json TEXT DEFAULT '[]', confirmed INTEGER DEFAULT 0, note TEXT)""")
    have = {r[1] for r in cur.execute('PRAGMA table_info(spray_regimes)')}
    if have:
        for col, ddl in (('method_id', 'INTEGER'), ('coating_id', 'INTEGER'), ('substrate_id', 'INTEGER'),
                         ('method_raw', 'TEXT'), ('coating_raw', 'TEXT'), ('substrate_raw', 'TEXT'),
                         ('ref_issues', 'TEXT')):
            if col not in have:
                cur.execute(f'ALTER TABLE spray_regimes ADD COLUMN {col} {ddl}')
    con.commit()


def _load_index(con, table: str) -> Dict[str, Dict]:
    """key -> запись справочника (по основному названию и каждому синониму)."""
    idc = _TABLES[table][0]
    index = {}
    for rid, name, kind, syn, confirmed in con.execute(
            f'SELECT {idc}, name, kind, synonyms_json, confirmed FROM {table}'):
        rec = {'id': rid, 'name': name, 'kind': kind, 'confirmed': bool(confirmed)}
        index.setdefault(key_of(name), rec)
        for s in json.loads(syn or '[]'):
            index.setdefault(key_of(s), rec)
    return index


def seed(con) -> Dict[str, int]:
    """Загрузить начальный словарь (повторный запуск ничего не дублирует и не затирает правки)."""
    from . import reference_seed as S
    ensure_reference_tables(con)
    added = {METHODS: 0, MATERIALS: 0}
    for table, rows in ((METHODS, S.METHODS), (MATERIALS, S.MATERIALS)):
        cur = con.cursor()
        for name, kind, synonyms, note in rows:
            if cur.execute(f'SELECT 1 FROM {table} WHERE name = ?', (name,)).fetchone():
                continue
            cur.execute(f'INSERT INTO {table} (name, kind, synonyms_json, confirmed, note) VALUES (?,?,?,?,?)',
                        (name, kind, json.dumps(synonyms, ensure_ascii=False), 1, note))
            added[table] += 1
    con.commit()
    return added


def _vague_reason(table: str, raw: str) -> Optional[str]:
    from . import reference_seed as S
    vague = S.METHODS_VAGUE if table == METHODS else S.MATERIALS_VAGUE
    k = key_of(raw)
    for text, reason in vague.items():
        if key_of(text) == k:
            return reason
    return None


def resolve(con, table: str, raw, auto_add: bool = True, index: Dict = None) -> Dict:
    """
    Найти запись справочника для названия из статьи.

    Возвращает {'status': 'empty' | 'matched' | 'added' | 'pending', 'id', 'name', 'reason'}.
    matched - найдено в справочнике; added - не найдено, создана отдельная запись «не подтверждено»;
    pending - не привязано (слишком общее или составное), нужна проверка человеком.
    """
    raw = _clean(raw)
    if not raw or raw.lower() == 'null':
        return {'status': 'empty', 'id': None, 'name': None, 'reason': None}
    idx = index if index is not None else _load_index(con, table)
    rec = idx.get(key_of(raw))
    if rec:
        return {'status': 'matched', 'id': rec['id'], 'name': rec['name'], 'reason': None}
    reason = _vague_reason(table, raw)
    if reason is None and _MULTI_RE.search(raw):
        reason = 'несколько ' + ('методов' if table == METHODS else 'материалов') + ' в одной записи'
    if reason:
        return {'status': 'pending', 'id': None, 'name': None, 'reason': reason}
    if not auto_add:
        return {'status': 'pending', 'id': None, 'name': None,
                'reason': 'новый ' + _TABLES[table][1] + ' («' + raw + '»)'}
    rid = _insert(con, table, raw, None, 0, 'добавлено автоматически, подтвердите или свяжите с существующим')
    if index is not None:
        index[key_of(raw)] = {'id': rid, 'name': raw, 'kind': None, 'confirmed': False}
    return {'status': 'added', 'id': rid, 'name': raw, 'reason': None}


def _insert(con, table: str, name: str, kind: Optional[str], confirmed: int, note: str = '') -> int:
    if kind is None and table == MATERIALS and _ELEMENT_RE.match(name):
        kind = 'элемент'
    cur = con.cursor()
    cur.execute(f'INSERT INTO {table} (name, kind, synonyms_json, confirmed, note) VALUES (?,?,?,?,?)',
                (name, kind, '[]', confirmed, note))
    con.commit()
    return cur.lastrowid


def add_as_new(con, table: str, raw: str, name: str = None, kind: str = None) -> int:
    """Принять название как новый метод/материал (действие «Добавить как новый»)."""
    raw, name = _clean(raw), _clean(name or raw)
    idx = _load_index(con, table)
    if key_of(name) in idx:
        raise ReferenceError_(f'«{name}» уже есть в справочнике')
    rid = _insert(con, table, name, kind, 1, '')
    if key_of(raw) != key_of(name):
        link_as_synonym(con, table, raw, rid)
    return rid


def link_as_synonym(con, table: str, raw: str, target_id: int) -> None:
    """Добавить написание как синоним существующего метода/материала («Связать с существующим»)."""
    idc = _TABLES[table][0]
    row = con.execute(f'SELECT synonyms_json FROM {table} WHERE {idc} = ?', (target_id,)).fetchone()
    if row is None:
        raise ReferenceError_('Запись справочника не найдена')
    other = _load_index(con, table).get(key_of(raw))
    if other and other['id'] != target_id:
        raise ReferenceError_(f'Написание «{raw}» уже закреплено за «{other["name"]}»')
    syn = json.loads(row[0] or '[]')
    if _clean(raw) not in syn:
        syn.append(_clean(raw))
    con.execute(f'UPDATE {table} SET synonyms_json = ?, confirmed = 1 WHERE {idc} = ?',
                (json.dumps(syn, ensure_ascii=False), target_id))
    con.commit()


def merge(con, table: str, from_id: int, into_id: int) -> None:
    """Объединить две записи справочника: названия и синонимы первой переходят ко второй, режимы переприсваиваются."""
    idc = _TABLES[table][0]
    a = con.execute(f'SELECT name, synonyms_json FROM {table} WHERE {idc} = ?', (from_id,)).fetchone()
    b = con.execute(f'SELECT name, synonyms_json FROM {table} WHERE {idc} = ?', (into_id,)).fetchone()
    if not a or not b or from_id == into_id:
        raise ReferenceError_('Нужны две разные записи справочника')
    syn = json.loads(b[1] or '[]')
    for s in [a[0]] + json.loads(a[1] or '[]'):
        if s not in syn:
            syn.append(s)
    con.execute(f'UPDATE {table} SET synonyms_json = ?, confirmed = 1 WHERE {idc} = ?',
                (json.dumps(syn, ensure_ascii=False), into_id))
    target = con.execute(f'SELECT name FROM {table} WHERE {idc} = ?', (into_id,)).fetchone()[0]
    cols = {METHODS: [('method_id', 'method')],
            MATERIALS: [('coating_id', 'coating_material'), ('substrate_id', 'substrate_material')]}[table]
    for id_col, text_col in cols:
        con.execute(f'UPDATE spray_regimes SET {id_col} = ?, {text_col} = ? WHERE {id_col} = ?',
                    (into_id, target, from_id))
    con.execute(f'DELETE FROM {table} WHERE {idc} = ?', (from_id,))
    con.commit()


def apply_to_regime(con, regime_id: int, flag_new: bool = True, indexes: Dict = None) -> List[str]:
    """
    Привязать метод, материал покрытия и основу одного режима к справочникам.

    Основное название записывается в текстовые столбцы (по ним строятся модели), исходное
    написание остаётся в *_raw. Возвращает список причин для ручной проверки (также пишется в ref_issues).
    """
    row = con.execute('SELECT method, coating_material, substrate_material, method_raw, coating_raw, '
                      'substrate_raw FROM spray_regimes WHERE regime_id = ?', (regime_id,)).fetchone()
    if row is None:
        return []
    method, coating, substrate, m_raw, c_raw, s_raw = row
    reasons: List[str] = []
    updates = {}
    fields = (('method', METHODS, method, m_raw, 'method_id', 'method_raw', 'метод'),
              ('coating_material', MATERIALS, coating, c_raw, 'coating_id', 'coating_raw', 'материал покрытия'),
              ('substrate_material', MATERIALS, substrate, s_raw, 'substrate_id', 'substrate_raw', 'материал основы'))
    for text_col, table, text, raw_saved, id_col, raw_col, title in fields:
        raw = raw_saved if raw_saved else text   # исходное написание берём, если уже сохранено
        res = resolve(con, table, raw, True, (indexes or {}).get(table))
        if res['status'] == 'empty':
            updates[id_col] = None
            continue
        updates[raw_col] = _clean(raw)
        if res['status'] in ('matched', 'added'):
            updates[id_col] = res['id']
            updates[text_col] = res['name']
            if res['status'] == 'added' and flag_new:
                reasons.append(f'{title}: «{_clean(raw)}» новый, добавлен как отдельный, подтвердите')
        else:
            updates[id_col] = None
            reasons.append(f'{title}: «{_clean(raw)}»: {res["reason"]}')
    sets = ', '.join(f'{k} = ?' for k in updates) + ', ref_issues = ?'
    con.execute(f'UPDATE spray_regimes SET {sets} WHERE regime_id = ?',
                list(updates.values()) + [json.dumps(reasons, ensure_ascii=False) if reasons else None, regime_id])
    con.commit()
    return reasons


def migrate_regimes(con) -> Dict:
    """Один раз прогнать все режимы через справочники. Возвращает данные для отчёта."""
    ensure_reference_tables(con)
    before = {c: set() for c in ('method', 'coating_material', 'substrate_material')}
    for m, c, s in con.execute('SELECT COALESCE(method_raw, method), COALESCE(coating_raw, coating_material), '
                               'COALESCE(substrate_raw, substrate_material) FROM spray_regimes'):
        for col, v in (('method', m), ('coating_material', c), ('substrate_material', s)):
            if _clean(v) and _clean(v).lower() != 'null':
                before[col].add(_clean(v))
    seed(con)
    indexes = {METHODS: _load_index(con, METHODS), MATERIALS: _load_index(con, MATERIALS)}
    ids = [r[0] for r in con.execute('SELECT regime_id FROM spray_regimes')]
    pending = {}
    for rid in ids:
        for reason in apply_to_regime(con, rid, flag_new=False, indexes=indexes):
            pending[reason] = pending.get(reason, 0) + 1
    after_methods = con.execute('SELECT COUNT(DISTINCT method_id) FROM spray_regimes WHERE method_id IS NOT NULL').fetchone()[0]
    mats = {r[0] for r in con.execute('SELECT coating_id FROM spray_regimes WHERE coating_id IS NOT NULL')}
    subs = {r[0] for r in con.execute('SELECT substrate_id FROM spray_regimes WHERE substrate_id IS NOT NULL')}
    return {'regimes': len(ids), 'before_methods': len(before['method']), 'after_methods': after_methods,
            'before_coatings': len(before['coating_material']), 'after_coatings': len(mats),
            'before_substrates': len(before['substrate_material']), 'after_substrates': len(subs),
            'pending': pending}
