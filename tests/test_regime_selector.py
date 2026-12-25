"""Тесты подбора режима по моделям: любое число требований, «не более/не менее», недостижимо, диапазон данных."""
import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import model_builder as MB  # noqa: E402
from ai_assistant import regime_advisor  # noqa: E402
from ai_assistant import regime_selector as S  # noqa: E402

METHOD, MATERIAL = 'Плазменное напыление (атмосферное)', 'Материал А'


def mk(rid, d, i, porosity, hardness, material=MATERIAL, extra=None):
    params = {'Дистанция напыления': (d, 'мм'), 'Ток дуги': (i, 'А')}
    params.update(extra or {})
    norm = {k: {'key': k, 'value': v, 'unit': u, 'kind': 'exact', 'issues': []} for k, (v, u) in params.items()}
    return {'regime_id': rid, 'doc_id': 'doc1', 'source_page': '5', 'method': METHOD, 'coating_material': material,
            'substrate_material': 'Сталь', 'params_norm_json': json.dumps(norm),
            'porosity_percent': porosity, 'hardness': f'{hardness:g} HV' if hardness is not None else ''}


def clean_regimes():
    rows, rid = [], 0
    for d in (100, 130, 160, 190, 220):
        for i in (300, 400, 500, 600):
            rid += 1
            rows.append(mk(rid, d, i, round(10 - 0.02 * d + 0.005 * i, 6), 400 + 0.5 * i + 0.1 * d))
    return rows


class SelectorTest(unittest.TestCase):
    def setUp(self):
        self.rows = clean_regimes()

    def advise(self, reqs, **kw):
        return S.advise(self.rows, METHOD, MATERIAL, reqs, **kw)

    def test_not_more_requirement(self):
        r = self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 8}])
        self.assertTrue(r['feasible'])
        for v in r['variants']:
            if v['feasible']:
                self.assertLessEqual(v['checks'][0]['forecast'], 8 + 1e-9)

    def test_not_less_requirement(self):
        r = self.advise([{'field': 'hardness', 'op': '>=', 'value': 650}])
        self.assertTrue(r['feasible'])
        self.assertGreaterEqual(r['variants'][0]['checks'][0]['forecast'], 650 - 1e-9)

    def test_two_compatible_requirements_give_at_least_three_variants(self):
        r = self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 8.5},
                         {'field': 'hardness', 'op': '>=', 'value': 600}])
        self.assertTrue(r['feasible'])
        self.assertGreaterEqual(len(r['variants']), 3)
        self.assertTrue(all(c['ok'] for c in r['variants'][0]['checks']))
        marked = [v for v in r['variants'] if not v['feasible']]
        for v in marked:
            self.assertIn('Нереализуем', v['infeasible_reason'])

    def test_contradicting_requirements_are_unreachable(self):
        # низкая пористость требует большой дистанции и малого тока, высокая твёрдость - большого тока
        r = self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 7.3},
                         {'field': 'hardness', 'op': '>=', 'value': 700}])
        self.assertFalse(r['feasible'])
        self.assertIn('Недостижимо', r['unreachable_reason'])
        self.assertIn('Не выполняется', r['unreachable_reason'])
        self.assertFalse(r['variants'][0]['feasible'])

    def test_never_leaves_the_data_range(self):
        r = self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 8}])
        for v in r['variants']:
            for p in v['params']:
                rng = r['param_ranges'][p['key']]
                self.assertGreaterEqual(p['value'], rng['min'] - 1e-6)
                self.assertLessEqual(p['value'], rng['max'] + 1e-6)

    def test_nearest_real_regime_has_same_method_and_material(self):
        # режим другого материала лежит ближе всего к оптимуму, но выбираться не должен
        other = mk(999, 220, 300, 1.0, 900, material='Материал Б')
        rows = self.rows + [other]
        r = S.advise(rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 8.5}])
        sim = r['variants'][0]['similar_real_regime']
        self.assertIsNotNone(sim)
        self.assertNotEqual(sim['regime_id'], 999)
        self.assertEqual(sim['doc_id'], 'doc1')

    def test_nearest_regime_respects_substrate_when_given(self):
        rows = self.rows + [dict(mk(1000, 160, 450, 5.0, 650), substrate_material='Титан')]
        r = S.advise(rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 8.5}], substrate='Титан')
        self.assertEqual(r['variants'][0]['similar_real_regime']['regime_id'], 1000)

    def test_risky_models_are_blocked_unless_allowed(self):
        rnd = random.Random(1)
        rows = []
        rid = 0
        for d in (100, 130, 160, 190, 220):
            for i in (300, 400, 500):
                rid += 1
                rows.append(mk(rid, d, i, rnd.uniform(1, 12), 400 + rnd.uniform(-80, 80)))
        with self.assertRaises(regime_advisor.AdvisorError) as ctx:
            S.advise(rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 5}])
        self.assertIn('высоким риском', str(ctx.exception))
        r = S.advise(rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 5}], allow_risky=True)
        self.assertTrue(any('высоким риском' in w for w in r['warnings']))

    def test_input_validation(self):
        with self.assertRaises(regime_advisor.AdvisorError):
            self.advise([])
        with self.assertRaises(regime_advisor.AdvisorError):
            self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 'abc'}])
        with self.assertRaises(regime_advisor.AdvisorError):
            self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 5},
                         {'field': 'porosity_percent', 'op': '>=', 'value': 1}])

    def test_final_table_has_source_for_every_value(self):
        r = self.advise([{'field': 'porosity_percent', 'op': '<=', 'value': 8.5},
                         {'field': 'hardness', 'op': '>=', 'value': 600}])
        table = S.final_table(r)
        self.assertTrue(table['rows'])
        for name, value, source in table['rows']:
            self.assertTrue(source, f'у значения «{name}» нет источника')
        texts = [row[2] for row in table['rows']]
        self.assertTrue(any('Задание' in t for t in texts))
        self.assertTrue(any('Подбор по модели' in t for t in texts))
        self.assertTrue(any('Ближайший реальный режим' in t for t in texts))

    def test_value_from_nearest_regime_when_parameter_was_not_modeled(self):
        rows = [mk(r['regime_id'], 0, 0, 0, 0) for r in self.rows[:0]]
        base = clean_regimes()
        rows = []
        for r in base:
            norm = json.loads(r['params_norm_json'])
            norm['Температура частиц'] = {'key': 'Температура частиц', 'value': 2100.0, 'unit': '°C', 'kind': 'exact', 'issues': []}
            r = dict(r, params_norm_json=json.dumps(norm))
            rows.append(r)
        res = S.advise(rows, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 8.5}])
        table = S.final_table(res)
        temp_rows = [row for row in table['rows'] if row[0] == 'Температура частиц']
        self.assertEqual(len(temp_rows), 1)
        self.assertIn('Ближайший реальный режим', temp_rows[0][2])


if __name__ == '__main__':
    unittest.main()
