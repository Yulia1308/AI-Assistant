"""Этап 2: беседы в базе, настройки, экспорт беседы и таблиц, ответ GigaChat по согласию,
задание подбора словами, советник по результату."""
import io
import os
import sqlite3
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import advisor, answer_export, conversation_store as CS, dialog  # noqa: E402
from ai_assistant import reference as REF, regime_selector as S, task_parser as TP  # noqa: E402
from tests.test_regime_selector import METHOD, MATERIAL, clean_regimes  # noqa: E402


class FakeLLM:
    def __init__(self, reply=None, fail=False):
        self.reply, self.fail, self.prompts = reply, fail, []

    def ask(self, messages, max_tokens=0, temperature=0):
        self.prompts.append(messages[0]['content'])
        if self.fail:
            raise RuntimeError('нет связи')
        return self.reply(messages[0]['content']) if callable(self.reply) else self.reply


class ConversationStore(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')

    def test_chain_saved_and_reopened(self):
        cid = CS.create_conversation(self.con)
        CS.add_message(self.con, cid, 'user', 'Как дистанция влияет на пористость?')
        CS.add_message(self.con, cid, 'assistant', 'Ответ 1', origin='articles', sources=[{'citation': 'Статья'}])
        CS.add_message(self.con, cid, 'user', 'А на твёрдость?', standalone_question='Как дистанция влияет на твёрдость?')
        CS.add_message(self.con, cid, 'assistant', 'Ответ 2', origin='gigachat')
        conv = CS.get_conversation(self.con, cid)
        self.assertEqual(len(conv['messages']), 4)
        self.assertEqual(conv['title'], 'Как дистанция влияет на пористость?')
        self.assertEqual(conv['messages'][3]['origin'], 'gigachat')
        self.assertEqual(conv['messages'][1]['sources'][0]['citation'], 'Статья')
        turns = CS.history_turns(self.con, cid)
        self.assertEqual(turns[-1]['q'], 'Как дистанция влияет на твёрдость?')

    def test_history_limit_from_settings(self):
        cid = CS.create_conversation(self.con)
        for i in range(8):
            CS.add_message(self.con, cid, 'user', f'вопрос {i}')
            CS.add_message(self.con, cid, 'assistant', f'ответ {i}', origin='articles')
        self.assertEqual(len(CS.history_turns(self.con, cid)), 5)
        CS.save_settings(self.con, {'history_turns': 7})
        self.assertEqual(len(CS.history_turns(self.con, cid)), 7)

    def test_rename_delete_list(self):
        cid = CS.create_conversation(self.con)
        CS.add_message(self.con, cid, 'user', 'Вопрос')
        CS.rename(self.con, cid, 'Мой разговор')
        self.assertEqual(CS.list_conversations(self.con)[0]['title'], 'Мой разговор')
        with self.assertRaises(CS.ConversationError):
            CS.rename(self.con, cid, '  ')
        CS.delete(self.con, cid)
        self.assertEqual(CS.list_conversations(self.con), [])
        with self.assertRaises(CS.ConversationError):
            CS.get_conversation(self.con, cid)

    def test_assistant_message_needs_origin(self):
        cid = CS.create_conversation(self.con)
        with self.assertRaises(CS.ConversationError):
            CS.add_message(self.con, cid, 'assistant', 'текст')

    def test_settings_validation(self):
        self.assertTrue(CS.get_settings(self.con)['general_enabled'])
        CS.save_settings(self.con, {'general_enabled': False})
        self.assertFalse(CS.get_settings(self.con)['general_enabled'])
        for bad in (0, 11, 'abc'):
            with self.assertRaises(CS.ConversationError):
                CS.save_settings(self.con, {'history_turns': bad})


class Exports(unittest.TestCase):
    TABLE = 'Сводка\n\n| Параметр | Значение |\n| --- | --- |\n| Дистанция, мм | 120 |\n| Ток, А | 400 |\n\nКонец'

    def test_extract_tables(self):
        t = answer_export.extract_tables(self.TABLE)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0][0], ['Параметр', 'Значение'])
        self.assertEqual(len(t[0]), 3)

    def test_word_has_table(self):
        from docx import Document
        data = answer_export.build_answer_docx('Вопрос', self.TABLE)
        self.assertEqual(len(Document(io.BytesIO(data)).tables), 1)

    def test_excel(self):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(answer_export.build_tables_xlsx(self.TABLE)))
        ws = wb['Таблица 1']
        self.assertEqual(ws['A2'].value, 'Дистанция, мм')
        self.assertEqual(ws['B2'].value, 120)
        with self.assertRaises(ValueError):
            answer_export.build_tables_xlsx('таблиц нет')

    def test_conversation_docx_marks_origin(self):
        from docx import Document
        msgs = [{'role': 'user', 'text': 'Вопрос 1'},
                {'role': 'assistant', 'text': 'Ответ из статей', 'origin': 'articles', 'sources': [{'citation': 'Источник А'}]},
                {'role': 'user', 'text': 'Вопрос 2'},
                {'role': 'assistant', 'text': 'Ответ GigaChat', 'origin': 'gigachat'}]
        doc = Document(io.BytesIO(answer_export.build_conversation_docx('Беседа', msgs)))
        text = '\n'.join(p.text for p in doc.paragraphs)
        self.assertIn('Вопрос 2', text)
        self.assertIn('Источник А', text)
        self.assertIn(answer_export.GENERAL_NOTE, text)


class GeneralAnswer(unittest.TestCase):
    def test_offer_only_on_topic(self):
        self.assertTrue(dialog.should_offer_general({'answer': 'В найденных источниках этого нет.'}))
        self.assertFalse(dialog.should_offer_general({'answer': 'В найденных источниках этого нет.', 'off_topic': True}))
        self.assertFalse(dialog.should_offer_general({'answer': 'Пористость зависит от дистанции [1].'}))

    def test_general_answer_has_no_source_numbers(self):
        text = dialog.general_answer(FakeLLM('Пористость снижается с ростом температуры [1] и [2, 3].'), 'вопрос')
        self.assertNotRegex(text, r'\[\d')

    def test_followup_rewritten(self):
        llm = FakeLLM('Как дистанция влияет на твёрдость покрытия?')
        hist = [{'q': 'Как дистанция влияет на пористость?', 'a': 'ответ'}]
        self.assertEqual(dialog.standalone_question(llm, hist, 'А на твёрдость?'),
                         'Как дистанция влияет на твёрдость покрытия?')


def _groups():
    props = [{'field': 'porosity_percent'}, {'field': 'hardness'}]
    return [{'method': METHOD, 'material': 'ПР-НХ16СР3', 'properties': props}]


class TaskText(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        REF.ensure_reference_tables(self.con)
        REF.seed(self.con)

    def parse(self, text, llm=None):
        return TP.parse_task(llm, self.con, text, _groups())

    def check(self, p, op_por, val_por, op_hv=None, val_hv=None):
        by = {r['field']: r for r in p['requirements']}
        self.assertEqual((by['porosity_percent']['op'], by['porosity_percent']['value']), (op_por, val_por))
        if op_hv:
            self.assertEqual((by['hardness']['op'], by['hardness']['value']), (op_hv, val_hv))

    def test_rules_example_from_plan(self):
        p = self.parse('Нужно покрытие из ПР-НХ16СР3 плазменным напылением, пористость не более 5 %, твёрдость не ниже 600 HV')
        self.assertEqual(p['source'], 'rules')
        self.assertEqual(p['material']['value'], 'ПР-НХ16СР3')
        self.assertEqual(p['method']['value'], METHOD)
        self.check(p, '<=', 5.0, '>=', 600.0)
        self.assertTrue(p['ready'])

    def test_llm_json_used(self):
        llm = FakeLLM('{"material":"ПР-НХ16СР3","method":"APS","requirements":[{"property":"porosity_percent","op":"<=","value":3,"unit":"%"},{"property":"hardness","op":">=","value":650,"unit":"HV"}]}')
        p = self.parse('любой текст', llm)
        self.assertEqual(p['source'], 'llm')
        self.assertEqual(p['method']['value'], METHOD)
        self.check(p, '<=', 3.0, '>=', 650.0)

    def test_garbage_llm_falls_back_to_rules(self):
        p = self.parse('ПР-НХ16СР3, пористость до 4 %, твёрдость от 500 HV, APS', FakeLLM('не знаю'))
        self.assertEqual(p['source'], 'rules')
        self.check(p, '<=', 4.0, '>=', 500.0)

    def test_unknown_material_flagged(self):
        p = self.parse('покрытие из Бетонит-77 плазменным напылением, пористость не более 5 %')
        self.assertNotEqual(p['material']['value'], 'Бетонит-77')
        self.assertEqual(p['material']['status'], 'warn')     # не найден в справочнике, предложен единственный с моделями
        self.assertIn('Проверьте', p['material']['message'])

    def test_missing_method_and_material_offers_only_group_with_models(self):
        p = self.parse('пористость не более 3 % и твёрдость не менее 650 HV')
        self.assertEqual(p['method']['value'], METHOD)
        self.assertEqual(p['method']['status'], 'warn')
        self.assertTrue(p['ready'])

    def test_unknown_unit_and_missing_model(self):
        p = self.parse('ПР-НХ16СР3 плазменным напылением, прочность сцепления не менее 40 МПа')
        by = p['requirements'][0]
        self.assertEqual(by['status'], 'error')           # для группы нет модели прочности
        self.assertFalse(p['ready'])

    def test_no_requirements_is_an_error_to_show(self):
        p = self.parse('сделайте что-нибудь хорошее')
        self.assertFalse(p['ready'])


class Advisor(unittest.TestCase):
    def setUp(self):
        self.rows = clean_regimes()
        self.result = S.advise(self.rows, METHOD, MATERIAL, [
            {'field': 'porosity_percent', 'op': '<=', 'value': 8.5}, {'field': 'hardness', 'op': '>=', 'value': 600}])
        self.final = S.final_table(self.result)
        self.variant = self.final['variant']

    def test_whatif_number_matches_model(self):
        w = advisor.whatif(self.result, 'Что будет, если увеличить ток дуги на 20?', self.variant)
        self.assertTrue(w['ok'])
        v = next(x for x in self.result['variants'] if x['number'] == self.variant)
        cur = next(p['value'] for p in v['params'] if p['key'] == 'Ток дуги')
        if cur + 20 <= self.result['param_ranges']['Ток дуги']['max']:
            hard = next(r for r in w['forecasts'] if r['name'] == 'Твёрдость')
            self.assertAlmostEqual(hard['after'] - hard['before'], 0.5 * 20, places=1)   # твёрдость = 400 + 0.5*ток + ...
        else:
            self.assertFalse(w['ok'])

    def test_whatif_unknown_parameter(self):
        w = advisor.whatif(self.result, 'Что будет, если увеличить температуру на 20 °C?', self.variant)
        self.assertFalse(w['ok'])
        self.assertIn('нет в моделях', w['reason'])

    def test_answer_uses_calculation_and_flags_foreign_numbers(self):
        reply = lambda prompt: 'Выбран вариант 1. Прогноз пористости ' + f'{self.result["variants"][0]["checks"][0]["forecast"]:g}' + ', но при 777 °C всё иначе.'
        out = advisor.ask(FakeLLM(reply), self.result, self.final, 'Почему такая дистанция?', self.variant)
        self.assertIn('777', out['unverified_numbers'])
        self.assertIn('Внимание', out['answer'])

    def test_clean_answer_has_no_flags(self):
        reply = lambda prompt: 'R² модели пористости ' + str(self.result['models'][0]['r2']) + '.'
        out = advisor.ask(FakeLLM(reply), self.result, self.final, 'Насколько доверять прогнозу?', self.variant)
        self.assertEqual(out['unverified_numbers'], [])

    def test_prompt_contains_calculated_data_and_rule(self):
        llm = FakeLLM('Ответ.')
        advisor.ask(llm, self.result, self.final, 'Почему такая дистанция?', self.variant)
        self.assertIn('Если нужного числа в данных нет', llm.prompts[0])
        self.assertIn(self.result['models'][0]['equation'], llm.prompts[0])

    def test_fallback_without_llm_gives_whatif_numbers(self):
        out = advisor.ask(FakeLLM(fail=True), self.result, self.final, 'Что будет, если уменьшить ток дуги на 10?', self.variant)
        self.assertFalse(out['from_llm'])
        self.assertTrue(out['whatif'])

    def test_unavailable_advisor_message(self):
        out = advisor.ask(None, self.result, self.final, 'Почему такая дистанция?', self.variant)
        self.assertIn('недоступен', out['answer'])


if __name__ == '__main__':
    unittest.main()
