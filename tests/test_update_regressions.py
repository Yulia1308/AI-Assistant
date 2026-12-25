from io import BytesIO
from types import SimpleNamespace

from docx import Document
import openpyxl
import pytest

from ai_assistant import model_builder, reference, regime_selector, regime_store
from ai_assistant.database_manager import DatabaseManager
from ai_assistant.regime_report import build_selection_report
from tests.test_regime_selector import MATERIAL, METHOD, clean_regimes, mk
from tests.test_selection_flow import Routes as RouteFixture
from tests.test_stage3 import METHOD as OWN_METHOD, MATERIAL as OWN_MATERIAL, make_db


@pytest.mark.parametrize('parser, text, expected', [
    (model_builder.parse_hv, '-610 HV', None), (model_builder.parse_hv, '6.2e2 HV', 620),
    (model_builder.parse_hv, '610–650 HV0.3', 630), (model_builder.parse_hv, '620±35 HV0.3', 620),
    (model_builder.parse_mpa, '-30 МПа', None), (model_builder.parse_mpa, '6.2e2 МПа', 620),
    (model_builder.parse_mpa, '0.02 ГПа', 20), (model_builder.parse_mpa, '10–45 МПа', 27.5),
])
def test_measurement_parser(parser, text, expected):
    assert parser(text) == expected


@pytest.mark.parametrize('complement, operator, limit', [(False, '<=', 3), (True, '>=', 97)])
def test_selection_stays_within_joint_support_and_physical_range(complement, operator, limit):
    rows = []
    for distance in range(100, 201, 20):
        for offset in (-10, 10):
            current = 300 + 2.5 * (distance - 100) + offset
            porosity = 5 + 0.1 * offset
            rows.append(mk(len(rows) + 1, distance, current, 100 - porosity if complement else porosity, 650))
    result = regime_selector.advise(rows, METHOD, MATERIAL, [
        {'field': 'porosity_percent', 'op': operator, 'value': limit},
    ])
    assert not result['feasible']
    for variant in result['variants']:
        params = {record['key']: record['value'] for record in variant['params']}
        center = 300 + 2.5 * (params['Дистанция напыления'] - 100)
        assert abs(params['Ток дуги'] - center) <= 10.01
        assert all(0 <= check['forecast_raw'] <= 100 for check in variant['checks'])


@pytest.mark.parametrize('limit, expected', [(7.099, 'НЕ выполнено'), (7.101, 'выполнено')])
def test_boundary_visible_in_word(limit, expected):
    result = regime_selector.advise(clean_regimes(), METHOD, MATERIAL, [
        {'field': 'porosity_percent', 'op': '<=', 'value': limit},
    ])
    doc = Document(BytesIO(build_selection_report(result)))
    cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
    assert any(f'не более {str(limit).replace(".", ",")}; {expected}' in cell for cell in cells)


def test_source_reimport_and_legacy_edits(tmp_path):
    db = DatabaseManager(str(tmp_path / 'sources.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co', substrate_material='Сталь',
                  parameters={'Дистанция': '120 мм'}, porosity_percent=3, source_page='5')
    rid = db.add_regime('article', **fields)
    regime_store.update_regime(db, rid, {'distance_mm': 125})
    assert regime_store.get_regime_card(db, rid)['params']['Дистанция напыления']['value'] == 125
    regime_store.update_regime(db, rid, {'parameters': {'Дистанция': '13 см'}})
    card = regime_store.get_regime_card(db, rid)
    assert card['distance_mm'] == card['params']['Дистанция напыления']['value'] == 130
    assert db.add_regime('article', **fields) == 0
    assert db.add_regime('article', **dict(fields, substrate_material='Титан')) > 0
    assert db.add_regime('article', **dict(fields, coating_material='Al2O3')) > 0
    regime_store.set_verified(db, rid, True)
    regime_store.set_rejected(db, rid)
    assert regime_store.get_regime_card(db, rid)['edits'][-1]['old'] == 'проверен'
    regime_store.set_verified(db, rid, True)
    assert regime_store.get_regime_card(db, rid)['edits'][-1]['old'] == 'отклонён'


def test_excel_retry_formula_and_nonfinite(tmp_path):
    db = make_db(str(tmp_path))
    reference.ensure_reference_tables(db.connection)
    reference.seed(db.connection)
    reference.add_as_new(db.connection, reference.MATERIALS, OWN_MATERIAL)
    workbook = openpyxl.load_workbook(BytesIO(regime_store.build_template()))
    sheet = workbook.active
    sheet.delete_rows(2)
    headers = [c.value for c in sheet[1]]
    for value in (450, '=200+250', 'NaN', 'Infinity', '-Infinity', '1e9999'):
        values = {'Метод напыления': OWN_METHOD, 'Материал покрытия': OWN_MATERIAL,
                  'Пористость, %': 3, 'Ток дуги, А': value}
        sheet.append([values.get(h) for h in headers])
    payload = BytesIO()
    workbook.save(payload)
    first = regime_store.import_own_from_excel(db, payload.getvalue())
    second = regime_store.import_own_from_excel(db, payload.getvalue())
    assert first['added'] == 1 and len(first['errors']) == 5
    assert second['added'] == 0 and second['skipped'] == 1
    assert len(regime_store.list_regimes(db, source='own')) == 1
    for heading in ('Ток дуги, А', 'Пористость, %'):
        sheet.cell(1, len(headers) + 1, heading)
        duplicate = BytesIO()
        workbook.save(duplicate)
        with pytest.raises(regime_store.StoreError, match='Повторяющиеся столбцы'):
            regime_store.import_own_from_excel(db, duplicate.getvalue())


def test_independent_observations_and_confirmed_republication():
    rows = clean_regimes()
    rows.append(dict(rows[0], regime_id=99, doc_id='other'))
    def point_count():
        return next(m['n_points'] for m in model_builder.build_models(rows)['models']
                    if m['property'] == 'hardness' and len(m['params']) == 2)
    assert point_count() == 21
    rows[0]['experiment_id'] = rows[-1]['experiment_id'] = 1
    assert point_count() == 20


def test_api_history_sources_word_and_risk():
    fixture = RouteFixture()
    fixture.setUp()
    assert fixture.post(allow_risky='false').status_code == 400
    assert fixture.post(allow_risky='0').status_code == 400
    assert fixture.post(requirements=[None]).status_code == 400
    first = fixture.post().get_json()
    url = f"/assistant/regimes/select/{first['id']}"
    assert fixture.client.post(url + '/variant', json={'variant': 2}).status_code == 200
    assert fixture.post().get_json()['final']['variant'] == 2
    fixture.rows.clear()
    saved = fixture.client.get(url).get_json()
    assert saved['stale'] and saved['sources'] == first['sources']
    assert fixture.client.get(url + '/plot.png').status_code == 409
    report = Document(BytesIO(fixture.client.get(url + '/export.docx').data))
    assert not report.inline_shapes
    assert any('Статья doc1' in para.text for para in report.paragraphs)


def test_real_card_snapshot_survives_database_edit(tmp_path):
    db = DatabaseManager(str(tmp_path / 'history.db'))
    for data in clean_regimes():
        params = {key: f'{value:g} {unit}' for key, (value, unit) in model_builder.regime_params(data).items()}
        db.add_regime('doc1', method=METHOD, coating_material=MATERIAL, parameters=params,
                      source_page='5', hardness=data['hardness'], porosity_percent=data['porosity_percent'])
    fixture = RouteFixture()
    fixture.setUp()
    fixture.ctl.get_pipeline = lambda: SimpleNamespace(db=db)
    first = fixture.post().get_json()
    url = f"/assistant/regimes/select/{first['id']}"
    selected = first['result']['variants'][first['final']['variant'] - 1]
    rid = selected['similar_real_regime']['regime_id']
    regime_store.update_regime(db, rid, {'hardness': '999 HV'})
    report = Document(BytesIO(fixture.client.get(url + '/export.docx').data))
    cells = [cell.text for table in report.tables for row in table.rows for cell in row.cells]
    assert '999 HV' not in cells
    assert any('Карточка ближайшего режима' in para.text for para in report.paragraphs)


@pytest.mark.parametrize('parser, text, expected', [
    (model_builder.parse_mpa, '30 ± 5 МПа', 30),
    (model_builder.parse_mpa, '30 МПа (0.03 ГПа)', 30),
    (model_builder.parse_mpa, '0.03 ГПа (30 МПа)', 30),
    (model_builder.parse_mpa, '1 200 МПа', 1200),
    (model_builder.parse_mpa, '1  200 МПа', 1200),
    (model_builder.parse_hv, '1  200 HV', 1200),
    (model_builder.parse_hv, '−1  200 HV', None),
    (model_builder.parse_hv, '1\u2009200 HV', 1200),
    (model_builder.parse_mpa, '1\t200 МПа', 1200),
    (model_builder.parse_hv, '1 234 56 HV', None),
    (model_builder.parse_mpa, '12 34 МПа', None),
    (model_builder.parse_hv, '1 200–1 400 HV', 1300),
    (model_builder.parse_hv, '1\u202f200 HV0.3', 1200),
    (model_builder.parse_hv, '1\u00a0200 ± 35 HV0.3', 1200),
    (model_builder.parse_hv, '610±-35 HV', None),
])
def test_measurement_grouping_and_units(parser, text, expected):
    assert parser(text) == expected


def test_repair_fts_checks_external_content(tmp_path):
    import sqlite3
    from scripts.repair_chroma_fts import repair

    path = tmp_path / 'chroma.sqlite3'
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE docs (body TEXT)')
        con.execute("CREATE VIRTUAL TABLE embedding_fulltext_search USING fts5(body, content='docs')")
        con.execute("INSERT INTO docs VALUES ('control')")
        assert con.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    backup = repair(path)
    assert backup and backup.is_file()
    assert repair(path) is None
    with sqlite3.connect(path) as con:
        assert con.execute(
            "SELECT count(*) FROM embedding_fulltext_search WHERE embedding_fulltext_search MATCH 'control'"
        ).fetchone() == (1,)


def test_appendix_j_pdf_keeps_table_columns():
    from pathlib import Path
    from ai_assistant.text_extractor import TextExtractor

    pdf = Path(__file__).resolve().parents[1] / 'acceptance/fixtures/05_appendix_j.pdf'
    result = TextExtractor().extract(pdf)
    assert result['success']
    page, text = result['metadata']['page_texts'][0]
    assert page == 1
    row = next(line for line in text.splitlines() if '550-600' in line)
    assert row.split() == ['3', '550-600', '40', '10', '12', '2,4', '0.12', '620±35', 'HV0.3']


def test_measurement_invalid_prefix_and_trailing_spread():
    for value in ('1.2 345 HV', '1e2 345 HV', '600 HV ± -20', '600 HV ± NaN'):
        assert model_builder.parse_hv(value) is None
    assert model_builder.parse_mpa('1.2 345 МПа') is None
    assert model_builder.parse_hv('Ток 450 А, 600 HV') == 600
    for value in ('600±20 HV0.3', '600 HV0.3 ± 20', '600 HV ± 20'):
        expected_load = '0.3' if '0.3' in value else None
        assert model_builder.hardness_details(value) == dict(
            value_hv=600, spread_hv=20, load_label=expected_load,
        )


def test_excel_preserves_significant_digits(tmp_path):
    db = make_db(str(tmp_path))
    reference.ensure_reference_tables(db.connection)
    reference.seed(db.connection)
    reference.add_as_new(db.connection, reference.MATERIALS, OWN_MATERIAL)
    book = openpyxl.load_workbook(BytesIO(regime_store.build_template()))
    sheet = book.active
    sheet.delete_rows(2)
    headers = [cell.value for cell in sheet[1]]
    for current in (450.123456, 450.123499):
        values = {'Метод напыления': OWN_METHOD, 'Материал покрытия': OWN_MATERIAL,
                  'Пористость, %': 3, 'Ток дуги, А': current}
        sheet.append([values.get(header) for header in headers])
    content = BytesIO()
    book.save(content)
    assert regime_store.import_own_from_excel(db, content.getvalue()) == {'added': 2, 'errors': []}
    cards = [regime_store.get_regime_card(db, row['regime_id']) for row in regime_store.list_regimes(db, source='own')]
    assert sorted(card['params']['Ток дуги']['value'] for card in cards) == [450.123456, 450.123499]


def test_recalc_keeps_variant_and_invalidates_changed_dialog():
    from ai_assistant import selection_store

    fixture = RouteFixture()
    fixture.setUp()
    selected = fixture.post().get_json()
    sid = selected['id']
    url = f'/assistant/regimes/select/{sid}'
    assert fixture.client.post(url + '/variant', json={'variant': 2}).status_code == 200
    selection_store.append_dialog(fixture.ctl.get_pipeline().db.connection, sid, 'Вопрос', 'Старый ответ')
    same = fixture.client.post(url + '/recalc').get_json()
    assert same['final']['variant'] == 2 and same['advisor_dialog']
    fixture.rows[0]['hardness'] = '615 HV'
    changed = fixture.client.post(url + '/recalc').get_json()
    assert changed['final']['variant'] == 2 and changed['advisor_dialog'] == []


def test_rejects_invalid_json_and_export_variant(tmp_path):
    from flask import Flask
    from app.controllers.simulation_controller import ic_bp, sim_bp

    fixture = RouteFixture()
    fixture.setUp()
    sid = fixture.post().get_json()['id']
    url = f'/assistant/regimes/select/{sid}'
    for invalid in ('0', '-1', '999', 'abc', ''):
        for endpoint in ('export.docx', 'plot.png'):
            assert fixture.client.get(f'{url}/{endpoint}?variant={invalid}').status_code == 400
    assert fixture.client.get(url + '/export.docx').status_code == 200
    assert fixture.client.post(url + '/variant', json=[]).status_code == 400

    db = DatabaseManager(str(tmp_path / 'routes.db'))
    rid = db.add_regime('doc')
    fixture.ctl.get_pipeline = lambda: SimpleNamespace(db=db)
    for endpoint in ('verify', 'reject', 'resolve'):
        assert fixture.client.post(f'/assistant/regimes/{rid}/{endpoint}', json=[True]).status_code == 400
    for endpoint, field in (('verify', 'verified'), ('reject', 'rejected')):
        for invalid in ('false', 0, None):
            assert fixture.client.post(f'/assistant/regimes/{rid}/{endpoint}',
                                       json={field: invalid}).status_code == 400
        assert not regime_store.get_regime_card(db, rid)[field]
    app = Flask(__name__)
    app.register_blueprint(ic_bp)
    app.register_blueprint(sim_bp)
    client = app.test_client()
    for path in ('/simulation/create', '/initial-conditions/create'):
        assert client.post(path, json=[1]).status_code == 400


def test_qa_excel_negative_and_exponent(tmp_path):
    db = make_db(str(tmp_path))
    reference.ensure_reference_tables(db.connection)
    reference.seed(db.connection)
    reference.add_as_new(db.connection, reference.MATERIALS, OWN_MATERIAL)
    book = openpyxl.load_workbook(BytesIO(regime_store.build_template()))
    sheet = book.active
    sheet.delete_rows(2)
    headers = [cell.value for cell in sheet[1]]
    for field, val in [('Твёрдость', '−610 HV'), ('Прочность сцепления', '-30 МПа'), ('Твёрдость', '6.2e2 HV')]:
        values = {'Метод напыления': OWN_METHOD, 'Материал покрытия': OWN_MATERIAL, field: val}
        sheet.append([values.get(h) for h in headers])
    stream = BytesIO()
    book.save(stream)
    result = regime_store.import_own_from_excel(db, stream.getvalue())
    assert result['added'] == 1 and len(result['errors']) == 2
    row, = regime_store.list_regimes(db, source='own')
    assert row['hardness'] == '620 HV'


@pytest.mark.parametrize('forecast', [2.27, 7.23, 7.1])
def test_exact_limits_far_and_near(forecast):
    for limit in [7.099, 7.101]:
        assert regime_selector.comparison_text({'forecast': forecast, 'limit': limit})[1] == str(limit).replace('.', ',')



@pytest.mark.parametrize('field,unit,valid', [('Твёрдость', 'HV', '620 HV'),
                                              ('Прочность сцепления', 'МПа', '30 МПа')])
def test_excel_rejects_unusable_measurements_per_row(tmp_path, field, unit, valid):
    db = make_db(str(tmp_path))
    reference.ensure_reference_tables(db.connection)
    reference.seed(db.connection)
    reference.add_as_new(db.connection, reference.MATERIALS, OWN_MATERIAL)
    book = openpyxl.load_workbook(BytesIO(regime_store.build_template()))
    sheet = book.active
    sheet.delete_rows(2)
    headers = [cell.value for cell in sheet[1]]
    for val in (f'–610 {unit}', valid, f'NaN {unit}', f'1.8e308 {unit}'):
        values = {'Метод напыления': OWN_METHOD, 'Материал покрытия': OWN_MATERIAL,
                  'Пористость, %': 3, field: val}
        sheet.append([values.get(h) for h in headers])
    stream = BytesIO()
    book.save(stream)
    result = regime_store.import_own_from_excel(db, stream.getvalue())
    assert result['added'] == 1
    assert len(result['errors']) == 3
    for number, error in zip((2, 4, 5), result['errors']):
        assert f'Строка {number}:' in error and field in error
    saved, = regime_store.list_regimes(db, source='own')
    assert saved['hardness' if unit == 'HV' else 'bond_strength'] == valid
