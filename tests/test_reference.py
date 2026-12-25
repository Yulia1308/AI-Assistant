"""Тесты справочников методов и материалов (этап 0.2): объединение названий, ручные связи, привязка режимов."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import reference as R  # noqa: E402


def make_db(rows):
    con = sqlite3.connect(':memory:')
    con.execute("""CREATE TABLE spray_regimes (regime_id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT,
        method TEXT, substrate_material TEXT, coating_material TEXT, parameters_json TEXT,
        porosity_percent REAL, hardness TEXT, bond_strength TEXT, other_properties TEXT, distance_mm REAL,
        temperature_c REAL, feed_rate REAL)""")
    for m, c, s in rows:
        con.execute('INSERT INTO spray_regimes (doc_id, method, coating_material, substrate_material) VALUES (?,?,?,?)',
                    ('d', m, c, s))
    R.ensure_reference_tables(con)
    R.seed(con)
    return con


class ReferenceTest(unittest.TestCase):
    def test_key_ignores_case_dashes_spaces_subscripts_lookalikes(self):
        self.assertEqual(R.key_of('Al2O3-TiO2'), R.key_of('Al₂O₃ – TiO₂'))
        self.assertEqual(R.key_of('WC-12Co'), R.key_of('WC–12 %Со'))   # кириллическая «С/о» в Co
        self.assertNotEqual(R.key_of('WC-12Co'), R.key_of('WC-17Co'))
        self.assertNotEqual(R.key_of('7YSZ'), R.key_of('8YSZ'))

    def test_ysz_and_zro2_are_one_material(self):
        con = make_db([])
        a = R.resolve(con, R.MATERIALS, 'YSZ')
        b = R.resolve(con, R.MATERIALS, 'ZrO2')
        c = R.resolve(con, R.MATERIALS, 'ZrO2–Y2O3')
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(a['id'], c['id'])
        self.assertEqual(a['status'], 'matched')

    def test_different_compositions_are_not_merged(self):
        con = make_db([])
        seven = R.resolve(con, R.MATERIALS, 'ZrO2–7%Y2O3')
        general = R.resolve(con, R.MATERIALS, 'YSZ')
        near = R.resolve(con, R.MATERIALS, 'ZrO2–7,1%Y2O3')
        self.assertNotEqual(seven['id'], general['id'])
        self.assertNotEqual(seven['id'], near['id'])

    def test_methods_synonyms(self):
        con = make_db([])
        ids = {R.resolve(con, R.METHODS, x)['id'] for x in
               ('APS', 'плазменное напыление', 'Плазменное напыление', 'атмосферное плазменное напыление')}
        self.assertEqual(len(ids), 1)
        self.assertNotEqual(R.resolve(con, R.METHODS, 'HVAF')['id'], R.resolve(con, R.METHODS, 'HVOF')['id'])
        self.assertNotEqual(R.resolve(con, R.METHODS, 'Плазменное проволочное напыление')['id'],
                            R.resolve(con, R.METHODS, 'APS')['id'])

    def test_unknown_is_added_as_unconfirmed_and_not_duplicated(self):
        con = make_db([])
        first = R.resolve(con, R.MATERIALS, 'Cr3C2-NiCr')
        again = R.resolve(con, R.MATERIALS, 'Cr3C2 – NiCr')
        self.assertEqual(first['status'], 'added')
        self.assertEqual(again['status'], 'matched')
        self.assertEqual(first['id'], again['id'])
        self.assertEqual(con.execute('SELECT confirmed FROM ref_materials WHERE material_id=?', (first['id'],)).fetchone()[0], 0)

    def test_vague_and_multi_go_to_review(self):
        con = make_db([])
        self.assertEqual(R.resolve(con, R.MATERIALS, 'металлы')['status'], 'pending')
        multi = R.resolve(con, R.MATERIALS, 'NiCr, NiAl, NiCrAlY')
        self.assertEqual(multi['status'], 'pending')
        self.assertIn('несколько', multi['reason'])
        self.assertEqual(R.resolve(con, R.MATERIALS, 'Ni80Cr20+12,5% MoS2')['status'], 'added')  # десятичная запятая - не список

    def test_link_as_synonym_and_conflict(self):
        con = make_db([])
        target = R.resolve(con, R.MATERIALS, 'Al2O3')['id']
        R.link_as_synonym(con, R.MATERIALS, 'оксид алюминия', target)
        self.assertEqual(R.resolve(con, R.MATERIALS, 'оксид алюминия')['id'], target)
        other = R.resolve(con, R.MATERIALS, 'TiO2')['id']
        with self.assertRaises(R.ReferenceError_):
            R.link_as_synonym(con, R.MATERIALS, 'оксид алюминия', other)

    def test_new_article_with_known_material_under_other_name(self):
        con = make_db([('APS', 'YSZ', 'сталь'), ('плазменное напыление', 'ZrO2', 'Сталь')])
        R.migrate_regimes(con)
        rows = con.execute('SELECT method, coating_material, substrate_material, method_id, coating_id, '
                           'substrate_id FROM spray_regimes').fetchall()
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[0][0], 'Плазменное напыление (атмосферное)')
        self.assertEqual(con.execute('SELECT method_raw FROM spray_regimes WHERE regime_id=1').fetchone()[0], 'APS')

    def test_migration_is_repeatable(self):
        con = make_db([('APS', 'YSZ', None), ('HVOF', 'WC-12Co', None)])
        R.migrate_regimes(con)
        n = con.execute('SELECT COUNT(*) FROM ref_materials').fetchone()[0]
        R.migrate_regimes(con)
        self.assertEqual(n, con.execute('SELECT COUNT(*) FROM ref_materials').fetchone()[0])

    def test_pending_reason_is_stored_for_regime(self):
        con = make_db([('APS', 'металлы', None)])
        R.migrate_regimes(con)
        issues, cid = con.execute('SELECT ref_issues, coating_id FROM spray_regimes').fetchone()
        self.assertIsNone(cid)
        self.assertIn('не конкретизирован', issues)

    def test_merge(self):
        con = make_db([('APS', 'PSZ', None)])
        R.migrate_regimes(con)
        a = R.resolve(con, R.MATERIALS, 'PSZ')['id']
        b = R.resolve(con, R.MATERIALS, 'YSZ')['id']
        R.merge(con, R.MATERIALS, a, b)
        self.assertEqual(con.execute('SELECT coating_id FROM spray_regimes').fetchone()[0], b)

    def test_manual_edit_and_own_regime_use_dictionary(self):
        import types
        from ai_assistant import regime_store as RS
        con = make_db([('плазменное напыление', 'YSZ', None)])
        con.row_factory = sqlite3.Row
        db = types.SimpleNamespace(connection=con)
        RS.ensure_regime_columns(con)
        R.migrate_regimes(con)
        RS.update_regime(db, 1, {'method': 'APS'})
        self.assertEqual(con.execute('SELECT method FROM spray_regimes WHERE regime_id=1').fetchone()[0],
                         'Плазменное напыление (атмосферное)')
        own = RS.add_own_regime(db, {'method': 'HVOF', 'coating_material': 'Nickel', 'porosity_percent': 2})
        self.assertEqual(own['coating_material'], 'Никель (Ni)')


if __name__ == '__main__':
    unittest.main()
