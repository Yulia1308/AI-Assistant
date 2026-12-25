"""Маршруты этапа 2 с заглушками вместо GigaChat и поиска по статьям."""
import os
import sqlite3
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask  # noqa: E402

from ai_assistant import reference as REF  # noqa: E402
from tests.test_material_routes import _load_controller  # noqa: E402
from tests.test_regime_selector import METHOD, MATERIAL, clean_regimes  # noqa: E402

NO_ANSWER = 'В найденных источниках этого нет.'


class FakeLLM:
    def __init__(self):
        self.reply = 'Как дистанция влияет на твёрдость покрытия?'

    def ask(self, messages, max_tokens=0, temperature=0):
        return self.reply


class Base(unittest.TestCase):
    def setUp(self):
        self.ctl = _load_controller()
        con = sqlite3.connect(':memory:', check_same_thread=False)
        REF.ensure_reference_tables(con)
        REF.seed(con)
        self.rows = clean_regimes()
        self.asked = []
        self.llm = FakeLLM()
        self.pipe_result = {'answer': 'Пористость зависит от дистанции [1].', 'sources': [{'source_num': 1, 'citation': 'Статья А'}],
                            'figures': []}

        def pipe_ask(q, n_context_chunks=10):
            self.asked.append(q)
            return dict(self.pipe_result)

        db = types.SimpleNamespace(get_all_regimes=lambda: self.rows, connection=con,
                                   get_document=lambda d: {'title': 'Статья ' + d})
        pipe = types.SimpleNamespace(db=db, llm_client=self.llm, ask=pipe_ask)
        self.ctl.get_pipeline = lambda: pipe
        self.ctl._over_limit = lambda sid: False
        app = Flask(__name__)
        app.secret_key = 'x'
        app.register_blueprint(self.ctl.assistant_bp)
        self.client = app.test_client()

    def ask(self, q, **kw):
        return self.client.post('/assistant/ask', json=dict(question=q, **kw)).get_json()


class Conversations(Base):
    def test_chain_follow_up_and_reopen(self):
        r1 = self.ask('Как дистанция влияет на пористость?')
        cid = r1['conv_id']
        r2 = self.ask('А на твёрдость?', conv_id=cid)
        self.assertEqual(r2['conv_id'], cid)
        self.assertEqual(r2['standalone_question'], 'Как дистанция влияет на твёрдость покрытия?')
        self.assertEqual(self.asked[-1], 'Как дистанция влияет на твёрдость покрытия?')   # поиск идёт по полному вопросу
        conv = self.client.get(f'/assistant/conversations/{cid}').get_json()
        self.assertEqual(len(conv['messages']), 4)
        self.assertEqual(conv['messages'][2]['standalone_question'], 'Как дистанция влияет на твёрдость покрытия?')
        self.assertEqual(self.client.get('/assistant/conversations').get_json()['items'][0]['questions'], 2)

    def test_rename_delete_export(self):
        cid = self.ask('Что влияет на пористость?')['conv_id']
        self.assertEqual(self.client.post(f'/assistant/conversations/{cid}/rename', json={'title': 'Пористость'}).status_code, 200)
        self.assertEqual(self.client.post(f'/assistant/conversations/{cid}/rename', json={'title': ''}).status_code, 400)
        doc = self.client.get(f'/assistant/conversations/{cid}/export.docx')
        self.assertEqual(doc.data[:2], b'PK')
        self.client.post(f'/assistant/conversations/{cid}/delete')
        self.assertEqual(self.client.get(f'/assistant/conversations/{cid}').status_code, 404)

    def test_tables_to_excel(self):
        ok = self.client.post('/assistant/export_tables', json={'answer': '| a | b |\n| - | - |\n| 1 | 2 |'})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.post('/assistant/export_tables', json={'answer': 'без таблиц'}).status_code, 400)


class GigaChatByConsent(Base):
    def test_offer_and_answer_after_yes(self):
        self.pipe_result = {'answer': NO_ANSWER, 'sources': [], 'figures': []}
        r = self.ask('Какова оптимальная дисперсность порошка?')
        self.assertTrue(r['offer_general'])
        self.assertEqual(len(r['sources']), 0)
        self.llm.reply = 'Обычно 20-60 мкм [1].'
        g = self.client.post('/assistant/ask_general', json={'question': 'Какова оптимальная дисперсность порошка?',
                                                             'conv_id': r['conv_id']}).get_json()
        self.assertTrue(g['general'])
        self.assertNotIn('[1]', g['answer'])
        self.assertEqual(g['sources'], [])
        conv = self.client.get(f'/assistant/conversations/{r["conv_id"]}').get_json()
        self.assertEqual(conv['messages'][-1]['origin'], 'gigachat')

    def test_no_offer_off_topic(self):
        self.pipe_result = {'answer': NO_ANSWER, 'sources': [], 'figures': [], 'off_topic': True}
        self.assertFalse(self.ask('What is the capital of France?')['offer_general'])

    def test_disabled_in_settings(self):
        self.client.post('/assistant/settings', json={'general_enabled': False})
        self.pipe_result = {'answer': NO_ANSWER, 'sources': [], 'figures': []}
        self.assertFalse(self.ask('Вопрос по теме')['offer_general'])
        self.assertEqual(self.client.post('/assistant/ask_general', json={'question': 'Вопрос'}).status_code, 403)

    def test_settings_validation(self):
        self.assertEqual(self.client.post('/assistant/settings', json={'history_turns': 99}).status_code, 400)
        self.assertEqual(self.client.post('/assistant/settings', json={'history_turns': 6}).get_json()['history_turns'], 6)


class TaskAndAdvisor(Base):
    TASK = 'Нужно покрытие из ПР-НХ16СР3 плазменным напылением, пористость не более 9 %, твёрдость не ниже 600 HV'

    def test_parse_then_advise_then_ask(self):
        self.llm.reply = 'не json'
        rows = [dict(r, coating_material='ПР-НХ16СР3') for r in self.rows]
        self.rows[:] = rows
        p = self.client.post('/assistant/regimes/task/parse', json={'text': self.TASK}).get_json()
        self.assertTrue(p['ready'], p)
        body = {'method': p['method']['value'], 'material': p['material']['value'], 'allow_risky': False,
                'requirements': [{'field': r['field'], 'op': r['op'], 'value': r['value']} for r in p['requirements']]}
        adv = self.client.post('/assistant/regimes/select/advise', json=body).get_json()
        sid = adv['id']
        self.llm.reply = 'Дистанция выбрана из-за запаса по пористости.'
        a = self.client.post(f'/assistant/regimes/select/{sid}/ask', json={'question': 'Почему такая дистанция?'}).get_json()
        self.assertIn('Дистанция', a['answer'])
        w = self.client.post(f'/assistant/regimes/select/{sid}/ask', json={'question': 'Что будет, если увеличить ток дуги на 10?'}).get_json()
        self.assertTrue(w['whatif'])
        opened = self.client.get(f'/assistant/regimes/select/{sid}').get_json()
        self.assertEqual(len(opened['advisor_dialog']), 2)

    def test_reference_tasks_require_separate_confirmation(self):
        self.llm.reply = 'не json'
        self.rows[:] = [dict(r, coating_material='ПР-НХ16СР3') for r in self.rows]
        cases = [
            (self.TASK, [('porosity_percent', '<=', 9), ('hardness', '>=', 600)]),
            ('ПР-НХ16СР3, плазменное напыление, пористость не более 8,5 %',
             [('porosity_percent', '<=', 8.5)]),
            ('Для ПР-НХ16СР3 плазменное напыление, твёрдость не менее 650 HV',
             [('hardness', '>=', 650)]),
        ]
        for task, expected in cases:
            with self.subTest(task=task):
                parsed = self.client.post('/assistant/regimes/task/parse', json={'text': task}).get_json()
                self.assertTrue(parsed['ready'], parsed)
                self.assertEqual(parsed['material']['value'], 'ПР-НХ16СР3')
                self.assertEqual(parsed['method']['value'], METHOD)
                self.assertEqual([(r['field'], r['op'], r['value']) for r in parsed['requirements']], expected)
        self.assertEqual(self.client.get('/assistant/regimes/select/history').get_json()['items'], [])

    def test_parse_empty_text(self):
        self.assertEqual(self.client.post('/assistant/regimes/task/parse', json={'text': ' '}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
