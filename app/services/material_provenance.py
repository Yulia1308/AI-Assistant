"""
Источник и отметка «проверено» для значений в таблице материалов.

У материала три служебных поля: source (откуда последние значения), verified (все значения проверены)
и props_meta (JSON: по каждому свойству - источник, условия, проверено ли, дата).
Данные хранятся в той же таблице materials, расчёты на них не влияют.
"""

import json
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import select, text

from ..models.material import Material, ChemicalElement

# поле -> (название, единицы в базе)
PROPERTY_FIELDS = {
    'density': ('Плотность', 'кг/м³'),
    'thermal_conductivity': ('Теплопроводность', 'Вт/м·К'),
    'heat_capacity': ('Теплоёмкость', 'Дж/кг·К'),
    'melting_point': ('Температура плавления', '°C'),
    'thermal_expansion_coef': ('КТР', '10⁻⁶/К'),
    'hardness': ('Твёрдость', 'HV'),
}
REQUIRED_FIELDS = ('density', 'thermal_conductivity', 'heat_capacity', 'thermal_expansion_coef')
ELEMENT_TYPES = ('Металл', 'Неметалл', 'Оксид', 'Нитрид', 'Карбид', 'Композит', 'Газ')
MANUAL_SOURCE = 'введено вручную'
GIGACHAT_SOURCE = 'GigaChat (общие знания)'


class ProvenanceError(ValueError):
    pass


def ensure_material_columns(engine) -> None:
    """Добавить в materials столбцы source/verified/props_meta, если их нет. Значения, введённые
    до этого вручную, помечаются «введено вручную» и «проверено»."""
    with engine.begin() as conn:
        have = {r[1] for r in conn.execute(text("PRAGMA table_info(materials)"))}
        if not have:
            return
        added_source = False
        if 'source' not in have:
            conn.execute(text("ALTER TABLE materials ADD COLUMN source TEXT"))
            added_source = True
        if 'verified' not in have:
            conn.execute(text("ALTER TABLE materials ADD COLUMN verified INTEGER NOT NULL DEFAULT 0"))
        if 'props_meta' not in have:
            conn.execute(text("ALTER TABLE materials ADD COLUMN props_meta TEXT"))
        if added_source:
            conn.execute(text("UPDATE materials SET source = :s, verified = 1 WHERE source IS NULL"),
                         {'s': MANUAL_SOURCE})


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M')


def get_meta(material: Material) -> Dict[str, Dict]:
    try:
        meta = json.loads(material.props_meta or '{}')
    except json.JSONDecodeError:
        meta = {}
    return meta if isinstance(meta, dict) else {}


def materialize_meta(material: Material, meta: Dict[str, Dict]) -> Dict[str, Dict]:
    """Свойства без записи об источнике (старые материалы) получают её как у значений, введённых до справочника: они считаются проверенными.
    Иначе после правки одного свойства все остальные меняли бы состояние вместе с ним: оно бралось
    из общего признака материала."""
    if material.is_alloy:
        return meta
    for f in PROPERTY_FIELDS:
        if getattr(material, f) is not None and f not in meta:
            meta[f] = {'source': material.source or MANUAL_SOURCE, 'condition': '',
                       'verified': True, 'date': _now()}
    return meta


def _save_meta(material: Material, meta: Dict[str, Dict]) -> None:
    materialize_meta(material, meta)
    material.props_meta = json.dumps(meta, ensure_ascii=False)
    tracked = [m for m in meta.values() if isinstance(m, dict)]
    if tracked:
        material.verified = all(m.get('verified') for m in tracked)


def material_values(material: Material) -> Dict[str, Optional[float]]:
    return {f: getattr(material, f) for f in PROPERTY_FIELDS}


def apply_values(session, material: Material, rows: List[Dict], default_source: str) -> List[Dict]:
    """Записать значения в материал. rows: [{field, value, source?, condition?}].
    Новые значения получают пометку «не проверено». Возвращает список изменений."""
    if material.is_alloy:
        raise ProvenanceError('Свойства сплава рассчитываются по составу, их нельзя записать напрямую. '
                              'Сохраните значения для химического элемента.')
    meta = materialize_meta(material, get_meta(material))
    changes = []
    for r in rows:
        field = r.get('field')
        if field not in PROPERTY_FIELDS:
            raise ProvenanceError(f'Неизвестное свойство: {field}')
        try:
            value = float(r.get('value'))
        except (TypeError, ValueError):
            raise ProvenanceError(f'{PROPERTY_FIELDS[field][0]}: значение должно быть числом')
        if field in REQUIRED_FIELDS and value <= 0:
            raise ProvenanceError(f'{PROPERTY_FIELDS[field][0]}: значение должно быть больше нуля')
        old = getattr(material, field)
        setattr(material, field, value)
        source = (r.get('source') or default_source or '').strip() or default_source
        meta[field] = {'source': source, 'condition': (r.get('condition') or '').strip(),
                       'verified': False, 'date': _now()}
        changes.append({'field': field, 'old': old, 'new': value, 'source': source})
    if changes:
        material.source = changes[-1]['source']
        _save_meta(material, meta)
        session.flush()
        try:
            from .material_service import MaterialService
            MaterialService(session)._recalculate_dependent_alloys(material.material_id)
        except ImportError:
            pass
    return changes


def create_element_material(session, name: str, element_type: str, rows: List[Dict],
                            default_source: str) -> Material:
    """Новый материал-элемент. Нужны все обязательные свойства (плотность, теплопроводность,
    теплоёмкость, КТР), иначе расчёты не смогут его использовать."""
    name = (name or '').strip()
    if not name:
        raise ProvenanceError('Укажите название материала')
    if element_type not in ELEMENT_TYPES:
        raise ProvenanceError('Выберите тип материала')
    if session.scalar(select(Material).where(Material.name == name)):
        raise ProvenanceError(f'Материал «{name}» уже есть в базе, выберите его из списка')
    have = {r.get('field') for r in rows}
    missing = [PROPERTY_FIELDS[f][0] for f in REQUIRED_FIELDS if f not in have]
    if missing:
        raise ProvenanceError('Для нового материала нужны все обязательные свойства. Не хватает: '
                              + ', '.join(missing))
    init = {}
    for r in rows:
        try:
            init[r['field']] = float(r['value'])
        except (TypeError, ValueError, KeyError):
            raise ProvenanceError('Значения должны быть числами')
    material = Material(name=name, is_alloy=False,
                        density=init['density'], thermal_conductivity=init['thermal_conductivity'],
                        heat_capacity=init['heat_capacity'], thermal_expansion_coef=init['thermal_expansion_coef'],
                        hardness=init.get('hardness'), melting_point=init.get('melting_point'))
    session.add(material)
    session.flush()
    session.add(ChemicalElement(name=name, type=element_type, material_id=material.material_id))
    apply_values(session, material, rows, default_source)
    return material


def _elastic_values(session) -> Dict[int, Dict]:
    """Модуль упругости (ГПа) и коэффициент Пуассона из material_values: при 20 °C, иначе первое значение."""
    from sqlalchemy import text
    found: Dict[int, Dict] = {}
    try:
        rows = session.execute(text(
            "SELECT material_id, prop, value, temp_c, source, verified FROM material_values "
            "WHERE prop IN ('elastic_modulus', 'poisson') ORDER BY value_id")).all()
    except Exception:
        return found
    for mid, prop, value, temp, source, verified in rows:
        slot = found.setdefault(mid, {})
        better = temp is None or abs(float(temp) - 20) < 1e-9
        if prop not in slot or (better and not slot[prop].get('at_20')):
            slot[prop] = {'value': value, 'source': source or '', 'verified': bool(verified), 'at_20': better}
    return found


def provenance_list(session) -> List[Dict]:
    out = []
    elastic = _elastic_values(session)
    for m in session.scalars(select(Material).order_by(Material.is_alloy, Material.name)):
        meta = get_meta(m)
        props = []
        for f, (title, unit) in PROPERTY_FIELDS.items():
            val = getattr(m, f)
            info = meta.get(f) or {}
            props.append({'field': f, 'title': title, 'unit': unit, 'value': val,
                          'source': info.get('source') or ('рассчитано по составу' if m.is_alloy else m.source or ''),
                          'condition': info.get('condition') or '',
                          'verified': bool(info.get('verified')) if info else bool(m.verified),
                          'date': info.get('date') or ''})
        out.append({'material_id': m.material_id, 'name': m.name, 'is_alloy': bool(m.is_alloy),
                    'source': m.source or ('рассчитано по составу' if m.is_alloy else ''),
                    'verified': bool(m.verified), 'properties': props, 'elastic': elastic.get(m.material_id, {})})
    return out


def set_verified(session, material_id: int, verified: bool, field: Optional[str] = None, by: str = '') -> Material:
    m = session.get(Material, material_id)
    if m is None:
        raise ProvenanceError('Материал не найден')
    meta = materialize_meta(m, get_meta(m))
    fields = [field] if field else list(PROPERTY_FIELDS)
    if field and field not in PROPERTY_FIELDS:
        raise ProvenanceError('Неизвестное свойство')
    for f in fields:
        if getattr(m, f) is None:
            continue
        info = meta.setdefault(f, {'source': m.source or MANUAL_SOURCE, 'condition': '', 'date': _now()})
        info['verified'] = bool(verified)
        info['by'] = (by or 'пользователь') if verified else ''
        info['verified_at'] = _now() if verified else ''
    _save_meta(m, meta)
    session.flush()
    return m


def check_materials(session, material_ids: List[int]) -> List[str]:
    """Предупреждения перед расчётом: значения не проверены или получены не из статьи/вручную."""
    warnings = []
    for mid in material_ids or []:
        m = session.get(Material, mid)
        if m is None or m.is_alloy:
            continue
        meta = get_meta(m)
        bad = [PROPERTY_FIELDS[f][0] for f, info in meta.items()
               if f in PROPERTY_FIELDS and not info.get('verified')]
        if bad:
            src = m.source or ''
            extra = ' (получены от GigaChat)' if 'GigaChat' in src else ''
            warnings.append(f'Материал «{m.name}»: значения не отмечены как проверенные{extra}: '
                            + ', '.join(bad) + '. Проверьте их в разделе «Материалы».')
        for f in REQUIRED_FIELDS:
            v = getattr(m, f)
            if v is None or v <= 0:
                warnings.append(f'Материал «{m.name}»: не задано свойство «{PROPERTY_FIELDS[f][0]}». '
                                'Найдите его через ассистента и сохраните в базу.')
    return warnings
