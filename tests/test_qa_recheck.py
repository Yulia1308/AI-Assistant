import io

import openpyxl
import pytest

from ai_assistant import gigachat_client, regime_store
from ai_assistant.database_manager import DatabaseManager
from ai_assistant.regime_extractor import RegimeExtractor
from tests import test_assistant_routes
from tests import test_stage3


def test_candidate_action_uses_open_observation(tmp_path):
    db = DatabaseManager(str(tmp_path / 'sources.sqlite'))
    fields = dict(method='HVOF', coating_material='WC-12Co',
                  substrate_material='Сталь', parameters={'Дистанция': '120 мм'})
    a, b, c = [db.add_regime(doc, **fields) for doc in ('a', 'b', 'c')]
    regime_store.link_sources(db, a, b, False)
    candidate, = regime_store.get_regime_card(db, a)['source_candidates']
    assert (candidate['observation_id'], candidate['regime_id']) == (a, c)
    regime_store.link_sources(db, a, c, True)
    with pytest.raises(regime_store.StoreError, match='противоречит'):
        regime_store.link_sources(db, b, c, True)


def test_article_card_and_import_use_the_same_units(tmp_path):
    db = DatabaseManager(str(tmp_path / 'units.sqlite'))
    params = {'Дистанция напыления': '12 cm', 'Расход порошка': '2,4 kg/h'}
    now = RegimeExtractor(None).normalize_parameters(params)
    assert (now['distance_mm'], now['feed_rate']) == (120, 40)
    old = db.add_regime('article', parameters=params, distance_mm=12, feed_rate=2.4)
    card = regime_store.get_regime_card(db, old)
    assert (card['distance_mm'], card['feed_rate']) == (120, 40)


def test_excel_template_and_legacy_marker_through_route():
    case = test_stage3.Routes()
    case.setUp()
    try:
        w = openpyxl.load_workbook(io.BytesIO(case.client.get('/assistant/regimes/template.xlsx').data))
        s = w.worksheets[0]
        assert s.max_row == 1
        headers = [c.value for c in s[1]]
        valid = {'Метод напыления': test_stage3.METHOD, 'Материал покрытия': test_stage3.MATERIAL, 'Пористость, %': 3}
        for data in (valid, dict(valid, Комментарий='пример, удалите строку')):
            s.append([data.get(h) for h in headers])
        buf = io.BytesIO()
        w.save(buf)
        buf.seek(0)
        res = case.client.post('/assistant/regimes/import', data={'file': (buf, 'qa55.xlsx')},
                               content_type='multipart/form-data').get_json()
        assert res['added'] == 1
        assert 'Строка 3' in res['errors'][0] and 'комментария' in res['errors'][0]
        row, = case.client.get('/assistant/regimes/table?source=own').get_json()['items']
        card = case.client.get(f"/assistant/regimes/{row['regime_id']}").get_json()['item']
        assert card['source_kind'] == 'own'
    finally:
        case.tearDown()


def test_no_key_is_reported_before_search():
    case = test_assistant_routes.Base()
    case.setUp()
    pipeline = case.ctl.get_pipeline()
    pipeline.llm_client = gigachat_client.GigaChatClient('')
    response = case.client.post('/assistant/ask', json={'question': 'Погода в Москве'}).get_json()
    assert response['needs_key'] and 'Ключ GigaChat не задан' in response['answer']
    assert not case.asked and 'conv_id' not in response
