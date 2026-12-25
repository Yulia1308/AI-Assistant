"""Тесты источника и отметки «проверено» у материалов (на временной базе в памяти)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.models.base import Base  # noqa: E402
from app.models import blade, simulation  # noqa: E402,F401  (нужны для связей модели Material)
from app.models.material import Material, ChemicalElement  # noqa: E402
from app.services import material_provenance as P  # noqa: E402


def _session():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    ni = Material(name='Ni', is_alloy=False, density=8900, thermal_conductivity=90.9, heat_capacity=460,
                  thermal_expansion_coef=13.4, melting_point=1455)
    s.add(ni)
    s.flush()
    s.add(ChemicalElement(name='Ni', type='Металл', material_id=ni.material_id))
    alloy = Material(name='Сплав', is_alloy=True, density=1, thermal_conductivity=1, heat_capacity=1,
                     thermal_expansion_coef=1)
    s.add(alloy)
    s.commit()
    return engine, s, ni, alloy


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.s, self.ni, self.alloy = _session()

    def test_apply_values_marks_unverified_with_source(self):
        ch = P.apply_values(self.s, self.ni, [
            {'field': 'density', 'value': 8908, 'condition': 'при 20 °C'},
            {'field': 'hardness', 'value': 638, 'source': 'Статья «A», стр. 3'}], P.GIGACHAT_SOURCE)
        self.assertEqual(ch[0]['old'], 8900)
        self.assertEqual(self.ni.density, 8908)
        self.assertEqual(self.ni.hardness, 638)
        meta = P.get_meta(self.ni)
        self.assertEqual(meta['density']['source'], P.GIGACHAT_SOURCE)
        self.assertEqual(meta['hardness']['source'], 'Статья «A», стр. 3')
        self.assertFalse(meta['density']['verified'])
        self.assertFalse(self.ni.verified)

    def test_verify_all_and_single(self):
        P.apply_values(self.s, self.ni, [{'field': 'density', 'value': 8908},
                                         {'field': 'hardness', 'value': 638}], P.GIGACHAT_SOURCE)
        P.set_verified(self.s, self.ni.material_id, True, field='density')
        self.assertFalse(self.ni.verified)                       # твёрдость ещё не проверена
        P.set_verified(self.s, self.ni.material_id, True, field='hardness')
        self.assertTrue(self.ni.verified)                        # теперь все свойства из props_meta проверены
        P.set_verified(self.s, self.ni.material_id, False)
        self.assertFalse(self.ni.verified)
        self.assertFalse(all(m['verified'] for m in P.get_meta(self.ni).values()))

    def test_validation(self):
        with self.assertRaises(P.ProvenanceError):
            P.apply_values(self.s, self.ni, [{'field': 'density', 'value': -5}], 'x')
        with self.assertRaises(P.ProvenanceError):
            P.apply_values(self.s, self.ni, [{'field': 'цвет', 'value': 1}], 'x')
        with self.assertRaises(P.ProvenanceError):
            P.apply_values(self.s, self.ni, [{'field': 'density', 'value': 'abc'}], 'x')
        with self.assertRaises(P.ProvenanceError):
            P.apply_values(self.s, self.alloy, [{'field': 'density', 'value': 5}], 'x')   # сплав: свойства по составу
        with self.assertRaises(P.ProvenanceError):
            P.set_verified(self.s, 999, True)

    def test_create_new_element(self):
        rows = [{'field': 'density', 'value': 19300}, {'field': 'thermal_conductivity', 'value': 173},
                {'field': 'heat_capacity', 'value': 132}, {'field': 'thermal_expansion_coef', 'value': 4.5},
                {'field': 'melting_point', 'value': 3422}]
        m = P.create_element_material(self.s, 'W', 'Металл', rows, P.GIGACHAT_SOURCE)
        self.assertEqual(m.density, 19300)
        self.assertEqual(self.s.query(ChemicalElement).filter_by(name='W').count(), 1)
        self.assertFalse(m.verified)
        with self.assertRaises(P.ProvenanceError):
            P.create_element_material(self.s, 'Ta', 'Металл', rows[:2], 'x')      # не хватает обязательных
        with self.assertRaises(P.ProvenanceError):
            P.create_element_material(self.s, 'Ni', 'Металл', rows, 'x')          # уже есть
        with self.assertRaises(P.ProvenanceError):
            P.create_element_material(self.s, 'Zz', 'Неизвестный', rows, 'x')

    def test_check_warnings(self):
        self.assertEqual(P.check_materials(self.s, [self.ni.material_id]), [])     # ввод вручную, без пометок
        P.apply_values(self.s, self.ni, [{'field': 'density', 'value': 8908}], P.GIGACHAT_SOURCE)
        w = P.check_materials(self.s, [self.ni.material_id, self.alloy.material_id])
        self.assertEqual(len(w), 1)
        self.assertIn('GigaChat', w[0])
        self.assertIn('Плотность', w[0])
        P.set_verified(self.s, self.ni.material_id, True)
        self.assertEqual(P.check_materials(self.s, [self.ni.material_id]), [])

    def test_provenance_list(self):
        items = P.provenance_list(self.s)
        self.assertEqual({i['name'] for i in items}, {'Ni', 'Сплав'})
        alloy = [i for i in items if i['is_alloy']][0]
        self.assertEqual(alloy['source'], 'рассчитано по составу')

    def test_migration_adds_columns_and_marks_old_data(self):
        engine = create_engine('sqlite://')
        with engine.begin() as c:
            c.execute(text("CREATE TABLE materials (material_id INTEGER PRIMARY KEY, name TEXT, is_alloy BOOLEAN, "
                           "density FLOAT, hardness FLOAT, thermal_conductivity FLOAT, heat_capacity FLOAT, "
                           "melting_point FLOAT, thermal_expansion_coef FLOAT)"))
            c.execute(text("INSERT INTO materials (name, is_alloy, density, thermal_conductivity, heat_capacity, "
                           "thermal_expansion_coef) VALUES ('Ni', 0, 8900, 90, 460, 13)"))
        P.ensure_material_columns(engine)
        P.ensure_material_columns(engine)                                          # повторный запуск безопасен
        with engine.begin() as c:
            row = c.execute(text("SELECT source, verified FROM materials")).fetchone()
        self.assertEqual(row[0], P.MANUAL_SOURCE)
        self.assertEqual(row[1], 1)


if __name__ == '__main__':
    unittest.main()
