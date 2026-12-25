"""Тесты ручной работы с режимами: исправление, проверка, удаление, свои эксперименты, Excel."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import regime_store as S  # noqa: E402


class StubDB:
    def __init__(self):
        self.connection = sqlite3.connect(':memory:')
        self.connection.row_factory = sqlite3.Row
        c = self.connection.cursor()
        c.execute("CREATE TABLE documents (doc_id TEXT PRIMARY KEY, title TEXT)")
        c.execute("""CREATE TABLE spray_regimes (
            regime_id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT NOT NULL, method TEXT,
            substrate_material TEXT, coating_material TEXT, parameters_json TEXT, distance_mm REAL,
            temperature_c REAL, feed_rate REAL, porosity_percent REAL, bond_strength TEXT, hardness TEXT,
            other_properties TEXT, context TEXT, source_page TEXT)""")
        c.execute("INSERT INTO documents VALUES ('d1', 'Статья про плазму')")
        c.execute("INSERT INTO spray_regimes (doc_id, method, coating_material, distance_mm, temperature_c, "
                  "porosity_percent, source_page) VALUES ('d1', 'плазменное напыление', 'ПР-НХ16СР3', 200, 2050, 3.5, '8')")
        c.execute("INSERT INTO spray_regimes (doc_id, method, coating_material, distance_mm, temperature_c, "
                  "porosity_percent, source_page) VALUES ('d1', 'газопламенное напыление', 'Ni-Cr', 100, 600, 8, '3')")
        self.connection.commit()
        S.ensure_regime_columns(self.connection)

    def get_all_regimes(self):
        return [dict(r) for r in self.connection.execute("SELECT * FROM spray_regimes")]


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = StubDB()

    def test_migration_idempotent(self):
        S.ensure_regime_columns(self.db.connection)
        S.ensure_regime_columns(self.db.connection)
        cols = {r[1] for r in self.db.connection.execute("PRAGMA table_info(spray_regimes)")}
        self.assertTrue({'verified', 'source_kind', 'original_json', 'edited_at'} <= cols)

    def test_list_and_filters(self):
        self.assertEqual(len(S.list_regimes(self.db)), 2)
        self.assertEqual(len(S.list_regimes(self.db, query='ПЛАЗМЕННОЕ')), 1)   # регистр не важен
        self.assertEqual(len(S.list_regimes(self.db, query='статья про')), 1 + 1)  # ищет и по названию статьи
        self.assertEqual(S.list_regimes(self.db, source='own'), [])
        self.assertEqual(len(S.list_regimes(self.db, status='unverified')), 2)

    def test_edit_keeps_original_once(self):
        r = S.update_regime(self.db, 1, {'porosity_percent': '4,2'})
        self.assertEqual(r['porosity_percent'], 4.2)
        self.assertEqual(r['original']['porosity_percent'], 3.5)
        self.assertTrue(r['edited_at'])
        r = S.update_regime(self.db, 1, {'porosity_percent': 5})
        self.assertEqual(r['original']['porosity_percent'], 3.5)   # исходное значение не затирается
        self.assertEqual(r['porosity_percent'], 5)

    def test_edit_without_change_is_noop(self):
        r = S.update_regime(self.db, 1, {'porosity_percent': 3.5, 'method': 'плазменное напыление'})
        self.assertEqual(r['edited_at'], '')
        self.assertEqual(r['original'], {})

    def test_validation(self):
        with self.assertRaises(S.StoreError):
            S.update_regime(self.db, 1, {'porosity_percent': '230'})       # пористость > 100 %
        with self.assertRaises(S.StoreError):
            S.update_regime(self.db, 1, {'distance_mm': 'abc'})
        with self.assertRaises(S.StoreError):
            S.update_regime(self.db, 999, {'method': 'x'})
        with self.assertRaises(S.StoreError):
            S.update_regime(self.db, 1, {'неизвестное': 1})

    def test_verify_and_delete(self):
        self.assertTrue(S.set_verified(self.db, 2, True)['verified'])
        self.assertEqual(len(S.list_regimes(self.db, status='verified')), 1)
        self.assertFalse(S.set_verified(self.db, 2, False)['verified'])
        S.delete_regime(self.db, 2)
        self.assertEqual(len(S.list_regimes(self.db)), 1)
        with self.assertRaises(S.StoreError):
            S.delete_regime(self.db, 2)

    def test_add_own(self):
        r = S.add_own_regime(self.db, {'method': 'плазменное напыление', 'coating_material': 'ПР-НХ16СР3',
                                       'distance_mm': '210', 'temperature_c': 2100, 'porosity_percent': '2,8',
                                       'hardness': '640 HV'})
        self.assertEqual(r['source_kind'], 'own')
        self.assertTrue(r['verified'])
        self.assertEqual(r['porosity_percent'], 2.8)
        self.assertEqual(len(S.list_regimes(self.db, source='own')), 1)
        with self.assertRaises(S.StoreError):
            S.add_own_regime(self.db, {'distance_mm': 100})                  # нет метода/материала
        with self.assertRaises(S.StoreError):
            S.add_own_regime(self.db, {'method': 'x'})                       # нет результатов

    def test_view_modes(self):
        S.add_own_regime(self.db, {'method': 'm', 'porosity_percent': 1})
        S.set_verified(self.db, 1, True)
        self.assertEqual(len(S.RegimeView(self.db, 'all').get_all_regimes()), 3)
        self.assertEqual(len(S.RegimeView(self.db, 'verified').get_all_regimes()), 2)   # проверенный + свой
        self.assertEqual(len(S.RegimeView(self.db, 'own').get_all_regimes()), 1)
        self.assertEqual(len(S.RegimeView(self.db, 'мусор').get_all_regimes()), 3)

    def test_excel_roundtrip(self):
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            self.skipTest('openpyxl не установлен')
        res = S.import_own_from_excel(self.db, S.build_template())
        self.assertEqual(res['added'], 0)          # строка-пример пропускается
        import io
        wb = openpyxl.load_workbook(io.BytesIO(S.build_template()))
        ws = wb.active
        ws.append(['газопламенное напыление', '', 'Ni-Cr', 120, 700, '', 5, '', '', ''])
        ws.append(['', '', '', 100, '', '', '', '', '', ''])      # ошибочная строка
        ws.append(['метод', '', '', 100, 500, '', 150, '', '', ''])  # пористость 150 %
        buf = io.BytesIO(); wb.save(buf)
        res = S.import_own_from_excel(self.db, buf.getvalue())
        self.assertEqual(res['added'], 1)
        self.assertEqual(len(res['errors']), 2)
        data = S.export_to_excel(S.list_regimes(self.db))
        self.assertTrue(data.startswith(b'PK'))
        with self.assertRaises(S.StoreError):
            S.import_own_from_excel(self.db, b'not excel')


if __name__ == '__main__':
    unittest.main()
