# -*- coding: utf-8 -*-
"""
selection_store.py

История подборов режима (задача 1.6): каждый подбор сохраняется в таблицу selections, из истории его
можно открыть, посмотреть варианты и итоговый режим, повторно выгрузить в Word. У подбора хранится
«отпечаток данных» (режимы того же метода и материала с датой правки и значениями); если данные
изменились после подбора (исправлен режим, удалена статья, добавлен эксперимент), при открытии
выводится предупреждение и можно пересчитать.
"""

import hashlib
import json
from datetime import datetime
from typing import Dict, List, Optional


class SelectionError(ValueError):
    pass


def ensure_table(con) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS selections (
        selection_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, method TEXT, material TEXT,
        substrate TEXT, requirements_json TEXT, data_mode TEXT, allow_risky INTEGER DEFAULT 0,
        result_json TEXT, variant INTEGER, data_signature TEXT, advisor_dialog_json TEXT)""")
    if 'archived' not in {r[1] for r in con.execute('PRAGMA table_info(selections)')}:
        con.execute('ALTER TABLE selections ADD COLUMN archived INTEGER DEFAULT 0')
    con.commit()


def _archive_previous(con, sid, signature, result_json):
    columns = ('created_at, method, material, substrate, requirements_json, data_mode, allow_risky, '
               'result_json, variant, data_signature, advisor_dialog_json')
    con.execute(f'INSERT INTO selections ({columns}, archived) SELECT {columns}, 1 FROM selections '
                'WHERE selection_id = ? AND (data_signature IS NOT ? OR result_json IS NOT ?)',
                (sid, signature, result_json))


def data_signature(regimes: List[Dict], method: str, material: str, data_mode: str = 'all') -> str:
    """Отпечаток данных, от которых зависит подбор: режимы метода и материала и их значения."""
    rows = []
    for r in regimes:
        if (r.get('method') or '').strip() != method or (r.get('coating_material') or '').strip() != material:
            continue
        rows.append([r.get('regime_id'), r.get('params_norm_json'), r.get('porosity_percent'), r.get('hardness'),
                     r.get('bond_strength'), r.get('verified'), r.get('edited_at'),
                     r.get('related_regime_ids'), r.get('experiment_id')])
    rows.sort(key=lambda x: (x[0] is None, x[0]))
    return hashlib.sha256(json.dumps([data_mode, rows], ensure_ascii=False, sort_keys=True,
                                     default=str).encode('utf-8')).hexdigest()[:24]


def save(con, result: Dict, requirements: List[Dict], regimes: List[Dict], data_mode: str = 'all',
         allow_risky: bool = False, substrate: Optional[str] = None, variant: Optional[int] = None) -> int:
    ensure_table(con)
    if variant is None:
        feasible = [v for v in result.get('variants', []) if v['feasible']]
        variant = (feasible[0] if feasible else (result['variants'][0] if result.get('variants') else {'number': None}))['number']
    cur = con.cursor()
    req_json = json.dumps(requirements, ensure_ascii=False)
    now = datetime.now().isoformat(' ', timespec='microseconds')
    same = cur.execute("""SELECT selection_id, variant FROM selections WHERE archived = 0 AND method = ? AND material = ?
        AND IFNULL(substrate, '') = ? AND requirements_json = ? AND data_mode = ? AND allow_risky = ?
        ORDER BY selection_id DESC LIMIT 1""",
                       (result['method'], result['material'], substrate or '', req_json, data_mode,
                        1 if allow_risky else 0)).fetchone()
    if same:
        if any(v['number'] == same[1] for v in result.get('variants', [])):
            variant = same[1]
    if same:   # повторный подбор с теми же условиями обновляет запись, а не плодит дубли
        _ensure_dialog_column(con)
        result_json = json.dumps(result, ensure_ascii=False)
        signature = data_signature(regimes, result['method'], result['material'], data_mode)
        _archive_previous(con, same[0], signature, result_json)
        cur.execute('UPDATE selections SET created_at = ?, '
                    'advisor_dialog_json = CASE WHEN result_json = ? AND data_signature = ? '
                    'THEN advisor_dialog_json ELSE NULL END, result_json = ?, variant = ?, data_signature = ? '
                    'WHERE selection_id = ?',
                    (now, result_json, signature, result_json, variant, signature, same[0]))
        con.commit()
        return same[0]
    cur.execute("""INSERT INTO selections (created_at, method, material, substrate, requirements_json, data_mode,
        allow_risky, result_json, variant, data_signature) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (now, result['method'], result['material'], substrate,
                 req_json, data_mode, 1 if allow_risky else 0,
                 json.dumps(result, ensure_ascii=False), variant,
                 data_signature(regimes, result['method'], result['material'], data_mode)))
    con.commit()
    return cur.lastrowid


def _num(v) -> str:
    from .regime_selector import exact_limit_text
    return exact_limit_text(v) if isinstance(v, (int, float)) else str(v)


def _date_ru(t) -> str:
    """2026-10-30 14:28 -> 30.10.2026 14:28 (старые записи были в другом формате)."""
    try:
        return datetime.strptime(str(t)[:16], '%Y-%m-%d %H:%M').strftime('%d.%m.%Y %H:%M')
    except ValueError:
        return str(t)


def list_selections(con) -> List[Dict]:
    ensure_table(con)
    out = []
    for sid, created, method, material, req_json, feasible_variant in con.execute(
            'SELECT selection_id, created_at, method, material, requirements_json, variant FROM selections '
            "ORDER BY CASE WHEN substr(created_at,3,1)='.' THEN substr(created_at,7,4)||'-'||"
            "substr(created_at,4,2)||'-'||substr(created_at,1,2)||substr(created_at,11) ELSE created_at END DESC, "
            "archived ASC, selection_id DESC"):
        reqs = json.loads(req_json or '[]')
        out.append({'id': sid, 'created_at': _date_ru(created), 'method': method, 'material': material,
                    'requirements': reqs, 'summary': ', '.join(
                        f'{r.get("name") or r.get("field")} {"≤" if r.get("op") == "<=" else "≥"} {_num(r.get("value"))}'
                        for r in reqs)})
    return out


def get(con, selection_id: int, regimes: Optional[List[Dict]] = None) -> Dict:
    ensure_table(con)
    row = con.execute('SELECT created_at, method, material, substrate, requirements_json, data_mode, allow_risky, '
                      'result_json, variant, data_signature FROM selections WHERE selection_id = ?',
                      (selection_id,)).fetchone()
    if row is None:
        raise SelectionError('Подбор не найден (возможно, он удалён)')
    created, method, material, substrate, req_json, mode, risky, res_json, variant, signature = row
    out = {'id': selection_id, 'created_at': created, 'method': method, 'material': material,
           'substrate': substrate, 'requirements': json.loads(req_json or '[]'), 'data_mode': mode,
           'allow_risky': bool(risky), 'result': json.loads(res_json), 'variant': variant, 'stale': False}
    if regimes is not None:
        out['stale'] = data_signature(regimes, method, material, mode) != signature
        if out['stale']:
            out['stale_message'] = 'Данные изменились после подбора, результат может отличаться. Нажмите «Пересчитать».'
    return out


def set_variant(con, selection_id: int, variant: int) -> None:
    ensure_table(con)
    cur = con.execute('UPDATE selections SET variant = ? WHERE selection_id = ?', (variant, selection_id))
    if cur.rowcount == 0:
        raise SelectionError('Подбор не найден')
    con.commit()


def replace_result(con, selection_id: int, result: Dict, regimes: List[Dict]) -> None:
    """Сохранить пересчитанный результат (после «Пересчитать»)."""
    ensure_table(con)
    _ensure_dialog_column(con)
    row = con.execute('SELECT data_mode, variant, data_signature, result_json FROM selections WHERE selection_id = ?',
                      (selection_id,)).fetchone()
    if row is None:
        raise SelectionError('Подбор не найден')
    mode, variant, old_signature, old_result = row
    variants = result.get('variants', [])
    if not any(v['number'] == variant for v in variants):
        variant = next((v['number'] for v in variants if v['feasible']),
                       variants[0]['number'] if variants else None)
    signature = data_signature(regimes, result['method'], result['material'], mode)
    result_json = json.dumps(result, ensure_ascii=False)
    _archive_previous(con, selection_id, signature, result_json)
    con.execute('UPDATE selections SET created_at = ?, result_json = ?, variant = ?, data_signature = ?, '
                "advisor_dialog_json = CASE WHEN ? THEN NULL ELSE advisor_dialog_json END WHERE selection_id = ?",
                (datetime.now().isoformat(' ', timespec='microseconds'), result_json, variant, signature, (signature, result_json) != (old_signature, old_result), selection_id))
    con.commit()


def delete(con, selection_id: int) -> None:
    ensure_table(con)
    con.execute('DELETE FROM selections WHERE selection_id = ?', (selection_id,))
    con.commit()


def _ensure_dialog_column(con) -> None:
    cols = [r[1] for r in con.execute('PRAGMA table_info(selections)')]
    if 'advisor_dialog_json' not in cols:
        con.execute('ALTER TABLE selections ADD COLUMN advisor_dialog_json TEXT')
        con.commit()


def get_dialog(con, selection_id: int) -> List[Dict]:
    """Диалог с советником по этому подбору: [{'q', 'a', 'whatif'}]."""
    ensure_table(con)
    _ensure_dialog_column(con)
    row = con.execute('SELECT advisor_dialog_json FROM selections WHERE selection_id = ?', (selection_id,)).fetchone()
    if row is None:
        raise SelectionError('Подбор не найден')
    try:
        return json.loads(row[0] or '[]')
    except ValueError:
        return []


def append_dialog(con, selection_id: int, question: str, answer: str, whatif=None) -> None:
    dialog = get_dialog(con, selection_id)
    dialog.append({'q': question, 'a': answer, 'whatif': whatif, 'at': datetime.now().strftime('%d.%m.%Y %H:%M')})
    con.execute('UPDATE selections SET advisor_dialog_json = ? WHERE selection_id = ?',
                (json.dumps(dialog, ensure_ascii=False), selection_id))
    con.commit()
