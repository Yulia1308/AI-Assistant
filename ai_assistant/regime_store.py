#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_store.py

Работа с таблицей режимов напыления (spray_regimes) вручную (этап 3 плана):
  * список с фильтрами (метод, материал, основа, статья, источник, состояние);
  * карточка режима: все параметры и свойства, статья и страница, история исправлений;
  * исправление значений: исходное значение хранится в original_json, каждая правка пишется
    в таблицу regime_edits (что было, что стало, когда);
  * отметка «проверено», «отклонено», удаление;
  * вкладка «Проверить вручную»: причины, принять / отклонить / связать со справочником;
  * собственные эксперименты (ручной ввод и загрузка из Excel с проверкой строк), выгрузка в Excel;
  * RegimeView: «срез» базы для расчётов (все / только проверенные / только свои);
    отклонённые режимы не используются ни в одном срезе.

Исправленные, проверенные и отклонённые режимы защищены от перезаписи при повторной обработке
статьи (см. DatabaseManager.clear_regimes_for_document / add_regime).

Все функции принимают DatabaseManager (используется db.connection).
"""

import hashlib
import re
from decimal import Decimal
import io
import json
import math
from datetime import datetime
from typing import Dict, List, Optional

OWN_DOC_ID = 'own_experiments'
SOURCE_ARTICLE = 'article'
SOURCE_OWN = 'own'

NUMERIC_FIELDS = ('distance_mm', 'temperature_c', 'feed_rate', 'porosity_percent')
TEXT_FIELDS = ('method', 'substrate_material', 'coating_material', 'bond_strength', 'hardness',
               'other_properties')
META_FIELDS = ('meas_method', 'meas_date', 'source_note', 'layer', 'porosity_kind')
LAYER_VALUES = ('подслой', 'верхний слой', 'не указано')
POROSITY_KINDS = ('открытая', 'общая', 'закрытая', 'не указано')
EDITABLE_FIELDS = TEXT_FIELDS + NUMERIC_FIELDS + META_FIELDS

# Допустимые пределы: защита от опечаток при ручном вводе (значение вне диапазона отклоняется)
LIMITS = {
    'distance_mm': (0, 2000),
    'temperature_c': (-50, 20000),
    'feed_rate': (0, 100000),
    'porosity_percent': (0, 100),
}

FIELD_TITLES = {
    'method': 'Метод напыления',
    'substrate_material': 'Материал основы',
    'coating_material': 'Материал покрытия',
    'distance_mm': 'Дистанция, мм',
    'temperature_c': 'Температура, °C',
    'feed_rate': 'Расход порошка',
    'porosity_percent': 'Пористость, %',
    'bond_strength': 'Прочность сцепления',
    'hardness': 'Твёрдость',
    'other_properties': 'Комментарий',
    'meas_method': 'Метод измерения',
    'layer': 'Слой',
    'porosity_kind': 'Вид пористости',
    'meas_date': 'Дата',
    'source_note': 'Автор / файл',
}

# Числовые поля старой таблицы -> ключ параметра для моделей (units.py)
LEGACY_PARAM_KEYS = {
    'distance_mm': ('Дистанция напыления', 'мм'),
    'temperature_c': ('Температура частиц', '°C'),
    'feed_rate': ('Расход порошка', 'г/мин'),
}

MODES = ('all', 'verified', 'own')

STATE_TEXT = {
    'verified': 'проверен',
    'unverified': 'не проверен',
    'review': 'на проверке',
    'rejected': 'отклонён',
}


class StoreError(ValueError):
    """Понятная пользователю ошибка (неверное значение, нет записи и т.п.)."""


# 1 — тот же опыт, 0 — подтверждённо разные, -1 — только общая карточка.
_RECONNECT_SOURCES = """
    INSERT INTO regime_source_links (left_id, right_id, same_experiment)
    SELECT a.neighbor, b.neighbor,
           CASE WHEN a.kind=1 AND b.kind=1 THEN 1
                WHEN (a.kind=1 AND b.kind=0) OR (a.kind=0 AND b.kind=1) THEN 0
                ELSE -1 END
    FROM (
      SELECT CASE WHEN left_id={rid} THEN right_id ELSE left_id END AS neighbor, same_experiment AS kind
      FROM regime_source_links WHERE left_id={rid} OR right_id={rid}
    ) a JOIN (
      SELECT CASE WHEN left_id={rid} THEN right_id ELSE left_id END AS neighbor, same_experiment AS kind
      FROM regime_source_links WHERE left_id={rid} OR right_id={rid}
    ) b ON a.neighbor < b.neighbor
    JOIN spray_regimes x ON x.regime_id=a.neighbor
    JOIN spray_regimes y ON y.regime_id=b.neighbor
    ON CONFLICT(left_id, right_id) DO UPDATE SET
      same_experiment=MAX(regime_source_links.same_experiment, excluded.same_experiment)
"""
_REMOVE_SOURCE_LINKS = "DELETE FROM regime_source_links WHERE left_id={rid} OR right_id={rid}"


def ensure_regime_columns(connection) -> None:
    """Добавить в spray_regimes служебные столбцы и таблицу правок, если их ещё нет (безопасно повторно)."""
    cur = connection.cursor()
    have = {r[1] for r in cur.execute("PRAGMA table_info(spray_regimes)")}
    if not have:
        return
    wanted = [
        ('verified', "INTEGER DEFAULT 0"),
        ('source_kind', f"TEXT DEFAULT '{SOURCE_ARTICLE}'"),
        ('original_json', "TEXT"),
        ('edited_at', "TEXT"),
        ('params_norm_json', "TEXT"),   # параметры в основных единицах (units.py)
        ('unit_issues', "TEXT"),         # причины ручной проверки по единицам (JSON)
        ('rejected', "INTEGER DEFAULT 0"),   # отклонено: хранится, но в моделях не используется
        ('source_note', "TEXT"),          # для своих экспериментов: автор или файл
        ('meas_method', "TEXT"),          # метод измерения свойств
        ('meas_date', "TEXT"),            # дата эксперимента
        ('layer', "TEXT"),                # подслой / верхний слой / не указано (приложение Г)
        ('porosity_kind', "TEXT"),         # открытая / общая / закрытая / не указано (приложение В)
    ]
    for name, ddl in wanted:
        if name not in have:
            cur.execute(f"ALTER TABLE spray_regimes ADD COLUMN {name} {ddl}")
    cur.execute("""CREATE TABLE IF NOT EXISTS regime_edits (
        edit_id INTEGER PRIMARY KEY AUTOINCREMENT, regime_id INTEGER NOT NULL, field TEXT,
        old_value TEXT, new_value TEXT, edited_at TEXT, action TEXT DEFAULT 'edit')""")
    cur.execute("""CREATE TABLE IF NOT EXISTS regime_source_links (
        left_id INTEGER NOT NULL, right_id INTEGER NOT NULL, same_experiment INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (left_id, right_id), CHECK (left_id < right_id))""")
    if cur.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' "
                   "AND name='preserve_regime_source_links'").fetchone():
        cur.execute("DROP TRIGGER preserve_regime_source_links")
    cur.execute(f"""CREATE TRIGGER IF NOT EXISTS reconnect_regime_sources
        BEFORE DELETE ON spray_regimes
        BEGIN
          {_RECONNECT_SOURCES.format(rid='OLD.regime_id')};
          {_REMOVE_SOURCE_LINKS.format(rid='OLD.regime_id')};
        END""")
    connection.commit()


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M')


def _text(v) -> str:
    if v is None:
        return ''
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


def _log_edit(conn, regime_id: int, field: str, old, new, action: str = 'edit') -> None:
    conn.execute("INSERT INTO regime_edits (regime_id, field, old_value, new_value, edited_at, action) "
                 "VALUES (?,?,?,?,?,?)", (regime_id, field, _text(old), _text(new), _now(), action))


def parse_number(value, field: str) -> Optional[float]:
    """Число из строки пользователя: пусто -> None, запятая допустима, пределы проверяются."""
    if value is None:
        return None
    text = str(value).strip().replace(',', '.').replace(' ', '')
    if text == '':
        return None
    try:
        num = float(text)
    except ValueError:
        raise StoreError(f'«{FIELD_TITLES.get(field, field)}»: нужно число, получено «{value}»')
    lo, hi = LIMITS[field]
    if not (lo <= num <= hi):
        raise StoreError(f'«{FIELD_TITLES.get(field, field)}»: значение {num:g} вне допустимых пределов '
                         f'({lo}–{hi})')
    return num


_LAYER_BOND = ('подслой', 'bond coat', 'bondcoat', 'bond-coat', 'связующ')
_LAYER_TOP = ('верхний слой', 'верхнего слоя', 'верхним слоем', 'top coat', 'topcoat', 'top-coat', 'top layer')
_POR_KINDS = (('открытая', ('открытая пористость', 'открытой пористост', 'open porosity', 'apparent porosity')),
              ('общая', ('общая пористость', 'общей пористост', 'total porosity')),
              ('закрытая', ('закрытая пористость', 'закрытой пористост', 'closed porosity')))


def guess_layer_and_porosity(*texts) -> Dict[str, str]:
    """Слой и вид пористости по словам в тексте статьи. Если слова нет или они противоречат друг другу,
    ставится «не указано» (не угадывается, приложения В и Г)."""
    low = ' '.join(str(t or '') for t in texts).lower()
    bond = any(w in low for w in _LAYER_BOND)
    top = any(w in low for w in _LAYER_TOP)
    layer = 'подслой' if bond and not top else 'верхний слой' if top and not bond else 'не указано'
    kinds = [name for name, words in _POR_KINDS if any(w in low for w in words)]
    return {'layer': layer, 'porosity_kind': kinds[0] if len(kinds) == 1 else 'не указано'}


def fill_layer_and_porosity(conn, regime_id: int) -> None:
    """Заполнить слой и вид пористости новой записи режима (если ещё пусто)."""
    ensure_regime_columns(conn)
    row = conn.execute("SELECT context, coating_material, other_properties, layer, porosity_kind "
                       "FROM spray_regimes WHERE regime_id = ?", (regime_id,)).fetchone()
    if row is None:
        return
    g = guess_layer_and_porosity(row[0], row[1], row[2])
    conn.execute("UPDATE spray_regimes SET layer = COALESCE(NULLIF(layer, ''), ?), "
                 "porosity_kind = COALESCE(NULLIF(porosity_kind, ''), ?) WHERE regime_id = ?",
                 (g['layer'], g['porosity_kind'], regime_id))
    conn.commit()


def _clean_fields(data: Dict) -> Dict:
    out = {}
    for f in EDITABLE_FIELDS:
        if f not in data:
            continue
        out[f] = parse_number(data[f], f) if f in NUMERIC_FIELDS else str(data[f] or '').strip()
    for f, allowed in (('layer', LAYER_VALUES), ('porosity_kind', POROSITY_KINDS)):
        v = out.get(f)
        if v:
            low = v.lower().strip()
            if low in ('верхний', 'покрытие', 'top', 'top coat'):
                low = 'верхний слой'
            if low in ('bond coat', 'связующий слой', 'подслой'):
                low = 'подслой'
            if low not in allowed:
                raise StoreError(f'«{FIELD_TITLES[f]}»: допустимо {", ".join(allowed)}')
            out[f] = low
    return out


# ---------------- подпись режима (защита от перезаписи при повторной обработке статьи) ----------------

SOURCE_LABEL_FIELDS = {'method': 'method_raw', 'coating_material': 'coating_raw',
                       'substrate_material': 'substrate_raw'}
SIG_FIELDS = ('method', 'coating_material', 'substrate_material', 'distance_mm', 'temperature_c', 'feed_rate', 'porosity_percent', 'hardness', 'bond_strength')


def _sig_value(v):
    if v is None or v == '':
        return ''
    if isinstance(v, (int, float)):
        return f'{float(v):g}'
    return str(v).strip()


def signature(row: Dict) -> str:
    """Подпись режима по данным из статьи: документ, страница, числа и параметры. Для исправленных
    полей берётся исходное значение, поэтому подпись не меняется после правки."""
    try:
        original = json.loads(row.get('original_json') or '{}')
    except (TypeError, ValueError):
        original = {}
    vals = [row.get('doc_id'), _sig_value(row.get('source_page'))]
    for f in SIG_FIELDS:
        raw = row.get(SOURCE_LABEL_FIELDS.get(f)) or row.get(f)
        vals.append(_sig_value(original[f] if f in original else raw))
    params = original['parameters'] if 'parameters' in original else row.get('parameters_json')
    if isinstance(params, str):
        try:
            params = json.loads(params or '{}')
        except ValueError:
            params = {}
    vals.append(json.dumps(params or {}, sort_keys=True, ensure_ascii=False))
    return hashlib.sha1(json.dumps(vals, ensure_ascii=False).encode('utf-8')).hexdigest()


def is_protected_duplicate(conn, doc_id: str, new_row: Dict) -> bool:
    """True, если среди исправленных / проверенных / отклонённых режимов документа уже есть этот же
    режим из статьи: при повторной обработке статьи он не добавляется второй раз."""
    import sqlite3
    ensure_regime_columns(conn)
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    rows = cur.execute("SELECT * FROM spray_regimes WHERE doc_id = ? AND "
                       "(edited_at IS NOT NULL OR COALESCE(verified,0) = 1 OR COALESCE(rejected,0) = 1 OR EXISTS "
                       "(SELECT 1 FROM regime_source_links WHERE left_id=regime_id OR right_id=regime_id))",
                       (doc_id,)).fetchall()
    if not rows:
        return False
    target = signature(dict(new_row, doc_id=doc_id))
    return any(signature(dict(r)) == target for r in rows)


def delete_unprotected_for_document(conn, doc_id: str) -> int:
    """Удалить режимы документа перед повторной обработкой, кроме исправленных, проверенных и отклонённых."""
    ensure_regime_columns(conn)
    cur = conn.execute("DELETE FROM spray_regimes WHERE doc_id = ? AND edited_at IS NULL AND "
                       "COALESCE(verified,0) = 0 AND COALESCE(rejected,0) = 0 AND NOT EXISTS "
                       "(SELECT 1 FROM regime_source_links WHERE left_id=regime_id OR right_id=regime_id)", (doc_id,))
    conn.commit()
    return cur.rowcount


# ---------------- представление строки ----------------

def _loads(text, default):
    try:
        value = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return value if value is not None else default


def _param_view(d: Dict) -> List[Dict]:
    """Параметры режима: ключ, исходная запись, значение и единицы в основных единицах, замечания."""
    raw = _loads(d.get('parameters_json'), {})
    norm = _loads(d.get('params_norm_json'), {})
    by_orig = {}
    for key, rec in norm.items():
        by_orig[rec.get('orig_key', key)] = rec
    out = []
    for key, value in raw.items():
        rec = by_orig.get(key) or norm.get(key) or {}
        out.append({
            'key': key, 'raw': value,
            'value': rec.get('value'), 'unit': rec.get('unit') or '',
            'norm_key': rec.get('key') or key,
            'issues': [i.get('reason') if isinstance(i, dict) else str(i) for i in rec.get('issues') or []],
        })
    return out


def _state(d: Dict, reasons: List[str]) -> str:
    if d.get('rejected'):
        return 'rejected'
    if d.get('verified'):
        return 'verified'
    return 'review' if reasons else 'unverified'


def _reasons(d: Dict) -> List[str]:
    from .regime_review import review_reasons, is_other_method
    if is_other_method(d):
        return []
    return review_reasons(d)


def _row_to_dict(row, titles: Dict[str, str], full: bool = False) -> Dict:
    d = dict(row)
    original = _loads(d.get('original_json'), {})
    reasons = _reasons(d)
    if d.get('source_kind') != 'own':
        from .regime_extractor import primary_parameters
        normalized = primary_parameters(_loads(d.get('params_norm_json'), {}))
        for field in normalized:
            if field not in original:
                d[field] = normalized[field]
    out = {
        'regime_id': d['regime_id'],
        'method': d.get('method') or '',
        'substrate_material': d.get('substrate_material') or '',
        'coating_material': d.get('coating_material') or '',
        'distance_mm': d.get('distance_mm'),
        'temperature_c': d.get('temperature_c'),
        'feed_rate': d.get('feed_rate'),
        'porosity_percent': d.get('porosity_percent'),
        'bond_strength': d.get('bond_strength') or '',
        'hardness': d.get('hardness') or '',
        'other_properties': d.get('other_properties') or '',
        'meas_method': d.get('meas_method') or '',
        'meas_date': d.get('meas_date') or '',
        'layer': d.get('layer') or 'не указано',
        'porosity_kind': d.get('porosity_kind') or 'не указано',
        'source_note': d.get('source_note') or '',
        'doc_id': d.get('doc_id'),
        'doc_title': titles.get(d.get('doc_id'), ''),
        'source_page': d.get('source_page') or '',
        'source_kind': d.get('source_kind') or SOURCE_ARTICLE,
        'verified': bool(d.get('verified')),
        'rejected': bool(d.get('rejected')),
        'edited_at': d.get('edited_at') or '',
        'original': original,
        'state': _state(d, reasons),
        'reasons': reasons,
        'params': {p['norm_key']: {'value': p['value'], 'unit': p['unit']} for p in _param_view(d)
                   if p['value'] is not None},
    }
    out['state_text'] = STATE_TEXT[out['state']]
    if full:
        out['parameters'] = _param_view(d)
        out['context'] = d.get('context') or ''
    return out


def _titles(connection) -> Dict[str, str]:
    cur = connection.cursor()
    try:
        return {r[0]: (r[1] or '') for r in cur.execute("SELECT doc_id, title FROM documents")}
    except Exception:
        return {}


def list_regimes(db, query: str = '', source: str = '', status: str = '', method: str = '',
                 material: str = '', substrate: str = '', doc_id: str = '') -> List[Dict]:
    """Режимы с фильтрами.
    query - подстрока в методе/материалах/названии статьи; source - article|own;
    status - verified|unverified|review|rejected|edited; method, material, substrate - точное название
    (substrate='-' - основа не указана); doc_id - статья."""
    conn = db.connection
    ensure_regime_columns(conn)
    cur = conn.cursor()
    cur.execute("SELECT * FROM spray_regimes ORDER BY regime_id")
    titles = _titles(conn)
    rows = [_row_to_dict(r, titles) for r in cur.fetchall()]
    from .regime_sources import groups
    linked = groups(conn)
    q = (query or '').strip().lower()
    out = []
    for r in rows:
        if q:
            num = q.lstrip('№#').strip()
            by_id = num.isdigit() and int(num) == r['regime_id']
            in_text = q in ' '.join((r['method'], r['coating_material'], r['substrate_material'],
                                     r['doc_title'])).lower()
            if not (by_id or in_text):
                continue
        if source in (SOURCE_ARTICLE, SOURCE_OWN) and r['source_kind'] != source:
            continue
        if method and r['method'] != method:
            continue
        if material and r['coating_material'] != material:
            continue
        if substrate:
            if substrate == '-':
                if r['substrate_material']:
                    continue
            elif r['substrate_material'] != substrate:
                continue
        if doc_id and r['doc_id'] != doc_id:
            continue
        if status == 'edited':
            if not r['edited_at']:
                continue
        elif status in STATE_TEXT and r['state'] != status:
            continue
        out.append(r)
    visible = {}
    for row in out:
        members = linked.get(row['regime_id'], [row['regime_id']])
        row['observation_count'] = len(members)
        visible.setdefault(members[0], row)
    return list(visible.values())


def filter_options(db) -> Dict:
    """Значения для списков фильтров: методы, материалы, основы, статьи."""
    conn = db.connection
    ensure_regime_columns(conn)
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT method FROM spray_regimes WHERE method IS NOT NULL AND method != '' ORDER BY method")
    methods = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT DISTINCT coating_material FROM spray_regimes WHERE coating_material IS NOT NULL "
                "AND coating_material != '' ORDER BY coating_material")
    materials = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT DISTINCT substrate_material FROM spray_regimes WHERE substrate_material IS NOT NULL "
                "AND substrate_material != '' ORDER BY substrate_material")
    substrates = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT d.doc_id, COALESCE(NULLIF(d.title, ''), d.filename) FROM documents d "
                "WHERE d.doc_id IN (SELECT doc_id FROM spray_regimes) ORDER BY 2")
    docs = [{'doc_id': r[0], 'title': r[1]} for r in cur.fetchall()]
    counts: Dict[str, int] = {}
    for (raw,) in cur.execute("SELECT params_norm_json FROM spray_regimes WHERE params_norm_json IS NOT NULL").fetchall():
        for rec in _loads(raw, {}).values():
            key = rec.get('key')
            if key:
                counts[key] = counts.get(key, 0) + 1
    param_keys = [k for k, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:40]
    return {'methods': methods, 'materials': materials, 'substrates': substrates, 'documents': docs,
            'param_keys': param_keys}


def _get_row(conn, regime_id: int):
    cur = conn.cursor()
    cur.execute("SELECT * FROM spray_regimes WHERE regime_id = ?", (regime_id,))
    row = cur.fetchone()
    if row is None:
        raise StoreError('Режим не найден (возможно, уже удалён)')
    return row


def get_edits(conn, regime_id: int) -> List[Dict]:
    ensure_regime_columns(conn)
    cur = conn.execute("SELECT field, old_value, new_value, edited_at, action FROM regime_edits "
                       "WHERE regime_id = ? ORDER BY edit_id", (regime_id,))
    return [{'field': f, 'title': FIELD_TITLES.get(f, f), 'old': o, 'new': n, 'at': t, 'action': a or 'edit'}
            for f, o, n, t, a in cur.fetchall()]


def get_regime_card(db, regime_id: int) -> Dict:
    """Карточка режима: все значения, параметры в основных единицах, откуда взят, история исправлений."""
    conn = db.connection
    ensure_regime_columns(conn)
    from .regime_sources import candidates, groups

    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='spray_regimes'").fetchone():
        raise StoreError('Режим не найден')
    titles = _titles(conn)
    members = groups(conn).get(regime_id, [regime_id])

    from .model_builder import hardness_details

    def observation(rid):
        row = _row_to_dict(_get_row(conn, rid), titles, full=True)
        row['edits'] = get_edits(conn, rid)
        row['hardness_details'] = hardness_details(row['hardness'])
        return row

    item = observation(regime_id)
    item['observations'] = [observation(rid) for rid in members]
    rows = [dict(row) for row in conn.execute("SELECT * FROM spray_regimes ORDER BY regime_id")]
    by_id = {row['regime_id']: row for row in rows}
    matches = {}
    member_ids = set(members)
    unclassified = {tuple(pair) for pair in conn.execute(
        'SELECT left_id, right_id FROM regime_source_links WHERE same_experiment=-1'
    )}
    for left, right, complete in candidates(rows):
        if regime_id not in (left, right):
            continue
        other = right if left == regime_id else left
        if other not in member_ids or (left, right) in unclassified:
            matches[other] = (regime_id, complete)
    item['source_candidates'] = [
        {'regime_id': other, 'observation_id': target, 'complete': complete,
         'doc_title': titles.get(by_id[other]['doc_id'], ''), 'source_page': by_id[other]['source_page']}
        for other, (target, complete) in matches.items()
    ]
    return item


def link_sources(db, left_id: int, right_id: int, same_experiment: bool) -> None:
    from .regime_sources import candidates, compatible, groups

    conn = db.connection
    ensure_regime_columns(conn)
    left_id, right_id = sorted((left_id, right_id))
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = [dict(_get_row(conn, rid)) for rid in (left_id, right_id)]
        if not any(candidates(rows)):
            raise StoreError('У записей нет сопоставимых условий из разных статей')
        linked = groups(conn)
        left_members = linked.get(left_id, [left_id])
        right_members = linked.get(right_id, [right_id])
        observations = {rid: dict(_get_row(conn, rid)) for rid in set(left_members + right_members)}
        for a in left_members:
            for b in right_members:
                if not compatible(observations[a], observations[b]):
                    raise StoreError('Условия противоречат одному из наблюдений в карточке')
        conn.execute("INSERT INTO regime_source_links VALUES (?, ?, ?) "
                     "ON CONFLICT(left_id, right_id) DO UPDATE SET same_experiment=excluded.same_experiment",
                     (left_id, right_id, int(same_experiment)))
        experiments = groups(conn, same_experiment=True)
        for a, b in conn.execute("SELECT left_id, right_id FROM regime_source_links WHERE same_experiment=0"):
            if a in experiments and b in experiments[a]:
                raise StoreError('Связь противоречит уже указанному различию между экспериментами')


def _apply_reference(conn, regime_id: int, reset=()) -> None:
    """Привязать метод и материалы режима к справочникам (reference.py). Ошибка справочника не мешает правке."""
    try:
        from . import reference
        reference.ensure_reference_tables(conn)
        reference.seed(conn)
        raw_cols = {'method': 'method_raw', 'coating_material': 'coating_raw', 'substrate_material': 'substrate_raw'}
        for field in reset:
            if field in raw_cols:
                conn.execute(f'UPDATE spray_regimes SET {raw_cols[field]} = NULL WHERE regime_id = ?', (regime_id,))
        reference.apply_to_regime(conn, regime_id)
    except Exception as e:  # noqa: BLE001
        print(f'Справочники не применены к режиму {regime_id}: {e}')


def _normalize_params(params: Dict):
    """(params_norm_json, unit_issues_json) для словаря «ключ: значение с единицами»."""
    try:
        from . import units
        normalized = units.normalize_parameters(params)
        return (json.dumps(normalized['params'], ensure_ascii=False),
                json.dumps(normalized['issues'], ensure_ascii=False) if normalized['issues'] else None)
    except Exception as e:  # noqa: BLE001
        print(f'Единицы режима не приведены: {e}')
        return None, None


def _clean_parameters(data) -> Dict[str, str]:
    if not isinstance(data, dict):
        raise StoreError('Параметры нужно передать списком «ключ: значение»')
    out = {}
    for key, value in data.items():
        key = str(key or '').strip()
        value = str(value if value is not None else '').strip()
        if key and value:
            out[key] = value
    return out


def _conditions_in_base_units(normalized):
    conditions = {}
    for key, record in _loads(normalized, {}).items():
        if record.get('value') is None or record.get('issues'):
            conditions[key] = ('raw', record.get('raw'))
        else:
            conditions[key] = tuple(record.get(field) for field in (
                'kind', 'value', 'min', 'max', 'sd', 'unit', 'gas',
            ))
    return conditions


def update_regime(db, regime_id: int, data: Dict) -> Dict:
    """Исправить значения режима. Исходные значения сохраняются один раз, каждая правка пишется в
    историю (regime_edits). data['parameters'] - полный список параметров «ключ: значение»."""
    conn = db.connection
    ensure_regime_columns(conn)
    row = _get_row(conn, regime_id)
    new = _clean_fields(data)
    stored_params = _loads(row['parameters_json'], {})
    new_params = _clean_parameters(data['parameters']) if 'parameters' in data else None
    if new_params is None and LEGACY_PARAM_KEYS.keys() & new.keys():
        new_params = dict(stored_params)
    if new_params is not None:
        from .units import normalize_value
        for field, (canonical, unit) in LEGACY_PARAM_KEYS.items():
            aliases = [key for key, raw in new_params.items() if normalize_value(key, raw)['key'] == canonical]
            # An explicitly edited parameter takes precedence over an unchanged legacy form field.
            if aliases and any(new_params[key] != stored_params.get(key) for key in aliases):
                normalized = normalize_value(aliases[0], new_params[aliases[0]])
                new[field] = normalized['value'] if not normalized['issues'] else None
            elif field in new and (new[field] != row[field] or not aliases):
                for key in aliases:
                    del new_params[key]
                if new[field] is not None:
                    new_params[aliases[0] if aliases else canonical] = f'{new[field]:g} {unit}'
            elif not aliases and any(normalize_value(k, v)['key'] == canonical for k, v in stored_params.items()):
                new[field] = None
    if not new and new_params is None:
        raise StoreError('Нет полей для изменения')

    cur_row = dict(row)
    original = _loads(cur_row.get('original_json'), {})
    changed = {}
    for field, value in new.items():
        old = cur_row.get(field)
        same = (old in (None, '') and value in (None, '')) or old == value
        if same:
            continue
        original.setdefault(field, cur_row.get(SOURCE_LABEL_FIELDS.get(field)) or old)
        changed[field] = value

    params_changes = []
    params_update = {}
    if new_params is not None:
        old_params = _loads(cur_row.get('parameters_json'), {})
        for key in sorted(set(old_params) | set(new_params)):
            if old_params.get(key) != new_params.get(key):
                params_changes.append((key, old_params.get(key), new_params.get(key)))
        if params_changes:
            original.setdefault('parameters', old_params)
            norm_json, issues_json = _normalize_params(new_params)
            params_update = {'parameters_json': json.dumps(new_params, ensure_ascii=False),
                             'params_norm_json': norm_json, 'unit_issues': issues_json}

    if not changed and not params_changes:
        return _row_to_dict(row, _titles(conn))

    all_changes = dict(changed, **params_update)
    sets = ', '.join(f'{f} = ?' for f in all_changes)
    params = list(all_changes.values()) + [json.dumps(original, ensure_ascii=False), _now(), regime_id]
    conn.execute(f"UPDATE spray_regimes SET {sets}, original_json = ?, edited_at = ? WHERE regime_id = ?", params)
    condition_fields = {'method', 'coating_material', 'substrate_material', 'layer',
                        'distance_mm', 'temperature_c', 'feed_rate'}
    conditions_changed = bool(params_changes) and (
        _conditions_in_base_units(_normalize_params(old_params)[0]) !=
        _conditions_in_base_units(params_update['params_norm_json'])
    )
    from .regime_extractor import primary_parameters
    prior_legacy = primary_parameters(_loads(cur_row.get('params_norm_json'), {}))
    meaningful_fields = {field for field in condition_fields.intersection(changed)
                         if (cur_row[field] if field in original and cur_row[field] is not None
                             else prior_legacy.get(field, cur_row[field])) != changed[field]}
    if meaningful_fields or conditions_changed:
        conn.execute(_RECONNECT_SOURCES.format(rid=':rid'), {'rid': regime_id})
        conn.execute(_REMOVE_SOURCE_LINKS.format(rid=':rid'), {'rid': regime_id})
    for field, value in changed.items():
        _log_edit(conn, regime_id, field, cur_row.get(field), value)
    for key, old, newv in params_changes:
        _log_edit(conn, regime_id, f'параметр «{key}»', old, newv)
    conn.commit()
    _apply_reference(conn, regime_id, reset=tuple(changed))
    return _row_to_dict(_get_row(conn, regime_id), _titles(conn))


def _status_label(row):
    if row['rejected']:
        return 'отклонён'
    return 'проверен' if row['verified'] else 'не проверен'


def set_verified(db, regime_id: int, verified: bool) -> Dict:
    """«Проверено» (и «Принять» во вкладке проверки): режим участвует в моделях со статусом «проверен»."""
    conn = db.connection
    ensure_regime_columns(conn)
    row = _get_row(conn, regime_id)
    if verified:
        conn.execute("UPDATE spray_regimes SET verified = 1, rejected = 0 WHERE regime_id = ?", (regime_id,))
    else:
        conn.execute("UPDATE spray_regimes SET verified = 0 WHERE regime_id = ?", (regime_id,))
    if bool(row['verified']) != bool(verified) or (verified and row['rejected']):
        _log_edit(conn, regime_id, 'состояние', _status_label(row),
                  'проверен' if verified else 'не проверен', action='state')
    conn.commit()
    return _row_to_dict(_get_row(conn, regime_id), _titles(conn))


def set_rejected(db, regime_id: int, rejected: bool = True) -> Dict:
    """«Отклонить»: режим хранится, но в моделях не используется и после повторной обработки статьи
    не появляется снова."""
    conn = db.connection
    ensure_regime_columns(conn)
    row = _get_row(conn, regime_id)
    if rejected:
        conn.execute("UPDATE spray_regimes SET rejected = 1, verified = 0 WHERE regime_id = ?", (regime_id,))
    else:
        conn.execute("UPDATE spray_regimes SET rejected = 0 WHERE regime_id = ?", (regime_id,))
    if bool(row['rejected']) != bool(rejected):
        _log_edit(conn, regime_id, 'состояние', _status_label(row),
                  'отклонён' if rejected else 'не проверен', action='state')
    conn.commit()
    return _row_to_dict(_get_row(conn, regime_id), _titles(conn))


def delete_regime(db, regime_id: int) -> None:
    conn = db.connection
    ensure_regime_columns(conn)
    _get_row(conn, regime_id)
    conn.execute("DELETE FROM spray_regimes WHERE regime_id = ?", (regime_id,))
    conn.execute("DELETE FROM regime_edits WHERE regime_id = ?", (regime_id,))
    conn.commit()


# ---------------- вкладка «Проверить вручную» ----------------

REASON_KINDS = {'values': 'подозрительные значения', 'units': 'единицы не распознаны',
                'new_ref': 'новый материал или метод'}


def _reason_kind(reason: str, units_set, ref_set) -> str:
    if reason in ref_set:
        return 'new_ref'
    if reason in units_set:
        return 'units'
    return 'values'


def review_items(db, kind: str = '') -> List[Dict]:
    """Записи, требующие проверки: ещё не проверены и не отклонены. У каждой - причины, разбитые по видам."""
    from .regime_review import review_reasons, is_other_method
    from .regime_sources import candidates, groups
    conn = db.connection
    ensure_regime_columns(conn)
    linked = groups(conn)
    possible = set()
    for left, right, _ in candidates([dict(row) for row in conn.execute('SELECT * FROM spray_regimes')]):
        if right not in linked.get(left, []):
            possible.update((left, right))
    titles = _titles(conn)
    items = []
    cur = conn.cursor()
    cur.execute("SELECT * FROM spray_regimes WHERE COALESCE(verified,0) = 0 AND COALESCE(rejected,0) = 0 "
                "ORDER BY regime_id")
    for row in cur.fetchall():
        d = dict(row)
        if is_other_method(d):
            continue
        reasons = review_reasons(d)
        if d['regime_id'] in possible:
            reasons.append('есть похожий режим из другой статьи: сравните источники в карточке')
        if not reasons:
            continue
        ref_set = set(_loads(d.get('ref_issues'), []))
        units_set = {f"{i.get('key')}: {i.get('reason')}" for i in _loads(d.get('unit_issues'), [])
                     if isinstance(i, dict)}
        parts = [{'text': r, 'kind': _reason_kind(r, units_set, ref_set)} for r in reasons]
        kinds = sorted({p['kind'] for p in parts})
        if kind and kind not in kinds:
            continue
        items.append({
            'regime_id': d['regime_id'], 'doc_id': d.get('doc_id'),
            'doc_title': titles.get(d.get('doc_id'), ''),
            'method': d.get('method') or '', 'coating_material': d.get('coating_material') or '',
            'substrate_material': d.get('substrate_material') or '',
            'porosity_percent': d.get('porosity_percent'),
            'source_page': d.get('source_page') or '', 'source_kind': d.get('source_kind') or SOURCE_ARTICLE,
            'reasons': parts, 'kinds': kinds,
        })
    items.sort(key=lambda x: -len(x['reasons']))
    return items


def review_count(db) -> int:
    return len(review_items(db))


def resolve_reference(db, regime_id: int, field: str, action: str, target_id: Optional[int] = None) -> Dict:
    """Новый материал или метод: «Добавить как новый» (add) или «Связать с существующим» (link, target_id)."""
    from . import reference
    conn = db.connection
    ensure_regime_columns(conn)
    reference.ensure_reference_tables(conn)
    row = _get_row(conn, regime_id)
    table = {'method': reference.METHODS, 'coating_material': reference.MATERIALS,
             'substrate_material': reference.MATERIALS}.get(field)
    if table is None:
        raise StoreError('Можно связать только метод или материал')
    raw_col = {'method': 'method_raw', 'coating_material': 'coating_raw',
               'substrate_material': 'substrate_raw'}[field]
    raw = row[raw_col] or row[field]
    if not raw:
        raise StoreError('У режима это поле не заполнено')
    try:
        existing = reference._load_index(conn, table).get(reference.key_of(raw))
        if action == 'add':
            if existing is not None and not existing.get('confirmed'):
                # запись уже создана автоматически как «не подтверждено»: подтверждаем её
                idc = 'method_id' if table == reference.METHODS else 'material_id'
                conn.execute(f"UPDATE {table} SET confirmed = 1, note = '' WHERE {idc} = ?", (existing['id'],))
                conn.commit()
            else:
                reference.add_as_new(conn, table, raw)
        elif action == 'link':
            if not target_id:
                raise StoreError('Выберите запись справочника')
            if existing is not None and not existing.get('confirmed') and existing['id'] != int(target_id):
                # автоматически созданная запись сливается с выбранной (название становится синонимом)
                reference.merge(conn, table, existing['id'], int(target_id))
            else:
                reference.link_as_synonym(conn, table, raw, int(target_id))
        else:
            raise StoreError('Неизвестное действие')
    except StoreError:
        raise
    except Exception as e:  # noqa: BLE001
        raise StoreError(str(e))
    # то же написание могло встретиться в других режимах: привязываем все
    ids = [r[0] for r in conn.execute(f"SELECT regime_id FROM spray_regimes WHERE {raw_col} = ? OR {field} = ?",
                                      (raw, raw))]
    for rid in ids:
        reference.apply_to_regime(conn, rid)
    return {'updated': len(ids)}


def reference_choices(db, field: str) -> List[Dict]:
    from . import reference
    conn = db.connection
    reference.ensure_reference_tables(conn)
    reference.seed(conn)
    table = reference.METHODS if field == 'method' else reference.MATERIALS
    idc = 'method_id' if table == reference.METHODS else 'material_id'
    return [{'id': r[0], 'name': r[1]} for r in conn.execute(f'SELECT {idc}, name FROM {table} ORDER BY name')]


# ---------------- собственные эксперименты ----------------

def _reference_name(conn, table: str, raw) -> Optional[str]:
    """Название из справочника или None, если написание не найдено (без автоматического добавления)."""
    from . import reference
    reference.ensure_reference_tables(conn)
    reference.seed(conn)
    res = reference.resolve(conn, table, raw, auto_add=False)
    return res['name'] if res['status'] == 'matched' else None


def add_own_regime(db, data: Dict, strict: bool = False, import_key=None) -> Dict:
    """Добавить собственный эксперимент (помечается «собственный эксперимент» и «проверено»).

    data: поля таблицы (метод, материалы, дистанция, температура, расход, пористость, твёрдость, прочность,
    комментарий), meas_method, meas_date, source_note (автор или файл) и parameters - словарь
    «ключ: значение с единицами». strict=True: метод и материал покрытия должны быть в справочнике,
    единицы параметров должны быть распознаны."""
    conn = db.connection
    if import_key is None:
        ensure_regime_columns(conn)
    values = _clean_fields(data)
    for field in ('hardness', 'bond_strength'):
        measurement = values.get(field)
        if not measurement:
            continue
        if re.search(r'(?:^|[(:=±]|(?<=[A-Za-zА-Яа-я])\s+)[-−]\s*\d', measurement.strip()):
            raise StoreError(f'«{FIELD_TITLES[field]}»: отрицательное измерение')
        if import_key is not None:
            from .model_builder import property_value
            if property_value(values, field) is None:
                raise StoreError(f'«{FIELD_TITLES[field]}»: требуется конечное неотрицательное '
                                 f'измерение с единицей; получено «{measurement}»')
        def ordinary_number(match):
            number = Decimal(match.group().replace(',', '.'))
            if not number.is_zero() and abs(number.adjusted()) > 308:
                raise StoreError(f'«{FIELD_TITLES[field]}»: число вне диапазона')
            return '0' if number.is_zero() else format(number, 'f')
        values[field] = re.sub(r'(?<![\w.,])\d+(?:[.,]\d+)?[eE][+-]?\d+', ordinary_number, measurement)
    if not values.get('method') and not values.get('coating_material'):
        raise StoreError('Укажите хотя бы метод напыления или материал покрытия')
    if all(values.get(f) in (None, '') for f in ('porosity_percent', 'hardness', 'bond_strength')):
        raise StoreError('Укажите хотя бы один результат: пористость, твёрдость или прочность сцепления')

    if strict:
        from . import reference
        for field, table, title in (('method', reference.METHODS, 'метод'),
                                    ('coating_material', reference.MATERIALS, 'материал покрытия')):
            if not values.get(field):
                raise StoreError(f'Укажите {title}')
            name = _reference_name(conn, table, values[field])
            if name is None:
                raise StoreError(f'{title} «{values[field]}» не найден в справочнике: выберите из списка '
                                 f'или добавьте его в справочник')
            values[field] = name

    params = _clean_parameters(data.get('parameters') or {})
    for field, (key, unit) in LEGACY_PARAM_KEYS.items():
        if values.get(field) is not None and not any(k.lower() == key.lower() for k in params):
            params[key] = f'{values[field]:g} {unit}'
    norm_json, issues_json = _normalize_params(params) if params else (None, None)
    if strict and issues_json:
        reasons = '; '.join(f"{i.get('key')}: {i.get('reason')}" for i in json.loads(issues_json))
        raise StoreError(f'параметры не приняты: {reasons}')

    cols = ['doc_id', 'source_kind', 'verified', 'parameters_json', 'params_norm_json', 'unit_issues'] + list(values)
    sql_params = [OWN_DOC_ID, SOURCE_OWN, 1, json.dumps(params, ensure_ascii=False), norm_json, issues_json] \
        + list(values.values())
    cur = conn.cursor()
    cur.execute(f"INSERT INTO spray_regimes ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                sql_params)
    if import_key:
        conn.execute('INSERT INTO own_excel_imports (file_hash, row_number, regime_id) VALUES (?, ?, ?)',
                     (*import_key, cur.lastrowid))
    conn.commit()
    _apply_reference(conn, cur.lastrowid)
    return _row_to_dict(_get_row(conn, cur.lastrowid), _titles(conn))


# ---------------- Режим расчёта: все / проверенные / свои ----------------

def filter_regimes(regimes: List[Dict], mode: str) -> List[Dict]:
    """Отклонённые режимы не используются ни в одном режиме расчёта."""
    regimes = [r for r in regimes if not r.get('rejected')]
    if mode == 'verified':
        return [r for r in regimes if r.get('verified') or r.get('source_kind') == SOURCE_OWN]
    if mode == 'own':
        return [r for r in regimes if r.get('source_kind') == SOURCE_OWN]
    return list(regimes)


class RegimeView:
    """Обёртка над DatabaseManager: get_all_regimes() возвращает только выбранные режимы."""

    def __init__(self, db, mode: str = 'all'):
        self._db = db
        self.mode = mode if mode in MODES else 'all'

    def get_all_regimes(self) -> List[Dict]:
        return filter_regimes(self._db.get_all_regimes(), self.mode)

    def __getattr__(self, name):
        return getattr(self._db, name)


# ---------------- Excel ----------------

IMPORT_COLUMNS = [
    ('method', 'Метод напыления'),
    ('substrate_material', 'Материал основы'),
    ('coating_material', 'Материал покрытия'),
    ('distance_mm', 'Дистанция, мм'),
    ('temperature_c', 'Температура, °C'),
    ('feed_rate', 'Расход порошка'),
    ('porosity_percent', 'Пористость, %'),
    ('hardness', 'Твёрдость'),
    ('bond_strength', 'Прочность сцепления'),
    ('other_properties', 'Комментарий'),
]
META_COLUMNS = [
    ('meas_method', 'Метод измерения'),
    ('meas_date', 'Дата'),
    ('layer', 'Слой'),
    ('porosity_kind', 'Вид пористости'),
]
# Столбцы шаблона для параметров: «Ключ, единицы» (можно дописать свои такого же вида)
TEMPLATE_PARAM_COLUMNS = [
    ('Ток дуги', 'А'), ('Напряжение дуги', 'В'), ('Давление газа', 'МПа'),
    ('Расход первичного газа', 'л/мин'), ('Размер частиц порошка', 'мкм'),
    ('Скорость частиц', 'м/с'), ('Мощность', 'кВт'), ('Температура подложки', '°C'),
]


def _openpyxl():
    try:
        import openpyxl
        return openpyxl
    except ImportError:
        raise StoreError('Для работы с Excel нужен пакет openpyxl (pip install openpyxl)')


def build_template() -> bytes:
    openpyxl = _openpyxl()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Эксперименты'
    header = [title for _, title in IMPORT_COLUMNS] + [t for _, t in META_COLUMNS] + \
        [f'{k}, {u}' for k, u in TEMPLATE_PARAM_COLUMNS]
    ws.append(header)
    for i, title in enumerate(header, 1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = max(16, len(title) + 4)
    note = wb.create_sheet('Как заполнять')
    for line in ['Каждая строка - один эксперимент. Метод и материал покрытия должны быть из справочника.',
                 'Нужен хотя бы один результат: пористость, твёрдость или прочность сцепления.',
                 'Параметры - столбцы вида «Ключ, единицы» (например, «Ток дуги, А»). Можно добавить свои столбцы '
                 'такого же вида: единицы должны быть распознаваемыми.',
                 'Строки с ошибками не загружаются: в ответе будет указана строка и причина.']:
        note.append([line])
    note.column_dimensions['A'].width = 120
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def import_own_from_excel(db, content: bytes, source_name: str = '') -> Dict:
    """Загрузить собственные эксперименты из Excel по шаблону. Каждая строка проверяется (метод и материал
    есть в справочнике, числа, единицы распознаны, значения правдоподобны). Строки с ошибками
    не загружаются и перечисляются в ответе с причиной; корректные добавляются."""
    openpyxl = _openpyxl()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        formulas = openpyxl.load_workbook(io.BytesIO(content)).worksheets[0]
    except Exception:
        raise StoreError('Не удалось открыть файл. Нужен Excel (.xlsx) по шаблону')
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise StoreError('В файле нет данных')
    header = [str(c or '').strip() for c in rows[0]]
    from collections import Counter
    from .units import normalize_value
    index = {}
    for field, title in IMPORT_COLUMNS + META_COLUMNS:
        if title in header:
            index[field] = header.index(title)
    known_titles = {t for _, t in IMPORT_COLUMNS + META_COLUMNS}
    param_cols = []                       # (индекс, ключ, единицы)
    for i, h in enumerate(header):
        if h and h not in known_titles and ',' in h:
            key, unit = h.rsplit(',', 1)
            if key.strip():
                param_cols.append((i, key.strip(), unit.strip()))
    if not index:
        raise StoreError('Не найдены столбцы шаблона. Скачайте шаблон и заполните его')

    recognized = [title for title in header if title in known_titles]
    recognized.extend(normalize_value(key, f'1 {unit}')['key'] for _, key, unit in param_cols)
    duplicates = [name for name, count in Counter(recognized).items() if count > 1]
    if duplicates:
        raise StoreError('Повторяющиеся столбцы: ' + ', '.join(duplicates))

    conn = db.connection
    ensure_regime_columns(conn)
    conn.execute('CREATE TABLE IF NOT EXISTS own_excel_imports ('
                 'file_hash TEXT, row_number INTEGER, regime_id INTEGER, PRIMARY KEY (file_hash, row_number))')
    fingerprint = hashlib.sha256(content).hexdigest()
    added, errors, skipped = 0, [], 0
    tracked_columns = set(index.values()) | {i for i, _, _ in param_cols}
    for n, row in enumerate(rows[1:], start=2):
        uncached = [header[i] for i in sorted(tracked_columns)
                    if (i >= len(row) or row[i] is None) and formulas.cell(n, i + 1).data_type == 'f']
        if uncached:
            errors.append(f'Строка {n}: нет вычисленного значения формулы в столбце «{uncached[0]}»')
            continue
        if not any(c not in (None, '') for c in row):
            continue
        data = {f: ('' if row[i] is None else row[i]) for f, i in index.items() if i < len(row)}
        if str(data.get('other_properties', '')).strip().lower() == 'пример, удалите строку':
            errors.append(f'Строка {n}: удалите пометку «пример, удалите строку» из комментария перед импортом')
            continue
        if isinstance(data.get('meas_date'), datetime):
            data['meas_date'] = data['meas_date'].strftime('%Y-%m-%d')
        params = {}
        bad_cell = None
        for i, key, unit in param_cols:
            cell = row[i] if i < len(row) else None
            if cell in (None, ''):
                continue
            if not isinstance(cell, (int, float)):
                try:
                    cell = float(str(cell).strip().replace(',', '.'))
                except ValueError:
                    bad_cell = f'столбец «{key}, {unit}»: нужно число, получено «{cell}»'
                    break
            if isinstance(cell, bool) or not math.isfinite(cell):
                bad_cell = f'столбец «{key}, {unit}»: нужно конечное число'
                break
            params[key] = f'{cell} {unit}'.strip()
        data['parameters'] = params
        data['source_note'] = (source_name or 'загрузка из Excel') + f', строка {n}'
        try:
            if bad_cell:
                raise StoreError(bad_cell)
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                previous = conn.execute('SELECT 1 FROM own_excel_imports i JOIN spray_regimes r '
                                        'ON r.regime_id=i.regime_id WHERE file_hash=? AND row_number=?',
                                        (fingerprint, n)).fetchone()
                if previous:
                    skipped += 1
                    continue
                conn.execute('DELETE FROM own_excel_imports WHERE file_hash=? AND row_number=?', (fingerprint, n))
                add_own_regime(db, data, strict=True, import_key=(fingerprint, n))
            added += 1
        except StoreError as e:
            errors.append(f'Строка {n}: {e}')
    result = {'added': added, 'errors': errors}
    if skipped:
        result['skipped'] = skipped
    return result


def export_to_excel(regimes: List[Dict], filters_text: str = '') -> bytes:
    openpyxl = _openpyxl()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Режимы'
    # столбцы параметров: те, что есть хотя бы у одного выгружаемого режима, сначала частые
    counts: Dict = {}
    for r in regimes:
        for key, rec in (r.get('params') or {}).items():
            k = (key, rec.get('unit') or '')
            counts[k] = counts.get(k, 0) + 1
    param_cols = [k for k, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:12]
    header = ['ID'] + [t for _, t in IMPORT_COLUMNS] + \
        [f'{k}, {u}' if u else k for k, u in param_cols] + ['Источник', 'Страница', 'Состояние']
    ws.append(header)
    for r in regimes:
        source = 'собственный эксперимент' if r['source_kind'] == SOURCE_OWN else (r['doc_title'] or 'статья')
        status = r.get('state_text') or ('проверен' if r['verified'] else 'не проверен')
        if r['edited_at']:
            status += ', исправлен'
        pvals = []
        for key, unit in param_cols:
            rec = (r.get('params') or {}).get(key)
            pvals.append(rec['value'] if rec and (rec.get('unit') or '') == unit else None)
        ws.append([r['regime_id']] + [r.get(f) for f, _ in IMPORT_COLUMNS] + pvals +
                  [source, r['source_page'], status])
    if filters_text:
        ws2 = wb.create_sheet('Фильтры')
        ws2.append(['Выгрузка с фильтрами: ' + filters_text])
        ws2.append([f'Строк: {len(regimes)}'])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
