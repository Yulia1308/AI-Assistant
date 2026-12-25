# -*- coding: utf-8 -*-
"""
Справочник материалов (этап 4.1 плана).

Основа - таблица materials (химические элементы и сплавы) и alloy_compositions (состав сплавов).
Они остаются как были, на них считается моделирование. Здесь добавлено:

* material_extra - вид материала (элемент / сплав / порошок / покрытие), фракция и производитель
  порошка, связь с общим справочником названий ассистента (ref_materials), примечание;
* material_values - значения свойств при разных температурах и свойства, которых нет в materials
  (модуль упругости, коэффициент Пуассона). У каждого значения: единицы, температура, условия,
  источник, отметка «проверено» и кто проверил;
* проверка состава (сумма долей 100 %), загрузка из Excel по шаблону.

Источник и отметка «проверено» для шести основных свойств хранятся в materials.props_meta
(material_provenance.py); для значений при температурах - в самой таблице material_values.
"""

import io
import json
import re
import weakref
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import select, text

from ..models.material import Material, ChemicalElement, AlloyComposition
from . import material_provenance as prov

KINDS = {'element': 'Элемент', 'alloy': 'Сплав', 'powder': 'Порошок', 'coating': 'Покрытие'}
KIND_BY_TITLE = {v.lower(): k for k, v in KINDS.items()}
TAB_KINDS = {'element': ('element',), 'alloy': ('alloy', 'powder'), 'coating': ('coating',)}

# свойство -> (название, единицы, нижняя граница, верхняя граница); диапазоны из приложения Д
PROPS = {
    'density': ('Плотность', 'кг/м³', 500, 23000),
    'thermal_conductivity': ('Теплопроводность', 'Вт/м·К', 0.01, 450),
    'heat_capacity': ('Теплоёмкость', 'Дж/кг·К', 100, 5000),
    'melting_point': ('Температура плавления', '°C', -40, 4000),
    'thermal_expansion_coef': ('КТР', '10⁻⁶/К', 0.1, 35),
    'hardness': ('Твёрдость', 'HV', 10, 3000),
    'elastic_modulus': ('Модуль упругости', 'ГПа', 1, 1000),
    'poisson': ('Коэффициент Пуассона', '', 0.0, 0.5),
}
BASE_FIELDS = tuple(prov.PROPERTY_FIELDS)            # хранятся в столбцах materials
EXTRA_FIELDS = ('elastic_modulus', 'poisson')        # только в material_values
TITLE_TO_PROP = {v[0].lower(): k for k, v in PROPS.items()}
SUM_TOLERANCE = 0.005                                 # состав: сумма 100 % с допуском ±0,5 % (приложение Д)
DEFAULT_COND = 'не указана (вероятно, комнатная)'   # условия, если в источнике температура не указана
MANUAL = prov.MANUAL_SOURCE

_READY = weakref.WeakSet()


class CatalogError(ValueError):
    """Понятная пользователю ошибка справочника материалов."""


def ensure_catalog_tables(engine) -> None:
    """Создать таблицы справочника, если их нет. Существующие данные не меняются."""
    with engine.begin() as conn:
        if not {r[1] for r in conn.execute(text('PRAGMA table_info(materials)'))}:
            return
        conn.execute(text("""CREATE TABLE IF NOT EXISTS material_extra (
            material_id INTEGER PRIMARY KEY, kind TEXT, fraction TEXT, manufacturer TEXT,
            ref_id INTEGER, note TEXT)"""))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS material_values (
            value_id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL, prop TEXT NOT NULL,
            value REAL NOT NULL, unit TEXT, temp_c REAL, condition TEXT, source TEXT, source_kind TEXT,
            doc_id TEXT, page TEXT, verified INTEGER NOT NULL DEFAULT 0, verified_by TEXT, verified_at TEXT,
            created_at TEXT)"""))
        conn.execute(text('CREATE INDEX IF NOT EXISTS ix_material_values_mp ON material_values(material_id, prop)'))
        conn.execute(text('DELETE FROM material_extra WHERE material_id NOT IN (SELECT material_id FROM materials)'))
        conn.execute(text('DELETE FROM material_values WHERE material_id NOT IN (SELECT material_id FROM materials)'))


def _ready(session) -> None:
    engine = session.get_bind()
    if engine not in _READY:
        ensure_catalog_tables(engine)
        _READY.add(engine)


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M')


def _num(v, what: str, allow_empty=False) -> Optional[float]:
    if v is None or str(v).strip() == '':
        if allow_empty:
            return None
        raise CatalogError(f'{what}: укажите число')
    try:
        return float(str(v).replace(',', '.').replace(' ', ''))
    except ValueError:
        raise CatalogError(f'{what}: «{v}» - не число')


# ---------------------------------------------------------------- источник значения

SOURCE_LABELS = {'article': 'Статья', 'gigachat': 'GigaChat', 'manual': 'Вручную', 'excel': 'Excel',
                 'experiment': 'Эксперимент', 'calc': 'Расчёт', 'other': 'Источник'}


def classify_source(text_: str, kind: str = '') -> Dict:
    """Вид источника по записи: статья (с названием и страницей), GigaChat, ввод вручную, Excel,
    собственный эксперимент, расчёт по составу. Значения от GigaChat помечаются «требует проверки»."""
    t = (text_ or '').strip()
    low = t.lower()
    if kind in ('article', 'gigachat', 'manual', 'excel', 'experiment'):
        cls = kind
    elif low.startswith('gigachat'):
        cls = 'gigachat'
    elif low.startswith('статья') or low.startswith('ответ ассистента по статьям'):
        cls = 'article'
    elif 'введено вручную' in low or low == 'вручную':
        cls = 'manual'
    elif low.startswith('excel'):
        cls = 'excel'
    elif 'эксперимент' in low:
        cls = 'experiment'
    elif 'рассчитано' in low:
        cls = 'calc'
    else:
        cls = 'other' if t else 'manual'
    detail = t or 'не указан'
    if cls == 'gigachat':
        detail = 'GigaChat, требует проверки'
    elif cls == 'manual' and not t:
        detail = prov.MANUAL_SOURCE
    return {'cls': cls, 'label': SOURCE_LABELS[cls], 'detail': detail, 'needs_check': cls == 'gigachat'}


# ---------------------------------------------------------------- состав

def check_composition(components: List[Dict]) -> float:
    """Проверка состава сплава. components: [{component_material_id, mass_fraction (0..1)}].
    Доли в сумме дают 100 %, компоненты не повторяются. Возвращает сумму в процентах."""
    if len(components or []) < 2:
        raise CatalogError('В составе должно быть минимум два компонента')
    seen = set()
    total = 0.0
    for c in components:
        cid = c.get('component_material_id')
        if cid in seen:
            raise CatalogError('Один и тот же компонент указан дважды')
        seen.add(cid)
        frac = float(c.get('mass_fraction') or 0)
        if frac <= 0:
            raise CatalogError('Доля компонента должна быть больше нуля')
        total += frac
    if abs(total - 1.0) > SUM_TOLERANCE:
        raise CatalogError(f'Сумма долей {total * 100:.2f} %, должна быть 100 %')
    return total * 100


def composition_of(session, alloy_id: int) -> List[Dict]:
    rows = session.execute(text(
        'SELECT c.component_material_id, m.name, c.mass_fraction FROM alloy_compositions c '
        'JOIN materials m ON m.material_id = c.component_material_id WHERE c.alloy_id = :a '
        'ORDER BY c.mass_fraction DESC'), {'a': alloy_id}).all()
    return [{'component_material_id': r[0], 'name': r[1], 'mass_fraction': r[2], 'percent': round(r[2] * 100, 4)}
            for r in rows]


# ---------------------------------------------------------------- вид и сведения о материале

def get_extra(session, material_id: int) -> Dict:
    _ready(session)
    row = session.execute(text('SELECT kind, fraction, manufacturer, ref_id, note FROM material_extra '
                               'WHERE material_id = :m'), {'m': material_id}).first()
    m = session.get(Material, material_id)
    default_kind = 'alloy' if (m is not None and m.is_alloy) else 'element'
    if row is None:
        return {'kind': default_kind, 'fraction': '', 'manufacturer': '', 'ref_id': None, 'note': ''}
    return {'kind': row[0] or default_kind, 'fraction': row[1] or '', 'manufacturer': row[2] or '',
            'ref_id': row[3], 'note': row[4] or ''}


def set_extra(session, material_id: int, data: Dict) -> Dict:
    _ready(session)
    m = session.get(Material, material_id)
    if m is None:
        raise CatalogError('Материал не найден')
    cur = get_extra(session, material_id)
    kind = data.get('kind', cur['kind'])
    if kind not in KINDS:
        raise CatalogError('Неизвестный вид материала')
    if kind == 'element' and m.is_alloy:
        raise CatalogError('Сплав не может быть элементом')
    if kind != 'element' and not m.is_alloy:
        raise CatalogError('Порошком, сплавом или покрытием можно сделать только материал с составом. '
                           'Создайте сплав из элементов.')
    ref_id = data.get('ref_id', cur['ref_id'])
    ref_id = int(ref_id) if str(ref_id or '').strip().isdigit() else None
    vals = {'m': material_id, 'k': kind, 'f': str(data.get('fraction', cur['fraction']) or '').strip()[:60],
            'p': str(data.get('manufacturer', cur['manufacturer']) or '').strip()[:120], 'r': ref_id,
            'n': str(data.get('note', cur['note']) or '').strip()[:500]}
    session.execute(text('DELETE FROM material_extra WHERE material_id = :m'), {'m': material_id})
    session.execute(text('INSERT INTO material_extra (material_id, kind, fraction, manufacturer, ref_id, note) '
                         'VALUES (:m, :k, :f, :p, :r, :n)'), vals)
    session.flush()
    return get_extra(session, material_id)


# ---------------------------------------------------------------- значения свойств

def _row_value(r) -> Dict:
    title, unit = PROPS.get(r[2], (r[2], ''))[:2]
    return {'value_id': r[0], 'material_id': r[1], 'prop': r[2], 'title': title, 'value': r[3],
            'unit': r[4] or unit, 'temp_c': r[5], 'condition': r[6] or '', 'source': r[7] or '',
            'source_kind': r[8] or '', 'doc_id': r[9] or '', 'page': r[10] or '', 'verified': bool(r[11]),
            'verified_by': r[12] or '', 'verified_at': r[13] or '', 'created_at': r[14] or '',
            'source_info': classify_source(r[7], r[8])}


_VALUE_COLS = ('value_id, material_id, prop, value, unit, temp_c, condition, source, source_kind, doc_id, page, '
               'verified, verified_by, verified_at, created_at')


def list_values(session, material_id: int) -> List[Dict]:
    _ready(session)
    rows = session.execute(text(f'SELECT {_VALUE_COLS} FROM material_values WHERE material_id = :m '
                                'ORDER BY prop, temp_c IS NULL, temp_c, value_id'), {'m': material_id}).all()
    return [_row_value(r) for r in rows]


def check_range(prop: str, value: float) -> None:
    title, unit, lo, hi = PROPS[prop]
    if not (lo <= value <= hi):
        raise CatalogError(f'{title}: {value:g} {unit} вне допустимого диапазона {lo:g}-{hi:g} {unit}'.strip())


def add_value(session, material_id: int, data: Dict) -> Dict:
    """Добавить значение свойства (при заданной температуре). Источник по умолчанию - «введено вручную»."""
    _ready(session)
    if session.get(Material, material_id) is None:
        raise CatalogError('Материал не найден')
    prop = data.get('prop')
    if prop not in PROPS:
        raise CatalogError('Выберите свойство')
    value = _num(data.get('value'), PROPS[prop][0])
    check_range(prop, value)
    temp = _num(data.get('temp_c'), 'Температура', allow_empty=True)
    if temp is not None and not (-273.15 <= temp <= 6000):
        raise CatalogError(f'Температура {temp:g} °C вне допустимого диапазона')
    cond = str(data.get('condition') or '').strip()
    if temp is None and not cond:
        cond = DEFAULT_COND
    source = str(data.get('source') or '').strip() or MANUAL
    kind = str(data.get('source_kind') or '').strip() or ('manual' if source == MANUAL else 'other')
    res = session.execute(text(
        'INSERT INTO material_values (material_id, prop, value, unit, temp_c, condition, source, source_kind, '
        'doc_id, page, verified, created_at) VALUES (:m, :p, :v, :u, :t, :c, :s, :k, :d, :pg, 0, :now)'),
        {'m': material_id, 'p': prop, 'v': value, 'u': PROPS[prop][1], 't': temp,
         'c': cond[:200], 's': source[:300], 'k': kind,
         'd': str(data.get('doc_id') or ''), 'pg': str(data.get('page') or ''), 'now': _now()})
    session.flush()
    row = session.execute(text(f'SELECT {_VALUE_COLS} FROM material_values WHERE value_id = :i'),
                          {'i': res.lastrowid}).first()
    return _row_value(row)


def delete_value(session, value_id: int) -> None:
    _ready(session)
    res = session.execute(text('DELETE FROM material_values WHERE value_id = :i'), {'i': value_id})
    if not res.rowcount:
        raise CatalogError('Значение не найдено')


def verify_value(session, value_id: int, verified: bool, by: str = '') -> None:
    _ready(session)
    res = session.execute(text('UPDATE material_values SET verified = :v, verified_by = :b, verified_at = :t '
                               'WHERE value_id = :i'),
                          {'v': 1 if verified else 0, 'b': (by or 'пользователь') if verified else '',
                           't': _now() if verified else '', 'i': value_id})
    if not res.rowcount:
        raise CatalogError('Значение не найдено')


# ---------------------------------------------------------------- связь с названиями ассистента

def ref_index(con) -> Dict:
    """Индекс общего справочника названий: упрощённое написание (название и синонимы) -> запись."""
    if con is None:
        return {}
    try:
        from ai_assistant import reference
        return reference._load_index(con, reference.MATERIALS)
    except Exception:   # noqa: BLE001 - справочник ассистента может быть недоступен
        return {}


def match_reference(con, name: str, index: Optional[Dict] = None) -> Optional[Dict]:
    """Запись общего справочника названий (ref_materials) для материала по названию или синониму."""
    if not name:
        return None
    index = ref_index(con) if index is None else index
    if not index:
        return None
    from ai_assistant import reference
    rec = index.get(reference.key_of(name))
    if rec is None:
        m = re.search(r'\(([^)]+)\)', name)
        if m:
            rec = index.get(reference.key_of(m.group(1)))
    return rec


def regime_stats(con, ref_id: Optional[int]) -> Dict:
    """Сколько режимов и статей связано с материалом покрытия (отклонённые не считаются)."""
    out = {'regimes': 0, 'articles': 0, 'methods': []}
    if con is None or not ref_id:
        return out
    try:
        rows = con.execute("SELECT doc_id, method FROM spray_regimes WHERE coating_id = ? "
                           "AND COALESCE(rejected, 0) = 0", (ref_id,)).fetchall()
    except Exception:   # noqa: BLE001
        return out
    out['regimes'] = len(rows)
    out['articles'] = len({r[0] for r in rows if r[0] and r[0] != 'own_experiments'})
    out['methods'] = sorted({r[1] for r in rows if r[1]})
    return out


# ---------------------------------------------------------------- материал покрытия (этап 4.4)

MIN_REGIMES = 5      # меньше режимов или статей - технологу показывается предупреждение
MIN_ARTICLES = 2


def data_warning(regimes: int, articles: int) -> str:
    """Предупреждение до запуска подбора, если данных по материалу мало."""
    if regimes == 0:
        return 'По этому материалу нет режимов, подбор невозможен.'
    if regimes < MIN_REGIMES or articles < MIN_ARTICLES:
        return (f'Данных мало: {regimes} {_plural(regimes, "режим", "режима", "режимов")} '
                f'в {articles} {_plural(articles, "статье", "статьях", "статьях")}. Результат подбора будет ориентировочным.')
    return ''


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _range(values) -> Optional[Dict]:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return {'min': round(min(vals), 3), 'max': round(max(vals), 3), 'n': len(vals)}


def search_coatings(con, query: str = '') -> List[Dict]:
    """Материалы покрытий из справочника ассистента с поиском по названию и синонимам.
    Для каждого: сколько режимов и статей, методы, есть ли предупреждение о нехватке данных."""
    if con is None:
        return []
    try:
        from ai_assistant import reference
        rows = con.execute('SELECT material_id, name, synonyms_json, confirmed FROM ref_materials').fetchall()
        stat = {r[0]: r for r in con.execute(
            'SELECT coating_id, COUNT(*), COUNT(DISTINCT NULLIF(doc_id, \'own_experiments\')) FROM spray_regimes '
            'WHERE COALESCE(rejected, 0) = 0 AND coating_id IS NOT NULL GROUP BY coating_id')}
    except Exception:   # noqa: BLE001
        return []
    q = reference.key_of(query)
    out = []
    for mid, name, syn_json, confirmed in rows:
        try:
            synonyms = json.loads(syn_json or '[]')
        except ValueError:
            synonyms = []
        n_reg, n_art = (stat[mid][1], stat[mid][2]) if mid in stat else (0, 0)
        if q:
            keys = [reference.key_of(x) for x in [name] + list(synonyms)]
            if not any(q in k for k in keys):
                continue
        elif not n_reg:
            continue
        found_by = ''
        if q and q not in reference.key_of(name):
            found_by = next((x for x in synonyms if q in reference.key_of(x)), '')
        out.append({'ref_id': mid, 'name': name, 'synonyms': synonyms, 'confirmed': bool(confirmed),
                    'regimes': n_reg, 'articles': n_art, 'found_by': found_by,
                    'warning': data_warning(n_reg, n_art)})
    out.sort(key=lambda x: (-x['regimes'], x['name']))
    return out


def coating_card(session, con, ref_id: int) -> Dict:
    """Карточка материала покрытия: методы, диапазоны свойств покрытия из статей, основы, режимы, статьи."""
    if con is None:
        raise CatalogError('Справочник ассистента недоступен')
    row = con.execute('SELECT material_id, name, kind, synonyms_json, confirmed, note FROM ref_materials '
                      'WHERE material_id = ?', (ref_id,)).fetchone()
    if row is None:
        raise CatalogError('Материал не найден в справочнике')
    try:
        from ai_assistant import model_builder
        parse_hv, parse_mpa = model_builder.parse_hv, model_builder.parse_mpa
    except Exception:   # noqa: BLE001
        parse_hv = parse_mpa = lambda _t: None
    titles = {r[0]: r[1] for r in con.execute('SELECT doc_id, COALESCE(NULLIF(title, \'\'), filename) FROM documents')}
    regs = con.execute(
        'SELECT regime_id, doc_id, method, substrate_material, porosity_percent, hardness, bond_strength, '
        'source_page, COALESCE(verified, 0), layer, porosity_kind, source_kind FROM spray_regimes '
        'WHERE coating_id = ? AND COALESCE(rejected, 0) = 0 ORDER BY doc_id, regime_id', (ref_id,)).fetchall()
    methods, substrates, articles, regimes = {}, {}, {}, []
    por, hv, bond = [], [], []
    for rid, doc, method, substrate, p, h, b, page, ver, layer, pkind, kind in regs:
        methods[method or 'не указан'] = methods.get(method or 'не указан', 0) + 1
        if substrate:
            substrates[substrate] = substrates.get(substrate, 0) + 1
        if kind == 'own' or doc == 'own_experiments':
            src = 'собственный эксперимент'
        else:
            a = articles.setdefault(doc, {'doc_id': doc, 'title': titles.get(doc, doc), 'regimes': 0})
            a['regimes'] += 1
            src = a['title']
        if p is not None:
            por.append(p)
        if parse_hv(h) is not None:
            hv.append(parse_hv(h))
        if parse_mpa(b) is not None:
            bond.append(parse_mpa(b))
        regimes.append({'regime_id': rid, 'doc_id': doc, 'source': src, 'method': method or '', 'substrate': substrate or '',
                        'porosity': p, 'hardness': h or '', 'bond_strength': b or '', 'page': page or '',
                        'verified': bool(ver), 'layer': layer or 'не указано', 'porosity_kind': pkind or 'не указано'})
    try:
        synonyms = json.loads(row[3] or '[]')
    except ValueError:
        synonyms = []
    linked = None
    for m in catalog_list(session, '', con):
        if m['ref_id'] == ref_id:
            linked = m['material_id']
            break
    n_art = len(articles) + (1 if any(r['source'] == 'собственный эксперимент' for r in regimes) else 0)
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='regime_source_links'").fetchone():
        from ai_assistant.regime_sources import groups
        linked = groups(con)
        visible = {}
        for observation in regimes:
            rid = observation['regime_id']
            members = linked.get(rid, [rid])
            observation['observation_count'] = len(members)
            visible.setdefault(members[0], observation)
        regimes = list(visible.values())
    return {'ref_id': row[0], 'name': row[1], 'kind': row[2] or '', 'synonyms': synonyms, 'confirmed': bool(row[4]),
            'note': row[5] or '', 'material_id': linked, 'regimes_count': len(regimes),
            'articles_count': len(articles), 'warning': data_warning(len(regimes), len(articles)),
            'methods': [{'method': k, 'regimes': v} for k, v in sorted(methods.items(), key=lambda x: -x[1])],
            'substrates': [{'substrate': k, 'regimes': v} for k, v in sorted(substrates.items(), key=lambda x: -x[1])],
            'ranges': {'porosity': _range(por), 'hardness_hv': _range(hv), 'bond_strength_mpa': _range(bond)},
            'articles': sorted(articles.values(), key=lambda a: -a['regimes']), 'regimes': regimes}


# ---------------------------------------------------------------- списки и карточка

def _summary(m: Material, extra: Dict, meta: Dict) -> Dict:
    tracked = [f for f in BASE_FIELDS if getattr(m, f) is not None]
    return {'material_id': m.material_id, 'name': m.name, 'is_alloy': bool(m.is_alloy), 'kind': extra['kind'],
            'kind_title': KINDS.get(extra['kind'], extra['kind']), 'fraction': extra['fraction'],
            'manufacturer': extra['manufacturer'], 'density': m.density,
            'thermal_conductivity': m.thermal_conductivity, 'heat_capacity': m.heat_capacity,
            'melting_point': m.melting_point, 'thermal_expansion_coef': m.thermal_expansion_coef,
            'hardness': m.hardness, 'verified': bool(m.verified), 'source': m.source or '',
            'unverified_props': [prov.PROPERTY_FIELDS[f][0] for f in tracked
                                 if f in meta and not (meta[f] or {}).get('verified')]}


CALC_FIELDS = ('density', 'thermal_conductivity', 'heat_capacity')    # свойства, которые нужны расчёту


def _calc_info(m: Material, meta: Dict) -> Dict:
    """Источники и недостающие свойства, нужные расчёту (плотность, теплопроводность, теплоёмкость)."""
    sources, missing = [], []
    for f in CALC_FIELDS:
        title = prov.PROPERTY_FIELDS[f][0]
        if getattr(m, f) is None or getattr(m, f) <= 0:     # 0 - заглушка вместо неизвестного значения
            missing.append(title)
            continue
        info = meta.get(f) or {}
        src = classify_source('рассчитано по составу' if m.is_alloy else (info.get('source') or ('' if meta else (m.source or ''))))
        sources.append({'title': title, 'label': src['label'], 'detail': src['detail'],
                        'condition': info.get('condition') or ''})
    return {'sources': sources, 'missing': missing}


def status_map(session) -> Dict[int, Dict]:
    """Состояние проверки каждого материала: проверены ли все значения, что именно не проверено,
    есть ли значения от GigaChat. У сплава статус по компонентам (его свойства считаются по составу)."""
    _ready(session)
    extra_vals: Dict[int, List] = {}
    for r in session.execute(text('SELECT material_id, prop, temp_c, verified, source, source_kind '
                                  'FROM material_values')).all():
        extra_vals.setdefault(r[0], []).append(r)
    out: Dict[int, Dict] = {}
    mats = list(session.scalars(select(Material)))
    for m in mats:
        if m.is_alloy:
            continue
        meta = prov.get_meta(m)
        bad, giga = [], False
        for f in BASE_FIELDS:
            info = meta.get(f)
            if getattr(m, f) is None or not info:
                continue
            if classify_source(info.get('source') or '')['cls'] == 'gigachat':
                giga = True
            if not info.get('verified'):
                bad.append(prov.PROPERTY_FIELDS[f][0])
        for _, prop, temp, ok, src, kind in extra_vals.get(m.material_id, []):
            if classify_source(src or '', kind or '')['cls'] == 'gigachat':
                giga = True
            if not ok:
                bad.append(PROPS[prop][0] + (f' при {temp:g} °C' if temp is not None else ''))
        out[m.material_id] = {'material_id': m.material_id, 'name': m.name, 'is_alloy': False,
                              'verified': not bad, 'unverified': bad, 'gigachat': giga, **_calc_info(m, meta)}
    for m in mats:
        if not m.is_alloy:
            continue
        comps = composition_of(session, m.material_id)
        bad = [c['name'] for c in comps if not out.get(c['component_material_id'], {}).get('verified', True)]
        out[m.material_id] = {'material_id': m.material_id, 'name': m.name, 'is_alloy': True,
                              'verified': not bad, 'unverified': [f'компонент {n}' for n in bad],
                              'gigachat': any(out.get(c['component_material_id'], {}).get('gigachat')
                                              for c in comps), **_calc_info(m, prov.get_meta(m))}
    return out


def catalog_list(session, tab: str = '', con=None) -> List[Dict]:
    """Материалы для вкладки: element / alloy (сплавы и порошки) / coating. Пустой tab - все."""
    _ready(session)
    kinds = TAB_KINDS.get(tab)
    extras = {r[0]: r for r in session.execute(text(
        'SELECT material_id, kind, fraction, manufacturer, ref_id, note FROM material_extra')).all()}
    counts = dict(session.execute(text('SELECT material_id, COUNT(*) FROM material_values '
                                       'GROUP BY material_id')).all())
    index = ref_index(con)
    status = status_map(session)
    out = []
    for m in session.scalars(select(Material).order_by(Material.is_alloy, Material.name)):
        e = extras.get(m.material_id)
        default = 'alloy' if m.is_alloy else 'element'
        extra = {'kind': (e[1] if e and e[1] else default), 'fraction': (e[2] or '') if e else '',
                 'manufacturer': (e[3] or '') if e else '', 'ref_id': e[4] if e else None,
                 'note': (e[5] or '') if e else ''}
        if kinds and extra['kind'] not in kinds:
            continue
        item = _summary(m, extra, prov.get_meta(m))
        st = status.get(m.material_id) or {}
        item['verified'] = bool(st.get('verified'))
        item['unverified_props'] = st.get('unverified', [])
        item['gigachat'] = bool(st.get('gigachat'))
        item['extra_values'] = counts.get(m.material_id, 0)
        if m.is_alloy:
            item['composition'] = composition_of(session, m.material_id)
            item['composition_text'] = ', '.join(f"{c['name']} {c['percent']:g} %" for c in item['composition'][:6])
        ref = match_reference(con, m.name, index)
        ref_id = extra['ref_id'] or (ref['id'] if ref else None)
        item['ref_id'] = ref_id
        if extra['kind'] == 'coating':
            item.update(regime_stats(con, ref_id))
        out.append(item)
    return out


def coatings_from_regimes(session, con) -> List[Dict]:
    """Материалы покрытий, которые встречаются в режимах: сколько режимов и статей, какие методы,
    есть ли материал в справочнике свойств. Основа для вкладки «Покрытия»."""
    if con is None:
        return []
    try:
        ref_rows = con.execute(
            'SELECT r.coating_id, m.name, m.confirmed, COUNT(*), COUNT(DISTINCT NULLIF(r.doc_id, \'own_experiments\')) '
            'FROM spray_regimes r JOIN ref_materials m ON m.material_id = r.coating_id '
            'WHERE COALESCE(r.rejected, 0) = 0 GROUP BY r.coating_id ORDER BY COUNT(*) DESC').fetchall()
    except Exception:   # noqa: BLE001
        return []
    cat = {}
    for m in catalog_list(session, '', con):
        if m['ref_id']:
            cat.setdefault(m['ref_id'], m)
    out = []
    for rid, name, confirmed, n_reg, n_art in ref_rows:
        st = regime_stats(con, rid)
        linked = cat.get(rid)
        out.append({'ref_id': rid, 'name': name, 'confirmed': bool(confirmed), 'regimes': n_reg,
                    'articles': n_art, 'methods': st['methods'],
                    'material_id': linked['material_id'] if linked else None,
                    'in_catalog': bool(linked)})
    return out


def material_card(session, material_id: int, con=None) -> Dict:
    _ready(session)
    m = session.get(Material, material_id)
    if m is None:
        raise CatalogError('Материал не найден')
    extra = get_extra(session, material_id)
    meta = prov.get_meta(m)
    base = []
    for f, (title, unit) in prov.PROPERTY_FIELDS.items():
        info = meta.get(f) or {}
        base.append({'prop': f, 'title': title, 'unit': unit, 'value': getattr(m, f),
                     'source': info.get('source') or ('рассчитано по составу' if m.is_alloy else m.source or ''),
                     'condition': info.get('condition') or ('рассчитано по составу' if m.is_alloy else 'не указаны (введено без условий)'),
                     'verified': bool(info.get('verified')) if info
                     else bool(m.verified), 'date': info.get('date') or '',
                     'verified_by': info.get('by') or '', 'verified_at': info.get('verified_at') or '',
                     'source_info': classify_source('рассчитано по составу' if m.is_alloy
                                                    else (info.get('source') or m.source or ''))})
    ref = match_reference(con, m.name)
    ref_id = extra['ref_id'] or (ref['id'] if ref else None)
    card = {'material_id': m.material_id, 'name': m.name, 'is_alloy': bool(m.is_alloy), 'extra': extra,
            'kind_title': KINDS.get(extra['kind'], ''), 'base': base, 'values': list_values(session, material_id),
            'ref': {'id': ref_id, 'name': (ref or {}).get('name')} if ref_id else None,
            'stats': regime_stats(con, ref_id), 'kinds': KINDS,
            'status': status_map(session).get(material_id),
            'props': {k: {'title': v[0], 'unit': v[1]} for k, v in PROPS.items()}}
    if m.is_alloy:
        comp = composition_of(session, material_id)
        card['composition'] = comp
        card['composition_sum'] = round(sum(c['mass_fraction'] for c in comp) * 100, 4)
    return card


# ---------------------------------------------------------------- Excel

SHEET_ELEMENTS = 'Элементы'
SHEET_ALLOYS = 'Сплавы и порошки'
SHEET_COMPOSITION = 'Состав'
SHEET_VALUES = 'Значения при температурах'
SHEET_HELP = 'Как заполнять'
BALANCE_WORDS = ('основа', 'ост', 'остаток', 'bal', 'balance', 'rest')   # остаток до 100 % (приложение Д)

_EL_HEAD = ['Название', 'Тип', 'Плотность, кг/м³', 'Теплопроводность, Вт/м·К', 'Теплоёмкость, Дж/кг·К',
            'КТР, 10⁻⁶/К', 'Температура плавления, °C', 'Твёрдость, HV', 'Источник', 'Условия']
_EL_KEYS = [None, None, 'density', 'thermal_conductivity', 'heat_capacity', 'thermal_expansion_coef',
            'melting_point', 'hardness']
_AL_HEAD = ['Название', 'Вид (сплав / порошок / покрытие)', 'Фракция', 'Производитель', 'Примечание']
_CO_HEAD = ['Сплав', 'Компонент', 'Массовая доля, %']
_VA_HEAD = ['Материал', 'Свойство', 'Значение', 'Температура, °C', 'Условия', 'Источник']


def _openpyxl():
    try:
        import openpyxl
        return openpyxl
    except ImportError:
        raise CatalogError('Для работы с Excel нужна библиотека openpyxl: pip install openpyxl')


def build_template() -> bytes:
    from openpyxl.styles import Font, PatternFill
    openpyxl = _openpyxl()
    wb = openpyxl.Workbook()
    head_font, head_fill = Font(bold=True), PatternFill('solid', fgColor='E8EEF7')

    def sheet(title, head, rows):
        ws = wb.create_sheet(title)
        ws.append(head)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
        for r in rows:
            ws.append(r)
        for i, h in enumerate(head, 1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = max(16, min(40, len(h) + 4))
        return ws

    wb.remove(wb.active)
    sheet(SHEET_ELEMENTS, _EL_HEAD, [['Никель', 'Металл', 8900, 90.9, 460, 13.4, 1455, 638, 'Справочник', '20 °C']])
    sheet(SHEET_ALLOYS, _AL_HEAD, [['ПР-НХ16СР3', 'порошок', '40-100 мкм', 'Завод', '']])
    sheet(SHEET_COMPOSITION, _CO_HEAD, [['ПР-НХ16СР3', 'Никель', 76.5], ['ПР-НХ16СР3', 'Хром', 23.5]])
    sheet(SHEET_VALUES, _VA_HEAD, [['Никель', 'Теплопроводность', 72.0, 500, 'при нагреве', 'Справочник'],
                                    ['Никель', 'Модуль упругости', 200, '', '20 °C', 'Справочник']])
    ws = wb.create_sheet(SHEET_HELP)
    for line in [
        'Заполните нужные листы, лишние оставьте пустыми. Первая строка листа - заголовки, её не менять.',
        'Элементы: название, тип (Металл, Неметалл, Оксид, Нитрид, Карбид, Композит, Газ) и четыре обязательных '
        'свойства: плотность, теплопроводность, теплоёмкость, КТР. Остальные свойства по желанию.',
        'Сплавы и порошки: название, вид, для порошка - фракция и производитель. Состав - на листе «Состав».',
        'Состав: по строке на компонент. Компоненты должны быть в справочнике (на листе «Элементы» или уже в базе). '
        'Сумма массовых долей сплава должна быть 100 % (допуск ±0,5 %), иначе сплав не загрузится. Вместо числа '
        'у одного компонента можно написать «основа» (или «ост.», «bal.»): это остаток до 100 %. Атомные и мольные '
        'проценты не переводятся, их загружать нельзя.',
        'Значения при температурах: материал должен быть в справочнике; свойство - название из списка: '
        + ', '.join(v[0] for v in PROPS.values()) + '. Температуру можно оставить пустой.',
        'Источник, если не указан, записывается как «введено вручную». Все загруженные значения получают '
        'пометку «не проверено».',
        'Строки с ошибками не загружаются; в ответе указаны лист, номер строки и причина.']:
        ws.append([line])
    ws.column_dimensions['A'].width = 130
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cells(ws):
    """Строки листа со второй: (номер строки, список значений), пустые строки пропускаются."""
    for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        vals = [('' if v is None else v) for v in row]
        if any(str(v).strip() for v in vals):
            yield i, vals


def _pad(vals, n):
    return list(vals) + [''] * (n - len(vals))


def import_excel(session, content: bytes, source_name: str = '') -> Dict:
    """Загрузка элементов, сплавов, составов и значений при температурах из Excel. Каждая строка или
    сплав проверяются отдельно: что не прошло проверку - не загружается, причина в ответе."""
    openpyxl = _openpyxl()
    _ready(session)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    except Exception:   # noqa: BLE001
        raise CatalogError('Файл не открывается как Excel (.xlsx)')
    if not any(n in wb.sheetnames for n in (SHEET_ELEMENTS, SHEET_ALLOYS, SHEET_VALUES)):
        raise CatalogError('В файле нет листов шаблона. Скачайте шаблон и заполните его.')
    src = f'Excel: {source_name}' if source_name else 'Excel'
    errors: List[Dict] = []
    added = {'elements': 0, 'alloys': 0, 'values': 0}

    def err(sheet, row, msg):
        errors.append({'sheet': sheet, 'row': row, 'error': msg})

    # 1. элементы
    if SHEET_ELEMENTS in wb.sheetnames:
        for i, v in _cells(wb[SHEET_ELEMENTS]):
            v = _pad(v, len(_EL_HEAD))
            name, typ = str(v[0]).strip(), str(v[1]).strip()
            try:
                if not name:
                    raise prov.ProvenanceError('Не указано название')
                rows = []
                for j, key in enumerate(_EL_KEYS):
                    if key is None or str(v[j]).strip() == '':
                        continue
                    val = _num(v[j], PROPS[key][0])
                    check_range(key, val)
                    rows.append({'field': key, 'value': val, 'condition': str(v[9]).strip()})
                typ = next((t for t in prov.ELEMENT_TYPES if t.lower() == typ.lower()), typ)
                with session.begin_nested():
                    prov.create_element_material(session, name, typ, rows, str(v[8]).strip() or src)
                added['elements'] += 1
            except (prov.ProvenanceError, CatalogError) as e:
                err(SHEET_ELEMENTS, i, str(e))

    # 2. составы по сплавам
    comps: Dict[str, List] = {}
    if SHEET_COMPOSITION in wb.sheetnames:
        for i, v in _cells(wb[SHEET_COMPOSITION]):
            v = _pad(v, 3)
            comps.setdefault(str(v[0]).strip(), []).append((i, str(v[1]).strip(), v[2]))
    meta_rows = {}
    if SHEET_ALLOYS in wb.sheetnames:
        for i, v in _cells(wb[SHEET_ALLOYS]):
            v = _pad(v, len(_AL_HEAD))
            meta_rows[str(v[0]).strip()] = (i, v)
    for name in list(meta_rows) + [n for n in comps if n not in meta_rows]:
        row_i, v = meta_rows.get(name, (comps[name][0][0] if name in comps else 0, None))
        sheet = SHEET_ALLOYS if v is not None else SHEET_COMPOSITION
        try:
            if not name:
                raise CatalogError('Не указано название сплава')
            if name not in comps:
                raise CatalogError(f'Для «{name}» нет состава на листе «{SHEET_COMPOSITION}»')
            kind = 'alloy'
            if v is not None and str(v[1]).strip():
                kind = KIND_BY_TITLE.get(str(v[1]).strip().lower().split(' ')[0])
                if kind in (None, 'element'):
                    raise CatalogError('Вид: сплав, порошок или покрытие')
            if session.scalar(select(Material).where(Material.name == name)):
                raise CatalogError(f'Материал «{name}» уже есть в справочнике')
            parts, balance = [], None
            for ci, cname, cval in comps[name]:
                comp = session.scalar(select(Material).where(Material.name == cname))
                if comp is None:
                    raise CatalogError(f'Строка {ci} листа «{SHEET_COMPOSITION}»: компонента «{cname}» '
                                       'нет в справочнике')
                if str(cval).strip().lower().rstrip('.') in BALANCE_WORDS:
                    if balance is not None:
                        raise CatalogError('«Основа» (остаток до 100 %) может быть только у одного компонента')
                    balance = len(parts)
                    parts.append({'component_material_id': comp.material_id, 'mass_fraction': 0.0})
                    continue
                parts.append({'component_material_id': comp.material_id,
                              'mass_fraction': _num(cval, f'Строка {ci}: доля') / 100})
            if balance is not None:
                rest = 1.0 - sum(p['mass_fraction'] for p in parts)
                if rest <= 0:
                    raise CatalogError(f'Сумма остальных компонентов {(1 - rest) * 100:.2f} %, на «основу» '
                                       'ничего не остаётся')
                parts[balance]['mass_fraction'] = rest
            check_composition(parts)
            from .material_service import MaterialService
            from ..dto.material_dto import AlloyCreateRequest
            with session.begin_nested():
                alloy = MaterialService(session).create_alloy(
                    AlloyCreateRequest(name=name, components=[{'component_material_id': p['component_material_id'],
                                                               'mass_fraction': p['mass_fraction']} for p in parts]))
                alloy.source = src
                set_extra(session, alloy.material_id, {
                    'kind': kind, 'fraction': str(v[2]).strip() if v else '',
                    'manufacturer': str(v[3]).strip() if v else '', 'note': str(v[4]).strip() if v else ''})
            added['alloys'] += 1
        except CatalogError as e:
            err(sheet, row_i, str(e))

    # 3. значения при температурах
    if SHEET_VALUES in wb.sheetnames:
        for i, v in _cells(wb[SHEET_VALUES]):
            v = _pad(v, len(_VA_HEAD))
            name, ptitle = str(v[0]).strip(), str(v[1]).strip()
            try:
                m = session.scalar(select(Material).where(Material.name == name))
                if m is None:
                    raise CatalogError(f'Материала «{name}» нет в справочнике')
                prop = TITLE_TO_PROP.get(ptitle.lower())
                if prop is None:
                    raise CatalogError(f'Неизвестное свойство «{ptitle}»')
                with session.begin_nested():
                    add_value(session, m.material_id, {'prop': prop, 'value': v[2], 'temp_c': v[3],
                                                       'condition': v[4], 'source': str(v[5]).strip() or src,
                                                       'source_kind': 'excel'})
                added['values'] += 1
            except CatalogError as e:
                err(SHEET_VALUES, i, str(e))
    if sum(added.values()):
        session.flush()
    return {'added': added, 'total_added': sum(added.values()), 'errors': errors}


# ---------------------------------------------------------------- сохранение характеристик из ответа ассистента

ROOM_RANGE = (15.0, 30.0)            # °C: значения при такой температуре считаются «обычными» свойствами материала
DECISIONS = ('replace', 'both', 'skip')


class ConflictNeeded(CatalogError):
    """Для части значений в базе уже есть значение при тех же условиях: нужно решение пользователя."""

    def __init__(self, conflicts):
        super().__init__('В базе уже есть значения при тех же условиях: выберите, что сделать')
        self.conflicts = conflicts


def _same(a, b) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def _row_temp(row: Dict) -> Optional[float]:
    t = row.get('temp_c')
    if t is None or str(t).strip() == '':
        try:
            from ai_assistant import material_extract
            return material_extract.parse_temp(str(row.get('condition') or ''))
        except Exception:   # noqa: BLE001
            return None
    return _num(t, 'Температура')


def _normalize_row(row: Dict) -> Dict:
    prop = row.get('field') or row.get('prop')
    if prop not in PROPS:
        raise CatalogError(f'Неизвестное свойство: {prop}')
    title = PROPS[prop][0]
    value = _num(row.get('value'), title)
    check_range(prop, value)
    temp = _row_temp(row)
    cond = str(row.get('condition') or '').strip()
    if temp is not None and not cond:
        cond = f'при {temp:g} °C'
    if temp is None and not cond:
        cond = DEFAULT_COND
    source = str(row.get('source') or '').strip()
    return {'prop': prop, 'title': title, 'value': value, 'temp_c': temp, 'condition': cond, 'source': source,
            'doc_id': str(row.get('doc_id') or ''), 'page': str(row.get('page') or '').strip(),
            'decision': row.get('decision') if row.get('decision') in DECISIONS else None}


def _interval_low(cond: str) -> Optional[float]:
    try:
        from ai_assistant import material_extract
        return material_extract.interval_low(cond)
    except Exception:   # noqa: BLE001
        return None


def _goes_to_base(material: Material, row: Dict) -> bool:
    t = row['temp_c']
    if t is None:
        lo = _interval_low(row.get('condition', ''))
        if lo is not None and lo > ROOM_RANGE[1]:
            return False                      # интервал выше комнатной температуры, например 500–900 °C
    return (not material.is_alloy and row['prop'] in BASE_FIELDS and (t is None or ROOM_RANGE[0] <= t <= ROOM_RANGE[1]))


def find_conflict(session, material: Material, row: Dict) -> Optional[Dict]:
    """Уже имеющееся значение этого свойства при тех же условиях (для сравнения с новым)."""
    prop, unit = row['prop'], PROPS[row['prop']][1]
    if _goes_to_base(material, row):
        cur = getattr(material, prop)
        if cur is None:
            return None
        info = prov.get_meta(material).get(prop) or {}
        src = info.get('source') or material.source or MANUAL
        return {'where': 'base', 'value': cur, 'unit': unit, 'source': src, 'condition': info.get('condition') or '',
                'temp_c': None, 'verified': bool(info.get('verified')) if info else bool(material.verified),
                'source_info': classify_source(src), 'same': _same(cur, row['value'])}
    r = session.execute(text(
        'SELECT value_id, value, source, condition, verified, source_kind FROM material_values '
        'WHERE material_id = :m AND prop = :p AND ((temp_c IS NULL AND :t IS NULL AND COALESCE(condition, \'\') = :c) '
        'OR temp_c = :t) ORDER BY value_id LIMIT 1'),
        {'m': material.material_id, 'p': prop, 't': row['temp_c'], 'c': row['condition']}).first()
    if r is None:
        return None
    return {'where': 'values', 'value_id': r[0], 'value': r[1], 'unit': unit, 'source': r[2] or MANUAL,
            'condition': r[3] or '', 'temp_c': row['temp_c'], 'verified': bool(r[4]),
            'source_info': classify_source(r[2] or '', r[5] or ''), 'same': _same(r[1], row['value'])}


def plan_conflicts(session, material_id: int, rows: List[Dict]) -> List[Dict]:
    """Для каждой строки: есть ли в базе значение при тех же условиях (для показа двух значений с источниками)."""
    _ready(session)
    m = session.get(Material, material_id)
    if m is None:
        raise CatalogError('Материал не найден')
    out = []
    for i, r in enumerate(rows):
        try:
            nr = _normalize_row(r)
        except CatalogError as e:
            out.append({'index': i, 'error': str(e), 'conflict': None})
            continue
        out.append({'index': i, 'conflict': find_conflict(session, m, nr), 'temp_c': nr['temp_c'],
                    'condition': nr['condition']})
    return out


def _stamp_base_meta(material: Material, row: Dict) -> None:
    meta = prov.get_meta(material)
    info = meta.get(row['prop'])
    if info is not None:
        info['condition'] = row['condition']
        info['doc_id'] = row['doc_id']
        info['page'] = row['page']
        prov._save_meta(material, meta)


def _write_row(session, material: Material, row: Dict, default_source: str, to_base: bool) -> None:
    source = row['source'] or default_source
    if to_base:
        prov.apply_values(session, material, [{'field': row['prop'], 'value': row['value'], 'source': source,
                                               'condition': row['condition']}], default_source)
        _stamp_base_meta(material, row)
    else:
        kind = classify_source(source)['cls']
        add_value(session, material.material_id, {
            'prop': row['prop'], 'value': row['value'], 'temp_c': row['temp_c'], 'condition': row['condition'],
            'source': source, 'source_kind': kind if kind in ('article', 'gigachat', 'manual') else 'other',
            'doc_id': row['doc_id'], 'page': row['page']})


def save_rows(session, material_id: int, rows: List[Dict], default_source: str) -> Dict:
    """Записать характеристики из ответа ассистента. Значения при обычной температуре идут в основные свойства
    материала, при других температурах и модуль упругости с коэффициентом Пуассона - в material_values.
    Если значение при тех же условиях уже есть и отличается, нужно решение по строке:
    replace (заменить), both (сохранить оба), skip (не сохранять). Пока решений нет, ничего не пишется."""
    _ready(session)
    m = session.get(Material, material_id)
    if m is None:
        raise CatalogError('Материал не найден')
    norm = [_normalize_row(r) for r in rows]
    pending = []
    for i, r in enumerate(norm):
        c = find_conflict(session, m, r)
        r['_c'] = c
        if c and not c['same'] and r['decision'] is None:
            pending.append({'index': i, 'title': r['title'], 'new': {'value': r['value'], 'unit': PROPS[r['prop']][1],
                                                                      'source': r['source'], 'condition': r['condition']},
                            'conflict': c})
    if pending:
        raise ConflictNeeded(pending)
    res = {'saved': 0, 'replaced': 0, 'both': 0, 'skipped': 0, 'same': 0}
    for r in norm:
        c = r.pop('_c')
        if c and c['same']:
            res['same'] += 1
            continue
        if r['decision'] == 'skip':
            res['skipped'] += 1
            continue
        to_base = _goes_to_base(m, r)
        if c and r['decision'] == 'both':
            _write_row(session, m, r, default_source, to_base=False)
            res['both'] += 1
        else:
            if c and r['decision'] == 'replace' and c['where'] == 'values':
                delete_value(session, c['value_id'])
                res['replaced'] += 1
            elif c and r['decision'] == 'replace':
                res['replaced'] += 1
            _write_row(session, m, r, default_source, to_base)
        res['saved'] += 1
    session.flush()
    return res


def create_with_rows(session, name: str, element_type: str, rows: List[Dict], default_source: str) -> Material:
    """Новый материал-элемент из характеристик ответа: обычные свойства создают материал, остальные значения
    (другие температуры, модуль упругости, коэффициент Пуассона) сохраняются как значения при условиях."""
    _ready(session)
    norm = [_normalize_row(r) for r in rows]
    base_rows, other = [], []
    for r in norm:
        (base_rows if (r['prop'] in BASE_FIELDS and _goes_to_base(Material(is_alloy=False), r))
         else other).append(r)
    seen, uniq = set(), []
    for r in base_rows:
        if r['prop'] in seen:
            other.append(r)          # второе значение того же свойства при обычных условиях - как дополнительное
        else:
            seen.add(r['prop'])
            uniq.append(r)
    material = prov.create_element_material(
        session, name, element_type,
        [{'field': r['prop'], 'value': r['value'], 'source': r['source'] or default_source,
          'condition': r['condition']} for r in uniq], default_source)
    for r in uniq:
        _stamp_base_meta(material, r)
    for r in other:
        _write_row(session, material, r, default_source, to_base=False)
    session.flush()
    return material


# ---------------------------------------------------------------- характеристики, сохранённые из статьи

SOURCE_DELETED = ' (источник удалён)'


def characteristics_summary(session, doc_id: str) -> List[Dict]:
    """Сколько значений каждого материала сохранено из статьи (для окна удаления документа).
    Значения от GigaChat, введённые вручную и из собственных экспериментов сюда не входят: у них нет статьи."""
    counts: Dict[str, int] = {}
    for item in document_characteristics(session, doc_id):
        counts[item['material']] = counts.get(item['material'], 0) + 1
    return [{'material': k, 'count': v} for k, v in sorted(counts.items())]


def detach_document(session, doc_id: str, mode: str) -> Dict:
    """Что сделать с характеристиками удаляемой статьи.
    mode='keep': значения остаются, у источника пометка «источник удалён», ссылка на статью снимается;
    mode='delete': значения удаляются (основное свойство материала очищается, строки material_values удаляются).
    Только значения этой статьи; остальные значения материала не затрагиваются."""
    if mode not in ('keep', 'delete'):
        raise CatalogError('Выберите: оставить характеристики с пометкой или удалить вместе со статьёй')
    _ready(session)
    done = {'mode': mode, 'base': 0, 'values': 0}
    if not doc_id:
        return done
    for m in session.scalars(select(Material)).all():
        meta = prov.get_meta(m)
        changed = False
        for f, info in list(meta.items()):
            if not (isinstance(info, dict) and info.get('doc_id') == doc_id and f in prov.PROPERTY_FIELDS):
                continue
            if mode == 'delete':
                setattr(m, f, None)
                del meta[f]
            else:
                src = info.get('source') or ''
                if SOURCE_DELETED.strip() not in src:
                    info['source'] = src + SOURCE_DELETED
                info['doc_id'] = None
                info['doc_deleted'] = True
            changed = True
            done['base'] += 1
        if changed:
            prov._save_meta(m, meta)
    if mode == 'delete':
        res = session.execute(text('DELETE FROM material_values WHERE doc_id = :d'), {'d': doc_id})
    else:
        res = session.execute(text(
            "UPDATE material_values SET source = COALESCE(source, '') || :s, doc_id = NULL "
            "WHERE doc_id = :d AND COALESCE(source, '') NOT LIKE '%источник удалён%'"), {'s': SOURCE_DELETED, 'd': doc_id})
        session.execute(text('UPDATE material_values SET doc_id = NULL WHERE doc_id = :d'), {'d': doc_id})
    done['values'] = res.rowcount or 0
    session.commit()
    return done


def document_characteristics(session, doc_id: str) -> List[Dict]:
    """Значения, сохранённые в справочник из этой статьи (для вкладки «Характеристики» в карточке документа)."""
    _ready(session)
    out = []
    if not doc_id:
        return out
    for m in session.scalars(select(Material).order_by(Material.name)):
        for f, info in prov.get_meta(m).items():
            if isinstance(info, dict) and info.get('doc_id') == doc_id and f in prov.PROPERTY_FIELDS:
                out.append({'material_id': m.material_id, 'material': m.name, 'prop': f,
                            'title': prov.PROPERTY_FIELDS[f][0], 'value': getattr(m, f),
                            'unit': prov.PROPERTY_FIELDS[f][1], 'temp_c': None, 'condition': info.get('condition') or '',
                            'page': info.get('page') or '', 'verified': bool(info.get('verified')),
                            'where': 'base'})
    for r in session.execute(text(
            f'SELECT {_VALUE_COLS} FROM material_values WHERE doc_id = :d ORDER BY material_id, prop, temp_c'),
            {'d': doc_id}).all():
        v = _row_value(r)
        mat = session.get(Material, v['material_id'])
        out.append({'material_id': v['material_id'], 'material': mat.name if mat else '', 'prop': v['prop'],
                    'title': v['title'], 'value': v['value'], 'unit': v['unit'], 'temp_c': v['temp_c'],
                    'condition': v['condition'], 'page': v['page'], 'verified': v['verified'], 'where': 'values',
                    'value_id': v['value_id']})
    return out
