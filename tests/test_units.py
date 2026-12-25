"""Тесты перевода единиц (K -> °C, см -> мм, кг/ч -> г/мин) и разбора записей чисел."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import units as U  # noqa: E402


class UnitsTest(unittest.TestCase):
    def n(self, key, raw):
        return U.normalize_value(key, raw)

    def test_kelvin_to_celsius(self):
        r = self.n('температура газа', '900 K')
        self.assertAlmostEqual(r['value'], 626.85, places=2)
        self.assertEqual(r['unit'], '°C')
        self.assertTrue(r['converted'])
        self.assertEqual(r['orig_unit'], 'K')

    def test_range_in_kelvin(self):
        r = self.n('температура частиц', '2293-2410 K')
        self.assertEqual(r['kind'], 'range')
        self.assertAlmostEqual(r['min'], 2019.85, places=2)
        self.assertAlmostEqual(r['max'], 2136.85, places=2)

    def test_celsius_unchanged(self):
        r = self.n('температура частиц', '2094,85 °C')
        self.assertAlmostEqual(r['value'], 2094.85, places=2)
        self.assertFalse(r['converted'])

    def test_cm_to_mm_and_english_key(self):
        r = self.n('Spray distance', '12 cm')
        self.assertEqual((r['key'], r['value'], r['unit']), ('Дистанция напыления', 120.0, 'мм'))
        self.assertEqual(r['orig_unit'], 'cm')

    def test_feed_rate_and_sd_example_from_plan(self):
        self.assertAlmostEqual(self.n('Feed rate', '2,4 кг/ч')['value'], 40.0, places=2)
        self.assertAlmostEqual(self.n('расход порошка', '2,4 кг/ч')['value'], 40.0, places=2)

    def test_gas_flow_units_with_digits(self):
        r = self.n('первичный газ (Ar)', '85 L·min−1')
        self.assertEqual((r['value'], r['unit'], r.get('gas')), (85.0, 'л/мин', 'Ar'))

    def test_pressure_units(self):
        self.assertAlmostEqual(self.n('давление газа', '350 kPa')['value'], 0.35)
        self.assertAlmostEqual(self.n('давление газа', '6 атм')['value'], 0.6079, places=3)

    def test_unknown_units_go_to_review(self):
        r = self.n('расход порошка', '12 wt.%')
        self.assertIsNone(r['value'])
        self.assertTrue(r['issues'])

    def test_wrong_dimension_goes_to_review(self):
        r = self.n('расход порошка', '2 м3/ч')
        self.assertIsNone(r['value'])
        self.assertIn('не подходят', r['issues'][0])

    def test_missing_unit_goes_to_review(self):
        self.assertTrue(self.n('дистанция напыления', '120')['issues'])

    def test_temperature_without_unit_is_not_guessed(self):
        r = self.n('температура частиц', '2300')
        self.assertIsNone(r['value'])
        self.assertIn('без единиц', r['issues'][0])

    def test_truncated_range(self):
        r = self.n('ток дуги', '−230 А')
        self.assertEqual(r['kind'], 'truncated')
        self.assertIsNone(r['value'])
        self.assertTrue(r['issues'])

    def test_out_of_range_is_flagged_not_removed(self):
        r = self.n('дистанция напыления', '5000 мм')
        self.assertEqual(r['value'], 5000.0)
        self.assertTrue(r['issues'])

    def test_bounds_and_approx_and_sd(self):
        up = self.n('размер частиц порошка', 'менее 50 мкм')
        self.assertEqual((up['kind'], up['value'], up['max']), ('upper', None, 50.0))
        lo = self.n('мощность', 'более 30 кВт')
        self.assertEqual((lo['kind'], lo['value'], lo['min']), ('lower', None, 30.0))
        ap = self.n('дистанция напыления', '≈ 120 мм')
        self.assertEqual((ap['kind'], ap['value']), ('approx', 120.0))
        sd = U.parse_quantity('620±35 HV')
        self.assertEqual((sd['value'], sd['sd']), (620.0, 35.0))

    def test_lists_do_not_become_one_value(self):
        r = self.n('расход плазмообразующего газа', '45; 50; 55 л/мин')
        self.assertEqual((r['kind'], r['value'], r['min'], r['max']), ('list', None, 45.0, 55.0))

    def test_thickness_mm_to_um(self):
        r = self.n('толщина покрытия', '0,5–0,6 мм')
        self.assertEqual((r['min'], r['max']), (500.0, 600.0))

    def test_unknown_parameter_kept_and_kelvin_converted(self):
        r = self.n('температура электролита', '300 K')
        self.assertEqual(r['key'], 'температура электролита')
        self.assertAlmostEqual(r['value'], 26.85, places=2)
        other = self.n('длина ДКС', '25 м')
        self.assertEqual((other['value'], other['unit']), (25.0, 'м'))

    def test_normalize_parameters_whole_regime(self):
        out = U.normalize_parameters({'расстояние напыления': '12 см', 'дистанция напыления': '120 мм',
                                      'температура газа': '900 K'})
        self.assertIn('Дистанция напыления', out['params'])
        self.assertIn('Дистанция напыления (2)', out['params'])
        self.assertEqual(out['issues'], [])


if __name__ == '__main__':
    unittest.main()
