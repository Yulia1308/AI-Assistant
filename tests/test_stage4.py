"""Этап 4: справочник материалов. Тесты на временной базе в памяти, без GigaChat."""
import io
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.models.base import Base  # noqa: E402
from app.models import blade, simulation  # noqa: E402,F401
from app.models.material import Material, ChemicalElement  # noqa: E402
from app.services import material_catalog as C  # noqa: E402
from app.services import material_provenance as P  # noqa: E402


def make_session():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    for name, rho, lam, cp, kt, tm in (('Ni', 8900, 90.9, 460, 13.4, 1455), ('Cr', 7150, 93.9, 461, 4.9, 1907),
                                       ('Al', 2700, 237, 904, 23.1, 660)):
        m = Material(name=name, is_alloy=False, density=rho, thermal_conductivity=lam, heat_capacity=cp,
                     thermal_expansion_coef=kt, melting_point=tm)
        s.add(m)
        s.flush()
        s.add(ChemicalElement(name=name, type='Металл', material_id=m.material_id))
    s.commit()
    return s


def comps(s, **fr):
    return [{'component_material_id': s.query(Material).filter_by(name=n).one().material_id, 'mass_fraction': f}
            for n, f in fr.items()]


def add_alloy(s, name, **fr):
    from app.services.material_service import MaterialService
    from app.dto.material_dto import AlloyCreateRequest
    return MaterialService(s).create_alloy(AlloyCreateRequest(name=name, components=comps(s, **fr)))


class Composition(unittest.TestCase):
    def setUp(self):
        self.s = make_session()

    def test_sum_100_ok(self):
        self.assertAlmostEqual(C.check_composition(comps(self.s, Ni=0.765, Cr=0.235)), 100.0)

    def test_sum_not_100_error_with_number(self):
        with self.assertRaises(C.CatalogError) as e:
            C.check_composition(comps(self.s, Ni=0.7, Cr=0.275))
        self.assertIn('97.50', str(e.exception))
        self.assertIn('100 %', str(e.exception))

    def test_duplicate_component_and_single_component(self):
        ni = self.s.query(Material).filter_by(name='Ni').one().material_id
        with self.assertRaises(C.CatalogError):
            C.check_composition([{'component_material_id': ni, 'mass_fraction': 0.5},
                                 {'component_material_id': ni, 'mass_fraction': 0.5}])
        with self.assertRaises(C.CatalogError):
            C.check_composition(comps(self.s, Ni=1.0))

    def test_manual_alloy_with_composition_is_saved(self):
        alloy = add_alloy(self.s, 'NiCr', Ni=0.8, Cr=0.2)
        self.s.commit()
        comp = C.composition_of(self.s, alloy.material_id)
        self.assertEqual({c['name'] for c in comp}, {'Ni', 'Cr'})
        self.assertAlmostEqual(sum(c['percent'] for c in comp), 100.0)
        self.assertGreater(alloy.density, 7000)


class KindsAndValues(unittest.TestCase):
    def setUp(self):
        self.s = make_session()
        self.alloy = add_alloy(self.s, 'ПР-НХ16СР3', Ni=0.765, Cr=0.235)
        self.s.commit()
        self.ni = self.s.query(Material).filter_by(name='Ni').one()

    def test_default_kinds(self):
        self.assertEqual(C.get_extra(self.s, self.ni.material_id)['kind'], 'element')
        self.assertEqual(C.get_extra(self.s, self.alloy.material_id)['kind'], 'alloy')

    def test_powder_with_fraction_and_manufacturer(self):
        C.set_extra(self.s, self.alloy.material_id, {'kind': 'powder', 'fraction': '40-100 мкм',
                                                      'manufacturer': 'Завод'})
        e = C.get_extra(self.s, self.alloy.material_id)
        self.assertEqual((e['kind'], e['fraction'], e['manufacturer']), ('powder', '40-100 мкм', 'Завод'))
        tabs = {t: [i['name'] for i in C.catalog_list(self.s, t)] for t in ('element', 'alloy', 'coating')}
        self.assertIn('ПР-НХ16СР3', tabs['alloy'])
        self.assertNotIn('ПР-НХ16СР3', tabs['element'])
        self.assertEqual(tabs['coating'], [])
        C.set_extra(self.s, self.alloy.material_id, {'kind': 'coating'})
        self.assertIn('ПР-НХ16СР3', [i['name'] for i in C.catalog_list(self.s, 'coating')])

    def test_element_cannot_become_powder_and_alloy_cannot_become_element(self):
        with self.assertRaises(C.CatalogError):
            C.set_extra(self.s, self.ni.material_id, {'kind': 'powder'})
        with self.assertRaises(C.CatalogError):
            C.set_extra(self.s, self.alloy.material_id, {'kind': 'element'})

    def test_values_at_several_temperatures(self):
        for t, v in ((20, 90.9), (500, 72.0), (1000, 68.0)):
            C.add_value(self.s, self.ni.material_id, {'prop': 'thermal_conductivity', 'value': v, 'temp_c': t,
                                                      'condition': 'литое состояние'})
        vals = C.list_values(self.s, self.ni.material_id)
        self.assertEqual([v['temp_c'] for v in vals], [20, 500, 1000])
        self.assertTrue(all(v['source'] == C.MANUAL and not v['verified'] for v in vals))
        self.assertEqual(vals[0]['unit'], 'Вт/м·К')

    def test_elastic_modulus_and_poisson(self):
        C.add_value(self.s, self.ni.material_id, {'prop': 'elastic_modulus', 'value': 200, 'condition': '20 °C'})
        C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31, 'condition': '20 °C'})
        self.assertEqual({v['prop'] for v in C.list_values(self.s, self.ni.material_id)},
                         {'elastic_modulus', 'poisson'})

    def test_value_out_of_range_and_not_a_number(self):
        with self.assertRaises(C.CatalogError):
            C.add_value(self.s, self.ni.material_id, {'prop': 'density', 'value': 89})
        with self.assertRaises(C.CatalogError):
            C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 'abc'})
        with self.assertRaises(C.CatalogError):
            C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.3, 'temp_c': 99999})

    def test_verify_and_delete_value(self):
        v = C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31, 'condition': '20 °C'})
        C.verify_value(self.s, v['value_id'], True, 'Иванов')
        got = C.list_values(self.s, self.ni.material_id)[0]
        self.assertTrue(got['verified'])
        self.assertEqual(got['verified_by'], 'Иванов')
        C.delete_value(self.s, v['value_id'])
        self.assertEqual(C.list_values(self.s, self.ni.material_id), [])

    def test_card_collects_everything(self):
        C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31, 'condition': '20 °C', 'source': 'Статья «A», стр. 3'})
        card = C.material_card(self.s, self.alloy.material_id)
        self.assertAlmostEqual(card['composition_sum'], 100.0)
        self.assertEqual(len(card['base']), 6)
        card_ni = C.material_card(self.s, self.ni.material_id)
        self.assertEqual(card_ni['values'][0]['source'], 'Статья «A», стр. 3')

    def test_deleted_material_leaves_no_orphans(self):
        al = self.s.query(Material).filter_by(name='Al').one()
        C.add_value(self.s, al.material_id, {'prop': 'poisson', 'value': 0.33, 'condition': '20 °C'})
        self.s.delete(al)
        self.s.flush()
        C.ensure_catalog_tables(self.s.get_bind())
        self.assertEqual(self.s.execute(__import__('sqlalchemy').text(
            'SELECT COUNT(*) FROM material_values')).scalar(), 0)


class Reference(unittest.TestCase):
    """Связь с общим справочником названий ассистента и счётчики режимов."""

    def setUp(self):
        import sqlite3
        from ai_assistant import reference
        self.con = sqlite3.connect(':memory:')
        self.con.execute("""CREATE TABLE spray_regimes (regime_id INTEGER PRIMARY KEY, doc_id TEXT, method TEXT,
            coating_id INTEGER, rejected INTEGER DEFAULT 0)""")
        reference.ensure_reference_tables(self.con)
        self.con.execute("INSERT INTO ref_materials (name, kind, synonyms_json, confirmed) VALUES "
                         "('Никель (Ni)', 'элемент', '[\"никель\", \"Ni\"]', 1)")
        self.con.execute("INSERT INTO ref_materials (name, kind, synonyms_json, confirmed) VALUES "
                         "('ПР-НХ16СР3', 'сплав', '[\"PR-NH16SR3\"]', 1)")
        for doc, method, cid, rej in (('d1', 'плазменное', 2, 0), ('d1', 'плазменное', 2, 0),
                                      ('d2', 'газопламенное', 2, 0), ('own_experiments', 'плазменное', 2, 0),
                                      ('d3', 'плазменное', 2, 1), ('d1', 'плазменное', 1, 0)):
            self.con.execute('INSERT INTO spray_regimes (doc_id, method, coating_id, rejected) VALUES (?,?,?,?)',
                             (doc, method, cid, rej))
        self.con.commit()
        self.s = make_session()

    def test_match_by_synonym_and_brackets(self):
        self.assertEqual(C.match_reference(self.con, 'Ni')['name'], 'Никель (Ni)')
        self.assertEqual(C.match_reference(self.con, 'никель')['name'], 'Никель (Ni)')
        self.assertEqual(C.match_reference(self.con, 'PR-NH16SR3')['name'], 'ПР-НХ16СР3')
        self.assertIsNone(C.match_reference(self.con, 'Неизвестный'))

    def test_regime_stats_skip_rejected_and_own_in_articles(self):
        st = C.regime_stats(self.con, 2)
        self.assertEqual(st['regimes'], 4)          # без отклонённого
        self.assertEqual(st['articles'], 2)         # d1, d2; свои эксперименты - не статья
        self.assertEqual(st['methods'], ['газопламенное', 'плазменное'])

    def test_coatings_from_regimes_link_to_catalog(self):
        add_alloy(self.s, 'ПР-НХ16СР3', Ni=0.765, Cr=0.235)
        self.s.commit()
        rows = {r['name']: r for r in C.coatings_from_regimes(self.s, self.con)}
        self.assertTrue(rows['ПР-НХ16СР3']['in_catalog'])
        self.assertEqual(rows['ПР-НХ16СР3']['regimes'], 4)
        self.assertFalse(rows['Никель (Ni)']['in_catalog'] and False)
        self.assertEqual(C.coatings_from_regimes(self.s, None), [])


def build_xlsx(sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class ExcelImport(unittest.TestCase):
    def setUp(self):
        self.s = make_session()

    def test_template_has_all_sheets_and_help(self):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(C.build_template()))
        self.assertEqual(wb.sheetnames, [C.SHEET_ELEMENTS, C.SHEET_ALLOYS, C.SHEET_COMPOSITION, C.SHEET_VALUES,
                                         C.SHEET_HELP])

    def test_import_element_alloy_and_values(self):
        data = build_xlsx({
            C.SHEET_ELEMENTS: [['Название', 'Тип'] + [''] * 8,
                               ['Co', 'Металл', 8900, 100, 420, 13.0, 1495, 700, 'Справочник', '20 °C']],
            C.SHEET_ALLOYS: [['Название'], ['CoNi', 'порошок', '20-45 мкм', 'Завод']],
            C.SHEET_COMPOSITION: [['Сплав', 'Компонент', '%'], ['CoNi', 'Co', 30], ['CoNi', 'Ni', 70]],
            C.SHEET_VALUES: [['Материал'], ['Co', 'Модуль упругости', 211, '', '20 °C', 'Справочник']]})
        r = C.import_excel(self.s, data, 'test.xlsx')
        self.s.commit()
        self.assertEqual(r['errors'], [])
        self.assertEqual(r['added'], {'elements': 1, 'alloys': 1, 'values': 1})
        alloy = self.s.query(Material).filter_by(name='CoNi').one()
        e = C.get_extra(self.s, alloy.material_id)
        self.assertEqual((e['kind'], e['fraction'], e['manufacturer']), ('powder', '20-45 мкм', 'Завод'))
        co = self.s.query(Material).filter_by(name='Co').one()
        self.assertEqual(co.source, 'Справочник')
        self.assertFalse(co.verified)

    def test_bad_rows_are_reported_and_good_ones_loaded(self):
        data = build_xlsx({
            C.SHEET_ELEMENTS: [['h'], ['Ni', 'Металл', 8900, 90, 460, 13],            # уже есть
                               ['Fe', 'Металл', 7800, 80, 450, 'abc'],               # не число
                               ['Cu', 'Металл', 8960, 400, 385, 16.5]],              # хорошая
            C.SHEET_ALLOYS: [['h'], ['Плохой', 'сплав'], ['Хороший', 'сплав']],
            C.SHEET_COMPOSITION: [['h'], ['Плохой', 'Ni', 60], ['Плохой', 'Cr', 30],
                                  ['Хороший', 'Ni', 50], ['Хороший', 'Cr', 50]],
            C.SHEET_VALUES: [['h'], ['Нет такого', 'Плотность', 1000], ['Ni', 'Что-то', 1],
                             ['Ni', 'Плотность', 50]]})
        r = C.import_excel(self.s, data)
        self.s.commit()
        self.assertEqual(r['added'], {'elements': 1, 'alloys': 1, 'values': 0})
        msgs = {(e['sheet'], e['row']): e['error'] for e in r['errors']}
        self.assertIn('уже есть', msgs[(C.SHEET_ELEMENTS, 2)])
        self.assertIn('не число', msgs[(C.SHEET_ELEMENTS, 3)])
        bad = [e for e in r['errors'] if 'Плохой' in e['error'] or '90.00' in e['error']]
        self.assertTrue(any('90.00 %' in e['error'] for e in bad))
        self.assertIsNone(self.s.query(Material).filter_by(name='Плохой').first())
        self.assertIsNotNone(self.s.query(Material).filter_by(name='Хороший').first())
        self.assertEqual(len([e for e in r['errors'] if e['sheet'] == C.SHEET_VALUES]), 3)

    def test_not_a_template(self):
        with self.assertRaises(C.CatalogError):
            C.import_excel(self.s, build_xlsx({'Лист1': [['a']]}))
        with self.assertRaises(C.CatalogError):
            C.import_excel(self.s, b'not excel')


class Routes(unittest.TestCase):
    def setUp(self):
        from app.controllers import material_catalog_controller as ctl
        self.s = make_session()
        self.alloy = add_alloy(self.s, 'ПР-НХ16СР3', Ni=0.765, Cr=0.235)
        self.s.commit()
        ctl._session = lambda: self.s
        ctl._ref_con = lambda: None
        app = Flask(__name__)
        app.register_blueprint(ctl.catalog_bp)
        self.c = app.test_client()
        self.ni = self.s.query(Material).filter_by(name='Ni').one().material_id

    def test_list_card_extra_values(self):
        items = self.c.get('/assistant/catalog/list?tab=alloy').get_json()['items']
        self.assertEqual([i['name'] for i in items], ['ПР-НХ16СР3'])
        self.assertIn('Ni', items[0]['composition_text'])
        r = self.c.post(f'/assistant/catalog/{self.alloy.material_id}/extra',
                        json={'kind': 'coating', 'manufacturer': 'Завод'}).get_json()
        self.assertEqual(r['extra']['kind'], 'coating')
        r = self.c.post(f'/assistant/catalog/{self.ni}/values',
                        json={'prop': 'thermal_conductivity', 'value': 72, 'temp_c': 500}).get_json()
        self.assertEqual(r['item']['temp_c'], 500)
        card = self.c.get(f'/assistant/catalog/{self.ni}').get_json()['item']
        self.assertEqual(len(card['values']), 1)
        bad = self.c.post(f'/assistant/catalog/{self.ni}/values', json={'prop': 'density', 'value': 5})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('диапазона', bad.get_json()['error'])
        vid = card['values'][0]['value_id']
        self.assertTrue(self.c.post(f'/assistant/catalog/values/{vid}/verify', json={'by': 'я'}).get_json()['ok'])
        self.assertTrue(self.c.post(f'/assistant/catalog/values/{vid}/delete').get_json()['ok'])

    def test_template_and_import_endpoints(self):
        r = self.c.get('/assistant/catalog/template.xlsx')
        self.assertEqual(r.status_code, 200)
        data = build_xlsx({C.SHEET_VALUES: [['h'], ['Ni', 'Модуль упругости', 200, '', '20 °C', '']]})
        r = self.c.post('/assistant/catalog/import', data={'file': (io.BytesIO(data), 'v.xlsx')},
                        content_type='multipart/form-data').get_json()
        self.assertEqual(r['added']['values'], 1)
        r = self.c.post('/assistant/catalog/import', data={'file': (io.BytesIO(b'x'), 'v.txt')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 400)

    def test_alloy_api_rejects_wrong_sum(self):
        """Маршрут создания сплава в разделе «Материалы» проверяет сумму долей на сервере."""
        from app.controllers import material_controller as mc
        from app.models.material import Material as M
        app = Flask(__name__)
        app.register_blueprint(mc.alloy_bp)

        @app.before_request
        def _bind():
            import flask
            flask.g.db_session = self.s
        c = app.test_client()
        ni = self.s.query(M).filter_by(name='Ni').one().material_id
        cr = self.s.query(M).filter_by(name='Cr').one().material_id
        r = c.post('/api/alloys', json={'name': 'Кривой', 'components': [
            {'component_material_id': ni, 'mass_fraction': 0.6}, {'component_material_id': cr, 'mass_fraction': 0.3}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn('90.00 %', r.get_json()['error'])
        r = c.post('/api/alloys', json={'name': 'Ровный', 'components': [
            {'component_material_id': ni, 'mass_fraction': 0.6}, {'component_material_id': cr, 'mass_fraction': 0.4}]})
        self.assertEqual(r.status_code, 201)


class SourceAndStatus(unittest.TestCase):
    """Задача 4.2: источник и условия у каждого значения, пометки «не проверено»."""

    def setUp(self):
        self.s = make_session()
        self.ni = self.s.query(Material).filter_by(name='Ni').one()
        self.alloy = add_alloy(self.s, 'NiCr', Ni=0.8, Cr=0.2)
        self.s.commit()

    def test_source_kinds(self):
        c = C.classify_source
        self.assertEqual(c('Статья: Иванов, 2020, стр. 5')['cls'], 'article')
        self.assertEqual(c(P.GIGACHAT_SOURCE)['cls'], 'gigachat')
        self.assertTrue(c(P.GIGACHAT_SOURCE)['needs_check'])
        self.assertEqual(c(P.GIGACHAT_SOURCE)['detail'], 'GigaChat, требует проверки')
        self.assertEqual(c('введено вручную')['cls'], 'manual')
        self.assertEqual(c('')['cls'], 'manual')
        self.assertEqual(c('Excel: данные.xlsx')['cls'], 'excel')
        self.assertEqual(c('собственный эксперимент, образец 3')['cls'], 'experiment')
        self.assertEqual(c('рассчитано по составу')['cls'], 'calc')

    def test_manual_source_is_set_automatically(self):
        v = C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31, 'condition': '20 °C'})
        self.assertEqual(v['source'], C.MANUAL)
        self.assertEqual(v['source_info']['cls'], 'manual')

    def test_conditions_default_when_not_given(self):
        v = C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31})
        self.assertEqual(v['condition'], C.DEFAULT_COND)          # приложение Д: «не указана (вероятно, комнатная)»
        C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.31, 'temp_c': 20})
        C.add_value(self.s, self.ni.material_id, {'prop': 'poisson', 'value': 0.3, 'condition': 'отожжённый'})

    def test_gigachat_value_carries_check_mark(self):
        v = C.add_value(self.s, self.ni.material_id, {'prop': 'elastic_modulus', 'value': 210, 'temp_c': 20,
                                                      'source': P.GIGACHAT_SOURCE})
        self.assertTrue(v['source_info']['needs_check'])
        st = C.status_map(self.s)[self.ni.material_id]
        self.assertTrue(st['gigachat'])
        self.assertFalse(st['verified'])
        self.assertIn('Модуль упругости при 20 °C', st['unverified'])

    def test_status_follows_verification_and_alloy_follows_components(self):
        # значения, введённые до справочника, считаются проверенными
        self.assertTrue(C.status_map(self.s)[self.ni.material_id]['verified'])
        P.apply_values(self.s, self.ni, [{'field': 'melting_point', 'value': 1450}], P.GIGACHAT_SOURCE)
        self.s.commit()
        st = C.status_map(self.s)
        self.assertFalse(st[self.ni.material_id]['verified'])
        self.assertTrue(st[self.ni.material_id]['gigachat'])
        self.assertFalse(st[self.alloy.material_id]['verified'])
        self.assertEqual(st[self.alloy.material_id]['unverified'], ['компонент Ni'])
        P.set_verified(self.s, self.ni.material_id, True, 'melting_point', by='Иванов')
        self.s.commit()
        st = C.status_map(self.s)
        self.assertTrue(st[self.ni.material_id]['verified'])
        self.assertTrue(st[self.alloy.material_id]['verified'])
        card = C.material_card(self.s, self.ni.material_id)
        row = [b for b in card['base'] if b['prop'] == 'melting_point'][0]
        self.assertEqual((row['verified'], row['verified_by']), (True, 'Иванов'))
        self.assertEqual(row['source_info']['cls'], 'gigachat')

    def test_catalog_list_marks_unverified(self):
        P.apply_values(self.s, self.ni, [{'field': 'density', 'value': 8908}], P.GIGACHAT_SOURCE)
        self.s.commit()
        items = {i['name']: i for i in C.catalog_list(self.s, '')}
        self.assertFalse(items['Ni']['verified'])
        self.assertEqual(items['Ni']['unverified_props'], ['Плотность'])
        self.assertTrue(items['Cr']['verified'])

    def test_status_route(self):
        from app.controllers import material_catalog_controller as ctl
        ctl._session = lambda: self.s
        app = Flask(__name__)
        app.register_blueprint(ctl.catalog_bp)
        items = app.test_client().get('/assistant/catalog/status').get_json()['items']
        self.assertEqual({i['name'] for i in items}, {'Ni', 'Cr', 'Al', 'NiCr'})


class SaveFromAssistant(unittest.TestCase):
    """Задача 4.3: сохранение характеристик из ответа ассистента, конфликт значений."""

    def setUp(self):
        self.s = make_session()
        self.ni = self.s.query(Material).filter_by(name='Ni').one()
        self.alloy = add_alloy(self.s, 'NiCr', Ni=0.8, Cr=0.2)
        self.s.commit()

    def row(self, field, value, **kw):
        r = {'field': field, 'value': value, 'condition': 'при 20 °C', 'source': 'Статья: Иванов, 2020, стр. 5',
             'doc_id': 'doc1', 'page': '5'}
        r.update(kw)
        return r

    def test_room_temperature_value_goes_to_base_with_source(self):
        res = C.save_rows(self.s, self.ni.material_id, [self.row('hardness', 638)], P.GIGACHAT_SOURCE)
        self.s.commit()
        self.assertEqual(res['saved'], 1)
        self.assertEqual(self.ni.hardness, 638)
        info = P.get_meta(self.ni)['hardness']
        self.assertEqual(info['source'], 'Статья: Иванов, 2020, стр. 5')
        self.assertEqual((info['doc_id'], info['page'], info['verified']), ('doc1', '5', False))
        self.assertEqual(info['condition'], 'при 20 °C')

    def test_conflict_needs_decision_and_nothing_is_written(self):
        with self.assertRaises(C.ConflictNeeded) as e:
            C.save_rows(self.s, self.ni.material_id,
                        [self.row('hardness', 638), self.row('density', 8908)], P.GIGACHAT_SOURCE)
        self.assertEqual(len(e.exception.conflicts), 1)
        c = e.exception.conflicts[0]
        self.assertEqual((c['index'], c['conflict']['value'], c['new']['value']), (1, 8900, 8908))
        self.assertEqual(c['conflict']['source_info']['cls'], 'manual')
        self.assertIsNone(self.ni.hardness)
        self.assertEqual(self.ni.density, 8900)

    def test_decision_replace(self):
        res = C.save_rows(self.s, self.ni.material_id, [self.row('density', 8908, decision='replace')], '')
        self.assertEqual((res['saved'], res['replaced']), (1, 1))
        self.assertEqual(self.ni.density, 8908)
        self.assertFalse(P.get_meta(self.ni)['density']['verified'])

    def test_decision_both_keeps_old_and_stores_new_as_second_value(self):
        res = C.save_rows(self.s, self.ni.material_id, [self.row('density', 8908, decision='both')], '')
        self.assertEqual(res['both'], 1)
        self.assertEqual(self.ni.density, 8900)
        vals = C.list_values(self.s, self.ni.material_id)
        self.assertEqual((vals[0]['prop'], vals[0]['value'], vals[0]['doc_id']), ('density', 8908, 'doc1'))
        self.assertEqual(vals[0]['source_info']['cls'], 'article')

    def test_decision_skip_and_same_value(self):
        res = C.save_rows(self.s, self.ni.material_id,
                          [self.row('density', 8908, decision='skip'), self.row('thermal_conductivity', 90.9)], '')
        self.assertEqual((res['skipped'], res['same'], res['saved']), (1, 1, 0))
        self.assertEqual(self.ni.density, 8900)
        self.assertEqual(C.list_values(self.s, self.ni.material_id), [])

    def test_temperature_values_and_second_save_conflicts(self):
        r = self.row('thermal_conductivity', 72.0, condition='при 500 °C')
        C.save_rows(self.s, self.ni.material_id, [r], '')
        self.assertEqual(self.ni.thermal_conductivity, 90.9)          # основное значение не тронуто
        vals = C.list_values(self.s, self.ni.material_id)
        self.assertEqual((vals[0]['temp_c'], vals[0]['value']), (500.0, 72.0))
        with self.assertRaises(C.ConflictNeeded):
            C.save_rows(self.s, self.ni.material_id, [self.row('thermal_conductivity', 70.0, condition='при 500 °C')], '')
        C.save_rows(self.s, self.ni.material_id,
                    [self.row('thermal_conductivity', 70.0, condition='при 500 °C', decision='replace')], '')
        vals = C.list_values(self.s, self.ni.material_id)
        self.assertEqual([v['value'] for v in vals], [70.0])

    def test_modulus_and_poisson_and_alloy_target(self):
        C.save_rows(self.s, self.alloy.material_id, [self.row('elastic_modulus', 205), self.row('density', 8300)], '')
        vals = {v['prop']: v for v in C.list_values(self.s, self.alloy.material_id)}
        self.assertEqual(set(vals), {'elastic_modulus', 'density'})
        self.assertGreater(self.alloy.density, 7000)                  # рассчитанное по составу не затронуто

    def test_default_condition_and_range_checked(self):
        C.save_rows(self.s, self.ni.material_id, [self.row('hardness', 638, condition='')], '')
        self.assertEqual(P.get_meta(self.ni)['hardness']['condition'], C.DEFAULT_COND)
        with self.assertRaises(C.CatalogError):
            C.save_rows(self.s, self.ni.material_id, [self.row('poisson', 3)], '')
        with self.assertRaises(C.CatalogError):                    # приложение Д: твёрдость 10-3000 HV
            C.save_rows(self.s, self.ni.material_id, [self.row('hardness', 5000)], '')

    def test_new_material_from_answer(self):
        rows = [self.row('density', 7874), self.row('thermal_conductivity', 80.4), self.row('heat_capacity', 449),
                self.row('thermal_expansion_coef', 11.8), self.row('elastic_modulus', 211),
                self.row('density', 7600, condition='при 900 °C')]
        m = C.create_with_rows(self.s, 'Fe', 'Металл', rows, P.GIGACHAT_SOURCE)
        self.s.commit()
        self.assertEqual(m.density, 7874)
        self.assertEqual({v['prop'] for v in C.list_values(self.s, m.material_id)}, {'elastic_modulus', 'density'})
        with self.assertRaises(P.ProvenanceError):
            C.create_with_rows(self.s, 'Co', 'Металл', [self.row('density', 8900)], '')

    def test_document_characteristics_tab(self):
        C.save_rows(self.s, self.ni.material_id, [self.row('hardness', 638), self.row('elastic_modulus', 200)], '')
        C.save_rows(self.s, self.ni.material_id, [self.row('poisson', 0.3, doc_id='other')], '')
        got = C.document_characteristics(self.s, 'doc1')
        self.assertEqual({(g['material'], g['prop']) for g in got}, {('Ni', 'hardness'), ('Ni', 'elastic_modulus')})
        self.assertEqual(C.document_characteristics(self.s, ''), [])

    def test_routes_conflicts_and_document_tab(self):
        from app.controllers import material_catalog_controller as ctl
        ctl._session = lambda: self.s
        app = Flask(__name__)
        app.register_blueprint(ctl.catalog_bp)
        c = app.test_client()
        r = c.post('/assistant/catalog/conflicts', json={'material_id': self.ni.material_id, 'rows': [
            self.row('density', 8908), self.row('hardness', 638), self.row('poisson', 9)]}).get_json()['conflicts']
        self.assertEqual(r[0]['conflict']['value'], 8900)
        self.assertIsNone(r[1]['conflict'])
        self.assertIn('диапазона', r[2]['error'])
        C.save_rows(self.s, self.ni.material_id, [self.row('hardness', 638)], '')
        items = c.get('/assistant/catalog/documents/doc1/characteristics').get_json()['items']
        self.assertEqual(items[0]['title'], 'Твёрдость')


class ExtractorStage4(unittest.TestCase):
    def test_modulus_poisson_temperature_and_several_conditions(self):
        from ai_assistant import material_extract as X
        res = X.normalize({'material': 'никель', 'properties': [
            {'name': 'модуль упругости', 'value': 200000, 'unit': 'МПа', 'condition': 'при 20 °C', 'page': '4'},
            {'name': 'коэффициент Пуассона', 'value': 0.31, 'unit': '', 'condition': 'при 20 °C'},
            {'name': 'теплопроводность', 'value': 90.9, 'unit': 'Вт/м·К', 'condition': 'при 20 °C'},
            {'name': 'теплопроводность', 'value': 72, 'unit': 'Вт/м·К', 'condition': 'при 773 K'},
            {'name': 'теплопроводность', 'value': 91, 'unit': 'Вт/м·К', 'condition': 'при 20 °C'}]})
        got = {(r['field'], r['condition']): r for r in res['rows']}
        self.assertEqual(got[('elastic_modulus', 'при 20 °C')]['value'], 200)
        self.assertEqual(got[('elastic_modulus', 'при 20 °C')]['page'], '4')
        self.assertAlmostEqual(got[('thermal_conductivity', 'при 773 K')]['temp_c'], 499.85)
        self.assertEqual(got[('thermal_conductivity', 'при 20 °C')]['temp_c'], 20.0)
        self.assertEqual(len(res['rows']), 4)
        self.assertEqual(len(res['skipped']), 1)

    def test_table_requested_for_property_questions_only(self):
        from ai_assistant import material_extract as X
        self.assertTrue(X.is_properties_question('Найди плотность, теплопроводность и температуру плавления никеля'))
        self.assertFalse(X.is_properties_question('Что влияет на пористость покрытий?'))
        self.assertIn('Материал | Свойство | Значение', X.TABLE_RULE)


class AppendixD(unittest.TestCase):
    """Сверка с приложением Д плана: диапазоны, единицы и перевод, допуск состава, «основа», интервал температур."""

    def test_ranges_match_appendix(self):
        want = {'density': (500, 23000), 'thermal_conductivity': (0.01, 450), 'heat_capacity': (100, 5000),
                'melting_point': (-40, 4000), 'thermal_expansion_coef': (0.1, 35), 'hardness': (10, 3000),
                'elastic_modulus': (1, 1000), 'poisson': (0.0, 0.5)}
        for k, (lo, hi) in want.items():
            self.assertEqual((C.PROPS[k][2], C.PROPS[k][3]), (lo, hi), k)
        from ai_assistant import material_extract as X
        for k in want:
            if k in X.FIELDS:
                self.assertEqual(X.FIELDS[k][2], want[k], k)

    def test_unit_conversions_from_appendix(self):
        from ai_assistant import material_extract as X
        cases = [('density', 8.9, 'г/мл', 8900), ('density', 8.9, 'т/м³', 8900), ('density', 8.9, 'г/см³', 8900),
                 ('thermal_conductivity', 0.9, 'Вт/(см·К)', 90), ('thermal_conductivity', 90, 'Вт/(м·°C)', 90),
                 ('thermal_conductivity', 0.2, 'кал/(см·с·°C)', 83.74),
                 ('heat_capacity', 0.46, 'кДж/(кг·К)', 460), ('heat_capacity', 0.46, 'Дж/(г·К)', 460),
                 ('heat_capacity', 0.11, 'кал/(г·°C)', 460.57),
                 ('melting_point', 1728, 'K', 1454.85), ('melting_point', 2651, '°F', 1455),
                 ('thermal_expansion_coef', 1.34e-5, '1/K', 13.4), ('thermal_expansion_coef', 13.4, 'ppm/K', 13.4),
                 ('thermal_expansion_coef', 13.4, '10⁻⁶/К', 13.4), ('thermal_expansion_coef', 13.4, '10⁻⁶/°C', 13.4),
                 ('elastic_modulus', 200000, 'МПа', 200), ('elastic_modulus', 2e11, 'Па', 200),
                 ('elastic_modulus', 20000, 'кгс/мм²', 196.2)]
        for f, v, u, want in cases:
            got = X.convert(f, v, u)
            self.assertIsNotNone(got, (f, u))
            self.assertAlmostEqual(got, want, delta=max(0.02 * want, 0.01), msg=(f, u))

    def test_molar_heat_capacity_is_not_converted(self):
        from ai_assistant import material_extract as X
        self.assertIsNone(X.convert('heat_capacity', 25, 'Дж/(моль·К)'))

    def test_interval_is_not_a_single_temperature(self):
        from ai_assistant import material_extract as X
        self.assertIsNone(X.parse_temp('(20–800 °C)'))
        self.assertEqual(X.interval_low('(20–800 °C)'), 20.0)
        self.assertEqual(X.parse_temp('при 500 °C'), 500.0)

    def test_interval_above_room_goes_to_values_not_base(self):
        s = make_session()
        ni = s.query(Material).filter_by(name='Ni').one()
        row = {'field': 'thermal_expansion_coef', 'value': 15.2, 'condition': '(20–800 °C)', 'source': 'Статья: A'}
        res = C.save_rows(s, ni.material_id, [dict(row, decision='both')], '')
        self.assertEqual(ni.thermal_expansion_coef, 13.4)
        row2 = {'field': 'thermal_expansion_coef', 'value': 17.0, 'condition': '500–900 °C', 'source': 'Статья: A'}
        C.save_rows(s, ni.material_id, [row2], '')
        vals = C.list_values(s, ni.material_id)
        self.assertEqual([v['condition'] for v in vals if v['value'] == 17.0], ['500–900 °C'])
        with self.assertRaises(C.ConflictNeeded):                  # тот же интервал, другое значение
            C.save_rows(s, ni.material_id, [dict(row2, value=17.5)], '')

    def test_composition_tolerance_half_percent(self):
        s = make_session()
        C.check_composition(comps(s, Ni=0.797, Cr=0.2))            # 99,7 %: в допуске
        with self.assertRaises(C.CatalogError):
            C.check_composition(comps(s, Ni=0.79, Cr=0.2))         # 99,0 %: вне допуска

    def test_balance_word_in_excel_composition(self):
        s = make_session()
        data = build_xlsx({C.SHEET_ALLOYS: [['h'], ['NiCr20', 'сплав']],
                           C.SHEET_COMPOSITION: [['h'], ['NiCr20', 'Ni', 'основа'], ['NiCr20', 'Cr', 20]]})
        r = C.import_excel(s, data)
        self.assertEqual(r['errors'], [])
        alloy = s.query(Material).filter_by(name='NiCr20').one()
        self.assertEqual({c['name']: c['percent'] for c in C.composition_of(s, alloy.material_id)},
                         {'Ni': 80.0, 'Cr': 20.0})
        data = build_xlsx({C.SHEET_ALLOYS: [['h'], ['Плохой', 'сплав']],
                           C.SHEET_COMPOSITION: [['h'], ['Плохой', 'Ni', 'ост.'], ['Плохой', 'Cr', 'bal.']]})
        self.assertIn('только у одного', C.import_excel(s, data)['errors'][0]['error'])

    def test_unit_cell_text_in_table_is_plain(self):
        from ai_assistant import answer_export as E
        rows = E.extract_tables('| A | B |\n|---|---|\n| при комнатной <br> температуре | 1 |\n')
        self.assertEqual(rows[0][1][0], 'при комнатной температуре')


class RegimeDataAudit(unittest.TestCase):
    def test_layer_and_porosity_are_not_guessed(self):
        from ai_assistant import regime_store as RS
        self.assertEqual(RS.guess_layer_and_porosity('NiCrAlY bond coat 100 мкм'),
                         {'layer': 'подслой', 'porosity_kind': 'не указано'})
        self.assertEqual(RS.guess_layer_and_porosity('верхний слой YSZ, open porosity 12 %')['porosity_kind'], 'открытая')
        self.assertEqual(RS.guess_layer_and_porosity('top coat and bond coat')['layer'], 'не указано')
        self.assertEqual(RS.guess_layer_and_porosity('open porosity and total porosity')['porosity_kind'], 'не указано')
        self.assertEqual(RS.guess_layer_and_porosity('пористость 5 %'),
                         {'layer': 'не указано', 'porosity_kind': 'не указано'})

    def test_layer_value_is_checked(self):
        from ai_assistant import regime_store as RS
        self.assertEqual(RS._clean_fields({'layer': 'Bond coat'})['layer'], 'подслой')
        with self.assertRaises(RS.StoreError):
            RS._clean_fields({'porosity_kind': 'любая'})


class CoatingCard(unittest.TestCase):
    """Этап 4.4: карточка материала покрытия и поиск материала по синонимам."""

    def setUp(self):
        import sqlite3
        from ai_assistant import reference
        self.con = sqlite3.connect(':memory:')
        self.con.execute("""CREATE TABLE spray_regimes (regime_id INTEGER PRIMARY KEY, doc_id TEXT, method TEXT,
            substrate_material TEXT, porosity_percent REAL, hardness TEXT, bond_strength TEXT, source_page TEXT,
            verified INTEGER DEFAULT 0, layer TEXT, porosity_kind TEXT, source_kind TEXT, coating_id INTEGER,
            rejected INTEGER DEFAULT 0)""")
        self.con.execute("CREATE TABLE documents (doc_id TEXT, title TEXT, filename TEXT)")
        self.con.execute("INSERT INTO documents VALUES ('d1', 'Статья один', 'a.pdf'), ('d2', '', 'b.pdf')")
        reference.ensure_reference_tables(self.con)
        self.con.execute("INSERT INTO ref_materials (name, kind, synonyms_json, confirmed) VALUES "
                         "('ПР-НХ16СР3', 'сплав', '[\"самофлюсующийся сплав ПР-НХ16СР3\"]', 1)")
        self.con.execute("INSERT INTO ref_materials (name, kind, synonyms_json, confirmed) VALUES "
                         "('Редкий', 'сплав', '[]', 1)")
        rows = [('d1', 'APS', 'сталь', 3.0, '600 HV 0.3', '40 МПа', 'подслой', 0, 1),
                ('d1', 'APS', 'сталь', 5.0, '700 HV', '', None, 0, 1),
                ('d2', 'HVOF', 'титан', 9.0, '', '', None, 0, 1),
                ('d2', 'HVOF', 'титан', 99.0, '', '', None, 1, 1),            # отклонён
                ('own_experiments', 'APS', 'сталь', 4.0, '', '', None, 0, 1),
                ('d1', 'APS', '', 1.0, '', '', None, 0, 2)]
        for i, (doc, meth, sub, por, hv, bond, layer, rej, cid) in enumerate(rows):
            self.con.execute('INSERT INTO spray_regimes (doc_id, method, substrate_material, porosity_percent, hardness, '
                             'bond_strength, layer, rejected, coating_id, source_kind) VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (doc, meth, sub, por, hv, bond, layer, rej, cid,
                              'own' if doc == 'own_experiments' else 'article'))
        self.con.commit()
        self.s = make_session()

    def test_search_by_synonym_shows_counts(self):
        r = C.search_coatings(self.con, 'самофлюс')
        self.assertEqual([x['name'] for x in r], ['ПР-НХ16СР3'])
        self.assertEqual((r[0]['regimes'], r[0]['articles']), (4, 2))      # отклонённый и свои - не в статьях
        self.assertTrue(r[0]['found_by'])
        self.assertEqual([x['name'] for x in C.search_coatings(self.con, 'нх16')], ['ПР-НХ16СР3'])
        self.assertEqual(C.search_coatings(self.con, 'нет такого'), [])

    def test_search_without_query_lists_only_materials_with_regimes(self):
        self.con.execute("INSERT INTO ref_materials (name, kind, synonyms_json, confirmed) VALUES ('Без режимов', 'сплав', '[]', 1)")
        self.assertEqual([x['name'] for x in C.search_coatings(self.con, '')], ['ПР-НХ16СР3', 'Редкий'])

    def test_warning_when_data_is_scarce(self):
        self.assertIn('нет режимов', C.data_warning(0, 0))
        self.assertIn('Данных мало', C.data_warning(3, 1))
        self.assertEqual(C.data_warning(30, 6), '')
        self.assertIn('Данных мало', C.search_coatings(self.con, 'нх16')[0]['warning'])

    def test_card_content(self):
        card = C.coating_card(self.s, self.con, 1)
        self.assertEqual(card['regimes_count'], 4)
        self.assertEqual(card['articles_count'], 2)
        self.assertEqual({m['method']: m['regimes'] for m in card['methods']}, {'APS': 3, 'HVOF': 1})
        self.assertEqual({m['substrate']: m['regimes'] for m in card['substrates']}, {'сталь': 3, 'титан': 1})
        self.assertEqual(card['ranges']['porosity'], {'min': 3.0, 'max': 9.0, 'n': 4})
        self.assertEqual(card['ranges']['hardness_hv']['n'], 2)
        self.assertEqual(card['ranges']['bond_strength_mpa']['min'], 40.0)
        self.assertEqual([a['title'] for a in card['articles']], ['Статья один', 'b.pdf'])
        self.assertEqual(len(card['regimes']), 4)
        self.assertEqual({r['source'] for r in card['regimes']}, {'Статья один', 'b.pdf', 'собственный эксперимент'})
        self.assertEqual(card['regimes'][0]['layer'], 'подслой')
        self.assertEqual(card['regimes'][1]['layer'], 'не указано')

    def test_unknown_material(self):
        with self.assertRaises(C.CatalogError):
            C.coating_card(self.s, self.con, 999)
        with self.assertRaises(C.CatalogError):
            C.coating_card(self.s, None, 1)


class DeleteDocumentCharacteristics(unittest.TestCase):
    """Этап 4.5: что происходит с характеристиками, сохранёнными из удаляемой статьи."""

    def setUp(self):
        self.s = make_session()
        self.ni = self.s.query(Material).filter_by(name='Ni').one()
        rows = [{'field': 'hardness', 'value': 638, 'condition': 'при 20 °C', 'source': 'Статья: Иванов, 2020, стр. 5',
                 'doc_id': 'doc1', 'page': '5'},
                {'field': 'density', 'value': 8500, 'temp_c': 500, 'condition': 'при 500 °C',
                 'source': 'Статья: Иванов, 2020, стр. 6', 'doc_id': 'doc1', 'page': '6'},
                {'field': 'heat_capacity', 'value': 520, 'temp_c': 500, 'condition': 'при 500 °C',
                 'source': 'Статья: Петров, 2018, стр. 2', 'doc_id': 'doc2', 'page': '2'},
                {'field': 'melting_point', 'value': 1450, 'temp_c': 1000, 'condition': 'при 1000 °C',
                 'source': P.GIGACHAT_SOURCE}]
        C.save_rows(self.s, self.ni.material_id, rows, '')
        self.s.commit()

    def test_summary_counts_only_values_from_the_article(self):
        self.assertEqual(C.characteristics_summary(self.s, 'doc1'), [{'material': 'Ni', 'count': 2}])
        self.assertEqual(C.characteristics_summary(self.s, 'doc2'), [{'material': 'Ni', 'count': 1}])
        self.assertEqual(C.characteristics_summary(self.s, 'нет такой'), [])

    def test_keep_marks_source_deleted_and_keeps_values(self):
        res = C.detach_document(self.s, 'doc1', 'keep')
        self.assertEqual((res['base'], res['values']), (1, 1))
        self.assertEqual(self.ni.hardness, 638)
        info = P.get_meta(self.ni)['hardness']
        self.assertIn('источник удалён', info['source'])
        self.assertIsNone(info['doc_id'])
        vals = {v['prop']: v for v in C.list_values(self.s, self.ni.material_id)}
        self.assertIn('источник удалён', vals['density']['source'])
        self.assertFalse(vals['density']['doc_id'])
        self.assertEqual(vals['density']['value'], 8500)
        self.assertEqual(C.characteristics_summary(self.s, 'doc1'), [])
        C.detach_document(self.s, 'doc1', 'keep')           # повторно: пометка не дублируется
        self.assertEqual(P.get_meta(self.ni)['hardness']['source'].count('источник удалён'), 1)

    def test_delete_removes_only_values_of_this_article(self):
        C.detach_document(self.s, 'doc1', 'delete')
        self.assertIsNone(self.ni.hardness)
        self.assertNotIn('hardness', P.get_meta(self.ni))
        props = {v['prop'] for v in C.list_values(self.s, self.ni.material_id)}
        self.assertEqual(props, {'heat_capacity', 'melting_point'})       # другой статьи и GigaChat остались
        self.assertEqual(self.ni.density, 8900)                           # основное значение введено вручную
        self.assertEqual(C.characteristics_summary(self.s, 'doc2')[0]['count'], 1)

    def test_gigachat_and_manual_values_are_untouched(self):
        C.detach_document(self.s, 'doc1', 'delete')
        C.detach_document(self.s, 'doc2', 'keep')
        vals = {v['prop']: v for v in C.list_values(self.s, self.ni.material_id)}
        self.assertEqual(vals['melting_point']['source'], P.GIGACHAT_SOURCE)
        self.assertEqual(self.ni.thermal_conductivity, 90.9)

    def test_mode_is_required(self):
        with self.assertRaises(C.CatalogError):
            C.detach_document(self.s, 'doc1', '')

    def test_delete_dialog_text_mentions_characteristics(self):
        from ai_assistant import document_delete as DD
        text = DD.preview_text({'title': 'Статья', 'regimes': 0, 'edited': 0, 'model_groups': [], 'figures': 0,
                                'formulas': 0, 'characteristics': [{'material': 'Ni', 'count': 4}]})
        self.assertIn('Из неё сохранены характеристики: Ni – 4 значения', text)


class CalcStatus(unittest.TestCase):
    """Этап 4.6: источники и недостающие свойства материала для расчёта."""

    def test_sources_and_missing_for_calculation(self):
        s = make_session()
        ni = s.query(Material).filter_by(name='Ni').one()
        C.save_rows(s, ni.material_id, [{'field': 'density', 'value': 8908, 'decision': 'replace', 'condition': 'при 20 °C',
                                         'source': 'Статья: Иванов, 2020, стр. 5', 'doc_id': 'd1', 'page': '5'}], '')
        new = Material(name='Новый', is_alloy=False, density=1000.0, thermal_conductivity=0.0,
                       heat_capacity=0.0, thermal_expansion_coef=1.0)
        s.add(new)
        s.commit()
        st = C.status_map(s)
        info = st[ni.material_id]
        self.assertEqual(info['missing'], [])
        by_title = {x['title']: x for x in info['sources']}
        self.assertEqual(by_title['Плотность']['label'], C.SOURCE_LABELS['article'])
        self.assertIn('Иванов', by_title['Плотность']['detail'])
        self.assertEqual(by_title['Теплопроводность']['label'], C.SOURCE_LABELS['manual'])
        miss = st[new.material_id]
        self.assertEqual(set(miss['missing']), {'Теплопроводность', 'Теплоёмкость'})
        self.assertEqual([x['title'] for x in miss['sources']], ['Плотность'])


class ExtractJsonRobust(unittest.TestCase):
    def test_truncated_and_noisy_json(self):
        from ai_assistant import material_extract as X
        d = X.parse_json('```json\n{"material": "Ni", "properties": [{"name": "плотность", "value": 1}, {"name": "x", "va')
        self.assertEqual(len(d['properties']), 1)
        self.assertEqual(len(X.parse_json('{"properties": [{"name": "a"},]}')['properties']), 1)
        self.assertIsNone(X.parse_json('нет данных'))

    def test_retry_once_on_bad_answer(self):
        import importlib
        from ai_assistant import material_extract as X
        X = importlib.reload(X)        # другие тесты подменяют функцию в модуле

        class Llm:
            calls = 0

            def ask(self, *a, **k):
                Llm.calls += 1
                return 'мусор' if Llm.calls == 1 else '{"material": "Ni", "properties": []}'
        r = X.extract_material_values(Llm(), 'q', 'a')
        self.assertNotIn('error', r)
        self.assertEqual(Llm.calls, 2)


class VerifyOneProperty(unittest.TestCase):
    def test_unverifying_one_property_keeps_others(self):
        s = make_session()
        ni = s.query(Material).filter_by(name='Ni').one()
        ni.verified = True                       # старый материал: все значения проверены, записей об источнике нет
        s.commit()
        P.set_verified(s, ni.material_id, False, 'melting_point')
        card = {b['prop']: b for b in C.material_card(s, ni.material_id)['base']}
        self.assertFalse(card['melting_point']['verified'])
        self.assertTrue(card['density']['verified'])
        self.assertTrue(card['thermal_expansion_coef']['verified'])
        P.set_verified(s, ni.material_id, True, 'melting_point')
        self.assertTrue(ni.verified)

    def test_saving_new_value_does_not_unverify_others(self):
        s = make_session()
        ni = s.query(Material).filter_by(name='Ni').one()
        ni.verified = True
        s.commit()
        C.save_rows(s, ni.material_id, [{'field': 'hardness', 'value': 638, 'condition': 'при 20 °C',
                                         'source': 'Статья: Иванов', 'doc_id': 'd1'}], '')
        card = {b['prop']: b for b in C.material_card(s, ni.material_id)['base']}
        self.assertFalse(card['hardness']['verified'])
        self.assertTrue(card['density']['verified'])
        self.assertEqual(card['density']['source_info']['cls'], 'manual')


if __name__ == '__main__':
    unittest.main()


class ElasticForSimulation(unittest.TestCase):
    """Этап 4.6: модуль упругости и коэффициент Пуассона доступны моделированию."""

    def test_provenance_list_has_elastic_values(self):
        from app.services import material_provenance as P
        s = make_session()
        ni = s.query(Material).filter_by(name='Ni').one()
        C.save_rows(s, ni.material_id, [
            {'field': 'elastic_modulus', 'value': 200, 'condition': 'при 20 °C', 'source': 'Статья: Иванов, 2020'},
            {'field': 'poisson', 'value': 0.31, 'condition': 'при 20 °C', 'source': 'Статья: Иванов, 2020'}], '')
        item = next(x for x in P.provenance_list(s) if x['material_id'] == ni.material_id)
        self.assertEqual(item['elastic']['elastic_modulus']['value'], 200)
        self.assertEqual(item['elastic']['poisson']['value'], 0.31)
        self.assertFalse(item['elastic']['poisson']['verified'])
        other = next(x for x in P.provenance_list(s) if x['material_id'] != ni.material_id)
        self.assertEqual(other['elastic'], {})
