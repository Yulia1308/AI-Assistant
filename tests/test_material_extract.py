"""Тесты извлечения свойств материала из ответа ассистента (единицы, проверки, сопоставление)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import material_extract as M  # noqa: E402


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply

    def ask(self, messages, max_tokens=0, temperature=0):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


NICKEL = {'material': 'никель', 'properties': [
    {'name': 'Плотность', 'value': 8.9, 'unit': 'г/см³', 'condition': 'при 20 °C', 'source_num': 1},
    {'name': 'Теплопроводность', 'value': '90,9', 'unit': 'Вт/(м·К)', 'condition': '', 'source_num': None},
    {'name': 'Удельная теплоёмкость', 'value': 0.444, 'unit': 'кДж/(кг·К)'},
    {'name': 'Температура плавления', 'value': 1728, 'unit': 'K'},
    {'name': 'КТР', 'value': 13.4e-6, 'unit': '1/К'},
]}


class ConvertTests(unittest.TestCase):
    def test_units_converted_to_db_units(self):
        res = M.normalize(NICKEL)
        by = {r['field']: r for r in res['rows']}
        self.assertEqual(by['density']['value'], 8900)
        self.assertAlmostEqual(by['thermal_conductivity']['value'], 90.9)
        self.assertAlmostEqual(by['heat_capacity']['value'], 444)
        self.assertAlmostEqual(by['melting_point']['value'], 1454.85, places=2)
        self.assertAlmostEqual(by['thermal_expansion_coef']['value'], 13.4, places=3)
        self.assertEqual(by['density']['source_num'], 1)
        self.assertEqual(by['density']['condition'], 'при 20 °C')
        self.assertEqual(res['skipped'], [])

    def test_unknown_unit_and_implausible_skipped(self):
        res = M.normalize({'material': 'x', 'properties': [
            {'name': 'плотность', 'value': 8900, 'unit': 'фунт/дюйм'},
            {'name': 'теплопроводность', 'value': 90000, 'unit': 'Вт/м·К'},
            {'name': 'цвет', 'value': 1, 'unit': ''},
            {'name': 'твёрдость', 'value': 'много', 'unit': 'HV'},
        ]})
        self.assertEqual(res['rows'], [])
        self.assertEqual(len(res['skipped']), 4)

    def test_duplicate_property_takes_first(self):
        res = M.normalize({'material': 'x', 'properties': [
            {'name': 'плотность', 'value': 8900, 'unit': 'кг/м³'},
            {'name': 'плотность', 'value': 9000, 'unit': 'кг/м³'}]})
        self.assertEqual(len(res['rows']), 1)
        self.assertEqual(res['rows'][0]['value'], 8900)
        self.assertEqual(len(res['skipped']), 1)


class ParseTests(unittest.TestCase):
    def test_json_with_noise(self):
        text = 'Вот результат:\n```json\n' + json.dumps(NICKEL, ensure_ascii=False) + '\n```'
        self.assertEqual(len(M.extract_material_values(FakeLLM(text), 'q', 'a')['rows']), 5)

    def test_bad_answers(self):
        for bad in ('', 'не знаю', '{сломанный json'):
            res = M.extract_material_values(FakeLLM(bad), 'q', 'a')
            self.assertEqual(res['rows'], [])
            self.assertIn('error', res)
        self.assertIn('error', M.extract_material_values(FakeLLM(RuntimeError('x')), 'q', 'a'))
        self.assertIn('error', M.extract_material_values(None, 'q', 'a'))


class MatchTests(unittest.TestCase):
    MATS = [{'material_id': 1, 'name': 'Ni'}, {'material_id': 2, 'name': 'Al'}, {'material_id': 9, 'name': 'BKHA-1B'},
            {'material_id': 8, 'name': 'C'}]

    def test_match(self):
        self.assertEqual(M.match_material('никель', self.MATS), 1)
        self.assertEqual(M.match_material('Никеля', self.MATS), 1)
        self.assertEqual(M.match_material('NI', self.MATS), 1)
        self.assertEqual(M.match_material('алюминий', self.MATS), 2)
        self.assertEqual(M.match_material('BKHA-1B', self.MATS), 9)
        self.assertIsNone(M.match_material('вольфрам', self.MATS))
        self.assertIsNone(M.match_material('chromium', self.MATS))   # одна буква «C» не должна совпадать по вхождению
        self.assertIsNone(M.match_material('', self.MATS))


if __name__ == '__main__':
    unittest.main()
