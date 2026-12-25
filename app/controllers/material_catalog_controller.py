# -*- coding: utf-8 -*-
"""Маршруты справочника материалов (этап 4): список по вкладкам, карточка, значения при температурах,
вид материала, покрытия из режимов, шаблон и загрузка Excel."""

import io

from flask import Blueprint, jsonify, request, send_file

from ..services import material_catalog as cat

catalog_bp = Blueprint('material_catalog', __name__, url_prefix='/assistant/catalog')

_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class _NoDatabase(Exception):
    pass


def _session():
    from ..utils.database import get_db_session
    try:
        return get_db_session()
    except RuntimeError:
        raise _NoDatabase()


def _ref_con():
    """Подключение к базе ассистента (режимы и общий справочник названий). Без него справочник работает,
    но без счётчиков режимов и статей."""
    try:
        from .assistant_controller import get_pipeline
        return get_pipeline().db.connection
    except Exception:   # noqa: BLE001
        return None


def _no_db():
    return jsonify({'error': 'Не выбрана база данных. Выберите её в «Настройках» и повторите.'}), 409


def _fail(e, code=400):
    return jsonify({'error': str(e)}), code


@catalog_bp.route('/list', methods=['GET'])
def catalog_list():
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    tab = request.args.get('tab', '')
    return jsonify({'items': cat.catalog_list(session, tab, _ref_con()), 'kinds': cat.KINDS})


@catalog_bp.route('/status', methods=['GET'])
def catalog_status():
    """Состояние проверки материалов: для пометок «не проверено» в расчётах и выборе материалов."""
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    return jsonify({'items': list(cat.status_map(session).values())})


@catalog_bp.route('/conflicts', methods=['POST'])
def catalog_conflicts():
    """Есть ли в базе значения при тех же условиях (для показа двух значений с источниками)."""
    data = request.get_json(silent=True) or {}
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        return jsonify({'conflicts': cat.plan_conflicts(session, int(data.get('material_id') or 0),
                                                        data.get('rows') or [])})
    except cat.CatalogError as e:
        return _fail(e, 404)


@catalog_bp.route('/documents/<doc_id>/characteristics', methods=['GET'])
def catalog_document_characteristics(doc_id):
    """Вкладка «Характеристики» в карточке документа: значения, сохранённые из этой статьи."""
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    return jsonify({'items': cat.document_characteristics(session, doc_id)})


@catalog_bp.route('/coatings', methods=['GET'])
def catalog_coatings():
    """Вкладка «Покрытия»: материалы покрытий из режимов и из справочника."""
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    con = _ref_con()
    return jsonify({'from_regimes': cat.coatings_from_regimes(session, con),
                    'in_catalog': cat.catalog_list(session, 'coating', con)})


@catalog_bp.route('/coating-search', methods=['GET'])
def catalog_coating_search():
    """Поиск материала покрытия по названию и синонимам, с числом режимов и статей (подбор режима)."""
    return jsonify({'items': cat.search_coatings(_ref_con(), request.args.get('q', ''))})


@catalog_bp.route('/coating/<int:ref_id>', methods=['GET'])
def catalog_coating_card(ref_id):
    """Карточка материала покрытия: методы, диапазоны свойств, основы, режимы, статьи."""
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        return jsonify({'item': cat.coating_card(session, _ref_con(), ref_id)})
    except cat.CatalogError as e:
        return jsonify({'error': str(e)}), 404


@catalog_bp.route('/<int:material_id>', methods=['GET'])
def catalog_card(material_id):
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        return jsonify({'item': cat.material_card(session, material_id, _ref_con())})
    except cat.CatalogError as e:
        return _fail(e, 404)


@catalog_bp.route('/<int:material_id>/extra', methods=['POST'])
def catalog_extra(material_id):
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        extra = cat.set_extra(session, material_id, request.get_json(silent=True) or {})
        session.commit()
    except cat.CatalogError as e:
        session.rollback()
        return _fail(e)
    return jsonify({'extra': extra})


@catalog_bp.route('/<int:material_id>/values', methods=['POST'])
def catalog_add_value(material_id):
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        item = cat.add_value(session, material_id, request.get_json(silent=True) or {})
        session.commit()
    except cat.CatalogError as e:
        session.rollback()
        return _fail(e)
    return jsonify({'item': item})


@catalog_bp.route('/values/<int:value_id>/delete', methods=['POST'])
def catalog_delete_value(value_id):
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        cat.delete_value(session, value_id)
        session.commit()
    except cat.CatalogError as e:
        session.rollback()
        return _fail(e, 404)
    return jsonify({'ok': True})


@catalog_bp.route('/values/<int:value_id>/verify', methods=['POST'])
def catalog_verify_value(value_id):
    data = request.get_json(silent=True) or {}
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        cat.verify_value(session, value_id, bool(data.get('verified', True)), str(data.get('by') or ''))
        session.commit()
    except cat.CatalogError as e:
        session.rollback()
        return _fail(e, 404)
    return jsonify({'ok': True})


@catalog_bp.route('/template.xlsx', methods=['GET'])
def catalog_template():
    try:
        content = cat.build_template()
    except cat.CatalogError as e:
        return _fail(e)
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Шаблон_материалов.xlsx',
                     mimetype=_XLSX)


@catalog_bp.route('/import', methods=['POST'])
def catalog_import():
    f = request.files.get('file')
    if not f or not f.filename.lower().endswith('.xlsx'):
        return jsonify({'error': 'Выберите файл Excel (.xlsx) по шаблону'}), 400
    try:
        session = _session()
    except _NoDatabase:
        return _no_db()
    try:
        result = cat.import_excel(session, f.read(), source_name=f.filename)
        session.commit()
    except cat.CatalogError as e:
        session.rollback()
        return _fail(e)
    except Exception as e:   # noqa: BLE001
        session.rollback()
        return _fail(f'Не удалось загрузить: {e}', 500)
    return jsonify(result)
