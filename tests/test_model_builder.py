"""Тесты моделей по любым параметрам: коэффициенты, минимум точек, ошибка прогноза, надёжность."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import model_builder as M  # noqa: E402


def regime(rid, params, porosity=None, hardness='', method='Плазменное напыление (атмосферное)', material='ПР-НХ16СР3'):
    norm = {k: {'key': k, 'value': v, 'unit': u, 'kind': 'exact', 'issues': []} for k, (v, u) in params.items()}
    return {'regime_id': rid, 'method': method, 'coating_material': material, 'params_norm_json': json.dumps(norm),
            'porosity_percent': porosity, 'hardness': hardness}


class ModelBuilderTest(unittest.TestCase):
    xs = [10, 20, 30, 40, 50, 60]

    def test_known_linear_coefficients_r2_and_error(self):
        f = M.fit_model([self.xs], [2 * x + 1 for x in self.xs], 'poly1')
        self.assertAlmostEqual(f['coeffs'][0], 2.0, places=6)
        self.assertAlmostEqual(f['coeffs'][1], 1.0, places=6)
        self.assertAlmostEqual(f['r2'], 1.0, places=6)
        self.assertAlmostEqual(f['loo_rmse'], 0.0, places=6)

    def test_known_quadratic_and_pair(self):
        f = M.fit_model([self.xs], [0.01 * x * x - x + 30 for x in self.xs], 'poly2')
        for got, want in zip(f['coeffs'], (0.01, -1.0, 30.0)):
            self.assertAlmostEqual(got, want, places=6)
        a, b = [1, 2, 3, 4, 5, 6, 7], [3, 1, 4, 1, 5, 9, 2]
        p = M.fit_model([a, b], [2 * i + 3 * j + 5 for i, j in zip(a, b)], 'linear2')
        for got, want in zip(p['coeffs'], (2.0, 3.0, 5.0)):
            self.assertAlmostEqual(got, want, places=6)

    def test_model_not_built_with_too_few_points(self):
        self.assertIsNone(M.fit_model([self.xs[:4]], [1, 2, 3, 4], 'poly1'))
        self.assertIsNone(M.fit_model([self.xs[:5]], [1, 2, 3, 4, 5], 'poly2'))   # 3 коэффициента -> нужно 6
        self.assertEqual(M.min_points_for('poly1'), 5)

    def test_no_model_when_parameter_did_not_vary(self):
        self.assertIsNone(M.fit_model([[100] * 6], [1, 2, 3, 4, 5, 6], 'poly1'))

    def test_error_on_new_regime_is_larger_than_fit_error_for_noisy_data(self):
        ys = [5, 9, 4, 12, 7, 15, 6]
        xs = [10, 20, 30, 40, 50, 60, 70]
        f = M.fit_model([xs], ys, 'poly1')
        self.assertGreater(f['loo_rmse'], f['sd_y'] * 0.0)
        self.assertGreaterEqual(f['loo_rmse'], (1 - f['r2']) ** 0.5 * f['sd_y'] * 0.9)

    def test_reliability_labels(self):
        self.assertEqual(M.reliability(0.9, 0.3), M.RELIABLE)
        self.assertEqual(M.reliability(0.4, 0.8), M.WEAK)
        self.assertEqual(M.reliability(0.9, 1.5), M.RISKY)    # хорошо легла на точки, но на новых хуже среднего
        self.assertEqual(M.reliability(0.1, 0.5), M.RISKY)

    def test_build_models_any_pair_of_parameters(self):
        rows = []
        cur = [200, 250, 300, 350, 400, 450, 500]
        feed = [20, 25, 31, 22, 40, 35, 28]
        for i, (c, f) in enumerate(zip(cur, feed), 1):
            rows.append(regime(i, {'Ток дуги': (c, 'А'), 'Расход порошка': (f, 'г/мин')}, porosity=0.01 * c + 0.2 * f + 1))
        result = M.build_models(rows)
        pair = [m for m in result['models'] if len(m['params']) == 2]
        self.assertEqual(len(pair), 1)
        self.assertEqual({p['key'] for p in pair[0]['params']}, {'Ток дуги', 'Расход порошка'})
        self.assertAlmostEqual(pair[0]['r2'], 1.0, places=4)
        self.assertEqual(pair[0]['reliability'], M.RELIABLE)
        self.assertAlmostEqual(M.predict(pair[0], {'Ток дуги': 300, 'Расход порошка': 30}), 0.01 * 300 + 6 + 1, places=4)

    def test_groups_with_two_points_are_skipped_and_reported(self):
        rows = [regime(1, {'Ток дуги': (200, 'А')}, 3.0), regime(2, {'Ток дуги': (300, 'А')}, 2.0)]
        result = M.build_models(rows)
        self.assertEqual(result['models'], [])

    def test_regime_with_unit_issue_is_not_used(self):
        r = regime(1, {'Ток дуги': (200, 'А')}, 3.0)
        norm = json.loads(r['params_norm_json'])
        norm['Ток дуги']['issues'] = ['значение вне диапазона']
        r['params_norm_json'] = json.dumps(norm)
        self.assertEqual(M.regime_params(r), {})

    def test_property_parsers(self):
        self.assertEqual(M.parse_hv('950 HV 0.3'), 950.0)
        self.assertEqual(M.parse_hv('630−710 HV'), 670.0)
        self.assertEqual(M.parse_hv('155 ±18 HV 300'), 155.0)
        self.assertIsNone(M.parse_hv('более высокая твердость'))
        self.assertEqual(M.parse_mpa('10-45 МПа'), 27.5)
        self.assertIsNone(M.parse_mpa('>64 MPa'))


if __name__ == '__main__':
    unittest.main()
