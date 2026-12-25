"""Тесты подбора режима под несколько требований (regime_advisor) и выгрузки в Word."""
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import regime_advisor as A  # noqa: E402

GROUP = 'плазменное напыление | Материал А'


def _model(coeffs, r2=0.9, n=9, exact=False):
    return {'coeffs': coeffs, 'r2': r2, 'n_points': n, 'is_exact_fit': exact,
            'distance_range': (100.0, 200.0), 'temperature_range': (1000.0, 2000.0)}


class FakeRegression:
    """Пористость растёт с температурой и падает с дистанцией; твёрдость наоборот по температуре."""

    def __init__(self):
        self.multivariate_models = {
            f'{GROUP} -> пористость (%)': _model([-0.02, 0.004, 0.0]),   # 100/1000 -> 2.0 ; 200/2000 -> 4.0
            f'{GROUP} -> твёрдость': _model([0.0, 0.5, 100.0]),           # 600 .. 1100
        }


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        self.rr = FakeRegression()

    def test_groups(self):
        g = A.list_groups(self.rr)
        self.assertEqual(len(g), 1)
        self.assertEqual({p['field'] for p in g[0]['properties']}, {'porosity_percent', 'hardness'})

    def test_two_requirements_feasible(self):
        r = A.advise(self.rr, GROUP, [
            {'field': 'porosity_percent', 'op': '<=', 'value': 3},
            {'field': 'hardness', 'op': '>=', 'value': 800}])
        self.assertTrue(r['feasible'])
        best = r['variants'][0]
        self.assertTrue(best['feasible'])
        for c in best['checks']:
            self.assertTrue(c['ok'])
        self.assertLessEqual(best['checks'][0]['forecast'], 3 + 1e-9)
        self.assertGreaterEqual(best['checks'][1]['forecast'], 800 - 1e-9)

    def test_unreachable(self):
        # твёрдость >= 1000 требует температуры >= 1800, при этом пористость там > 2.8
        r = A.advise(self.rr, GROUP, [
            {'field': 'porosity_percent', 'op': '<=', 'value': 1},
            {'field': 'hardness', 'op': '>=', 'value': 1000}])
        self.assertFalse(r['feasible'])
        self.assertIn('Недостижимо', r['unreachable_reason'])
        self.assertFalse(r['variants'][0]['feasible'])

    def test_infeasible_variant_is_marked(self):
        r = A.advise(self.rr, GROUP, [
            {'field': 'porosity_percent', 'op': '<=', 'value': 3}])
        bad = [v for v in r['variants'] if not v['feasible']]
        self.assertTrue(bad)
        self.assertIn('Нереализуем', bad[0]['infeasible_reason'])
        self.assertLessEqual(len(r['variants']), A.MAX_VARIANTS)
        # допустимые варианты идут первыми
        flags = [v['feasible'] for v in r['variants']]
        self.assertEqual(flags, sorted(flags, reverse=True))

    def test_ge_and_le_direction(self):
        r = A.advise(self.rr, GROUP, [{'field': 'hardness', 'op': '>=', 'value': 900}])
        for v in r['variants']:
            self.assertEqual(v['feasible'], v['checks'][0]['forecast'] >= 900 - 1e-9)

    def test_sensitivity(self):
        r = A.advise(self.rr, GROUP, [{'field': 'porosity_percent', 'op': '<=', 'value': 3}])
        s = r['variants'][0]['sensitivity'][0]
        self.assertAlmostEqual(s['per_mm'], -0.02)
        self.assertAlmostEqual(s['per_degC'], 0.004)

    def test_weak_model_warnings(self):
        self.rr.multivariate_models[f'{GROUP} -> твёрдость'] = _model([0, 0.5, 100], r2=0.2, n=3, exact=True)
        r = A.advise(self.rr, GROUP, [{'field': 'hardness', 'op': '>=', 'value': 700}])
        text = ' '.join(r['warnings'])
        self.assertIn('точная подгонка', text)
        self.assertIn('слабая зависимость', text)

    def test_input_errors(self):
        with self.assertRaises(A.AdvisorError):
            A.advise(self.rr, GROUP, [])
        with self.assertRaises(A.AdvisorError):
            A.advise(self.rr, GROUP, [{'field': 'hardness', 'op': '=', 'value': 1}])
        with self.assertRaises(A.AdvisorError):
            A.advise(self.rr, GROUP, [{'field': 'hardness', 'op': '>=', 'value': 'abc'}])
        with self.assertRaises(A.AdvisorError):
            A.advise(self.rr, GROUP, [{'field': 'hardness', 'op': '>=', 'value': 1},
                                      {'field': 'hardness', 'op': '<=', 'value': 5}])
        with self.assertRaises(A.AdvisorError):
            A.advise(self.rr, GROUP, [{'field': 'bond_strength', 'op': '>=', 'value': 1}])

    def test_decimal_comma(self):
        r = A.advise(self.rr, GROUP, [{'field': 'porosity_percent', 'op': '<=', 'value': '3,5'}])
        self.assertEqual(r['requirements'][0]['value'], 3.5)

    def test_word_report(self):
        try:
            import docx  # noqa: F401
        except ImportError:
            self.skipTest('python-docx не установлен')
        from ai_assistant.regime_report import build_report
        r = A.advise(self.rr, GROUP, [
            {'field': 'porosity_percent', 'op': '<=', 'value': 3},
            {'field': 'hardness', 'op': '>=', 'value': 800}])
        data = build_report(r, r['variants'][0]['number'])
        self.assertTrue(data.startswith(b'PK'))


if __name__ == '__main__':
    unittest.main()
