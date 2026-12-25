from io import BytesIO

from docx import Document
import pytest

from ai_assistant import model_builder, regime_store, units
from ai_assistant.database_manager import DatabaseManager
from ai_assistant.regime_extractor import RegimeExtractor
from ai_assistant.regime_report import build_selection_report


def test_two_articles_share_card_without_losing_observations(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a = db.add_regime('article-a', **fields, porosity_percent=3, source_page='2')
    b = db.add_regime('article-b', **fields, hardness='687 HV', source_page='7')
    c = db.add_regime('article-c', **fields, porosity_percent=3, source_page='8')
    card = regime_store.get_regime_card(db, a)
    assert {r['regime_id'] for r in card['source_candidates']} == {b, c}
    regime_store.link_sources(db, a, b, False)
    regime_store.link_sources(db, a, c, True)
    assert len(regime_store.list_regimes(db)) == 1
    card = regime_store.get_regime_card(db, b)
    assert [(r['source_page'], r['porosity_percent'], r['hardness']) for r in card['observations']] == [
        ('2', 3, ''), ('7', None, '687 HV'), ('8', 3, ''),
    ]
    rows = {r['regime_id']: r for r in db.get_all_regimes()}
    assert rows[a]['experiment_id'] == rows[c]['experiment_id'] != rows[b]['experiment_id']
    assert len(model_builder._dedupe([(a, 3, [120]), (c, 3, [120]), (b, 3, [120])], rows)) == 2
    assert regime_store.delete_unprotected_for_document(db.connection, 'article-a') == 0
    assert db.add_regime('article-a', **fields, porosity_percent=3, source_page='2') == 0
    report = build_selection_report({'method': 'HVOF', 'material': 'WC-12Co',
                                     'requirements': [], 'variants': [], 'models': []}, regime_card=card)
    doc = Document(BytesIO(report))
    assert any('article-b, стр. 7' in p.text for p in doc.paragraphs)
    regime_store.delete_regime(db, c)
    assert {r['regime_id'] for r in regime_store.get_regime_card(db, a)['observations']} == {a, b}


def test_scientific_notation_and_ambiguous_porosity(tmp_path):
    assert units.normalize_value('Ток дуги', '1.5E3 A')['value'] == 1500
    assert units.normalize_value('Ток дуги', '1 500 A')['value'] == 1500
    assert units.normalize_value('Ток дуги', '1,500 A')['issues']
    row = {'porosity_percent': 0.12, 'parameters': {'Дистанция': '120 мм'}}
    result = RegimeExtractor.postprocess_regimes([row], 'Дистанция 120 мм. Пористость 0.12.')[0]
    assert result['porosity_percent'] is None
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    db.add_regime('article', method='HVOF', coating_material='WC-12Co', **result)
    review = regime_store.review_items(db)
    assert any('долях или процентах' in reason['text'] for item in review for reason in item['reasons'])

def test_hardness_value_spread_and_load_are_separate():
    assert model_builder.hardness_details('620±35 HV0.3') == {
        'value_hv': 620, 'spread_hv': 35, 'load_label': '0.3',
    }


def test_removing_bridge_source_preserves_card_and_experiment_type(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a, b, c, d = [db.add_regime(doc, **fields) for doc in ('a', 'b', 'c', 'd')]
    regime_store.link_sources(db, a, b, True)
    regime_store.link_sources(db, a, c, True)
    regime_store.link_sources(db, a, d, False)

    # Удаление целого документа использует тот же SQL, что и одиночное удаление.
    with db.connection:
        db.connection.execute('DELETE FROM spray_regimes WHERE doc_id=?', ('a',))

    card = regime_store.get_regime_card(db, b)
    assert {r['regime_id'] for r in card['observations']} == {b, c, d}
    rows = {r['regime_id']: r for r in db.get_all_regimes()}
    assert rows[b]['experiment_id'] == rows[c]['experiment_id'] != rows[d]['experiment_id']
    assert db.connection.execute(
        'SELECT count(*) FROM regime_source_links WHERE left_id=? OR right_id=?', (a, a)
    ).fetchone()[0] == 0


def test_contradictory_experiment_links_are_rolled_back(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a, b, c = [db.add_regime(doc, **fields) for doc in ('a', 'b', 'c')]
    regime_store.link_sources(db, a, b, True)
    regime_store.link_sources(db, b, c, False)

    with pytest.raises(regime_store.StoreError, match='противоречит'):
        regime_store.link_sources(db, a, c, True)

    rows = {r['regime_id']: r for r in db.get_all_regimes()}
    assert rows[a]['experiment_id'] == rows[b]['experiment_id'] != rows[c]['experiment_id']
    assert {r['regime_id'] for r in regime_store.get_regime_card(db, c)['observations']} == {a, b, c}


def test_equivalent_units_keep_links_but_changed_conditions_remove_them(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a = db.add_regime('article-a', **fields)
    b = db.add_regime('article-b', **fields)
    regime_store.link_sources(db, a, b, True)

    regime_store.update_regime(db, a, {'parameters': {'Дистанция': '12 см'}})
    card = regime_store.get_regime_card(db, a)
    assert {r['regime_id'] for r in card['observations']} == {a, b}
    assert card['edits'][-1]['new'] == '12 см'

    regime_store.update_regime(db, a, {'parameters': {'Дистанция': '13 см'}})
    assert len(regime_store.get_regime_card(db, a)['observations']) == 1


def test_editing_bridge_keeps_remaining_observations_and_allows_confirming_their_relationship(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a, b, c = [db.add_regime(doc, **fields) for doc in ('a', 'b', 'c')]
    regime_store.link_sources(db, a, b, False)
    regime_store.link_sources(db, a, c, False)

    regime_store.update_regime(db, a, {'parameters': {'Дистанция': '13 см'}})

    assert {r['regime_id'] for r in regime_store.get_regime_card(db, b)['observations']} == {b, c}
    assert len(regime_store.get_regime_card(db, a)['observations']) == 1
    regime_store.link_sources(db, b, c, True)
    rows = {r['regime_id']: r for r in db.get_all_regimes()}
    assert rows[b]['experiment_id'] == rows[c]['experiment_id']


def test_equal_midpoints_do_not_hide_conflicting_ranges(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    fields = dict(method='HVOF', coating_material='WC-12Co', substrate_material='Сталь')
    a = db.add_regime('article-a', **fields, parameters={'Ток дуги': '550–600 А'})
    db.add_regime('article-b', **fields, parameters={'Ток дуги': '540–610 А'})
    assert regime_store.get_regime_card(db, a)['source_candidates'] == []


def test_appendix_j_document_text_to_card(tmp_path):
    import json
    from types import SimpleNamespace

    source_row = '3 | 550–600 | 40 | 10 | 12 | 2,4 | 0.12 | 620±35 HV0.3'
    context = f'Таблица 1, Run 3: {source_row}'
    page = ('APS thermal spray, 8YSZ (8 wt.% Y2O3), Inconel 718.\n'
            'ТАБЛИЦА (стр. 5)\n'
            'Run | Current (A) | Ar (slpm) | H2 (slpm) | SOD (cm) | Feed rate (kg/h) | Porosity | Hardness\n'
            + source_row)
    answer = [{
        'method': 'APS', 'coating_material': '8YSZ (8 wt.% Y2O3)', 'substrate_material': 'Inconel 718',
        'parameters': {'Current': '550–600 A', 'Расход первичного газа Ar': '40 slpm',
                       'Расход вторичного газа H2': '10 slpm', 'SOD': '12 cm', 'Feed rate': '2,4 kg/h'},
        'porosity_percent': 0.12, 'hardness': '620±35 HV0.3', 'context': context,
    }]
    extractor = RegimeExtractor(SimpleNamespace(ask=lambda *a, **kw: json.dumps(answer)))
    row, = extractor.extract_regimes([(5, page)], filename='appendix.pdf')
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    db.add_document('appendix', 'appendix.pdf', title='Приложение Ж')
    rid = db.add_regime('appendix', **row, **extractor.normalize_parameters(row['parameters']))
    card = regime_store.get_regime_card(db, rid)
    assert card['doc_title'] == 'Приложение Ж' and card['source_page'] == '5'
    assert card['context'] == context
    assert card['method'].startswith('Плазменное напыление')
    assert card['substrate_material'] == 'Inconel 718'
    params = card['params']
    assert params['Ток дуги'] == {'value': 575, 'unit': 'А'}
    assert params['Расход первичного газа'] == {'value': 40, 'unit': 'л/мин'}
    assert params['Расход вторичного газа'] == {'value': 10, 'unit': 'л/мин'}
    assert params['Дистанция напыления'] == {'value': 120, 'unit': 'мм'}
    assert params['Расход порошка'] == {'value': 40, 'unit': 'г/мин'}
    assert 'Мощность' not in params
    assert card['porosity_percent'] is None
    assert any('долях или процентах' in reason for reason in card['reasons'])
    assert card['hardness_details'] == {'value_hv': 620, 'spread_hv': 35, 'load_label': '0.3'}
