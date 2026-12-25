"""История подборов, Word-отчёт, итоговая таблица с источниками и маршруты нового подбора."""
import io
import os
import sqlite3
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import regime_selector as S  # noqa: E402
from ai_assistant import selection_store as ST  # noqa: E402
from ai_assistant.regime_report import build_selection_report  # noqa: E402
from tests.test_regime_selector import METHOD, MATERIAL, clean_regimes  # noqa: E402
from tests.test_material_routes import _load_controller  # noqa: E402

REQS = [{'field': 'porosity_percent', 'op': '<=', 'value': 8.5}, {'field': 'hardness', 'op': '>=', 'value': 600}]


class StoreAndReport(unittest.TestCase):
    def setUp(self):
        self.rows = clean_regimes()
        self.con = sqlite3.connect(':memory:')
        self.result = S.advise(self.rows, METHOD, MATERIAL, REQS)

    def test_save_open_list(self):
        sid = ST.save(self.con, self.result, self.result['requirements'], self.rows)
        got = ST.get(self.con, sid, self.rows)
        self.assertFalse(got['stale'])
        self.assertEqual(got['result']['method'], METHOD)
        items = ST.list_selections(self.con)
        self.assertEqual(len(items), 1)
        self.assertIn('≤', items[0]['summary'])

    def test_stale_after_data_change(self):
        sid = ST.save(self.con, self.result, self.result['requirements'], self.rows)
        self.rows[0]['porosity_percent'] += 0.05
        got = ST.get(self.con, sid, self.rows)
        self.assertTrue(got['stale'])
        ST.replace_result(self.con, sid, S.advise(self.rows, METHOD, MATERIAL, REQS), self.rows)
        self.assertFalse(ST.get(self.con, sid, self.rows)['stale'])

    def test_missing_and_delete(self):
        with self.assertRaises(ST.SelectionError):
            ST.get(self.con, 99)
        sid = ST.save(self.con, self.result, self.result['requirements'], self.rows)
        ST.delete(self.con, sid)
        self.assertEqual(ST.list_selections(self.con), [])

    def test_final_table_has_source_for_every_row(self):
        t = S.final_table(self.result)
        self.assertTrue(t['rows'])
        for name, value, source in t['rows']:
            self.assertTrue(source, name)
        self.assertTrue(any('Прогноз модели' in r[2] for r in t['rows']))

    def test_word_report(self):
        from docx import Document
        data = build_selection_report(self.result, None, None, [{'title': 'Статья 1', 'page': '5', 'own': False}])
        doc = Document(io.BytesIO(data))
        text = '\n'.join(p.text for p in doc.paragraphs)
        self.assertIn('Итоговый режим', text)
        self.assertIn('Статья 1', text)
        self.assertGreaterEqual(len(doc.tables), 3)

    def test_word_report_unreachable(self):
        res = S.advise(self.rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 1},
                                                      {'field': 'hardness', 'op': '>=', 'value': 5000}])
        self.assertFalse(res['feasible'])
        data = build_selection_report(res)
        self.assertGreater(len(data), 1000)


class Routes(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        self.ctl = _load_controller()
        self.rows = clean_regimes()
        con = sqlite3.connect(':memory:', check_same_thread=False)
        db = types.SimpleNamespace(get_all_regimes=lambda: self.rows, connection=con,
                                   get_document=lambda d: {'title': 'Статья ' + d})
        self.ctl.get_pipeline = lambda: types.SimpleNamespace(db=db)
        app = Flask(__name__)
        app.register_blueprint(self.ctl.assistant_bp)
        self.client = app.test_client()

    def post(self, **kw):
        body = {'method': METHOD, 'material': MATERIAL, 'requirements': REQS}
        body.update(kw)
        return self.client.post('/assistant/regimes/select/advise', json=body)

    def test_groups(self):
        r = self.client.get('/assistant/regimes/select/groups').get_json()
        self.assertEqual(r['groups'][0]['material'], MATERIAL)

    def test_advise_history_open_plot_export(self):
        r = self.post()
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        sid = data['id']
        self.assertTrue(data['final']['rows'])
        self.assertTrue(data['sources'])
        self.assertEqual(len(self.client.get('/assistant/regimes/select/history').get_json()['items']), 1)
        opened = self.client.get(f'/assistant/regimes/select/{sid}').get_json()
        self.assertFalse(opened['stale'])
        png = self.client.get(f'/assistant/regimes/select/{sid}/plot.png?field=hardness')
        self.assertEqual(png.status_code, 200)
        self.assertEqual(png.mimetype, 'image/png')
        doc = self.client.get(f'/assistant/regimes/select/{sid}/export.docx')
        self.assertEqual(doc.status_code, 200)
        self.assertEqual(doc.data[:2], b'PK')

    def test_stale_and_recalc(self):
        sid = self.post().get_json()['id']
        self.rows[3]['porosity_percent'] += 0.05
        self.assertTrue(self.client.get(f'/assistant/regimes/select/{sid}').get_json()['stale'])
        from docx import Document
        response = self.client.get(f'/assistant/regimes/select/{sid}/export.docx')
        self.assertEqual(response.status_code, 200)
        report = Document(io.BytesIO(response.data))
        self.assertTrue(any('Данные изменились после подбора' in p.text for p in report.paragraphs))
        self.assertFalse(report.inline_shapes)
        r = self.client.post(f'/assistant/regimes/select/{sid}/recalc')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.client.get(f'/assistant/regimes/select/{sid}').get_json()['stale'])

    def test_errors(self):
        self.assertEqual(self.post(requirements=[]).status_code, 400)
        self.assertEqual(self.client.post('/assistant/regimes/select/advise', json={}).status_code, 400)
        self.assertEqual(self.client.get('/assistant/regimes/select/999').status_code, 404)

    def test_variant_switch(self):
        sid = self.post().get_json()['id']
        r = self.client.post(f'/assistant/regimes/select/{sid}/variant', json={'variant': 2})
        self.assertEqual(r.get_json()['final']['variant'], 2)
        self.assertEqual(self.client.post(f'/assistant/regimes/select/{sid}/variant', json={'variant': 77}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
