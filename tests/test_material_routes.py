"""Маршруты сохранения свойств материала из ответа ассистента (без GigaChat и без реальной базы)."""
import importlib.util
import os
import sys
import types
import unittest

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_controller():
    sys.path.insert(0, ROOT)
    if 'dotenv' not in sys.modules:
        d = types.ModuleType('dotenv'); d.load_dotenv = lambda *a, **k: None; sys.modules['dotenv'] = d
    if 'app' not in sys.modules:
        pkg = types.ModuleType('app'); pkg.__path__ = [os.path.join(ROOT, 'app')]; sys.modules['app'] = pkg
    rp = types.ModuleType('ai_assistant.rag_pipeline'); rp.RAGPipeline = object
    sys.modules.setdefault('ai_assistant.rag_pipeline', rp)
    spec = importlib.util.spec_from_file_location(
        'app.controllers.assistant_controller', os.path.join(ROOT, 'app', 'controllers', 'assistant_controller.py'))
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = 'app.controllers'
    sys.modules.setdefault('app.controllers', types.ModuleType('app.controllers'))
    sys.modules['app.controllers'].__path__ = [os.path.join(ROOT, 'app', 'controllers')]
    spec.loader.exec_module(mod)
    return mod


class MaterialRoutes(unittest.TestCase):
    def setUp(self):
        self.ctl = _load_controller()
        from app.models.material import Material
        from app.models.base import Base
        from app.models import blade, simulation  # noqa: F401
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()
        self.session.add(Material(name='Никель', is_alloy=False, density=8900, thermal_conductivity=90.9,
                                heat_capacity=460, thermal_expansion_coef=13.4))
        self.session.commit()
        self.ctl._get_session = lambda: self.session
        self.ctl.get_pipeline = lambda: types.SimpleNamespace(llm_client=object())
        self.ctl.material_extract.extract_material_values = lambda llm, q, a: {
            'material': 'никель', 'skipped': [], 'error': None,
            'rows': [{'field': 'melting_point', 'label': 'Температура плавления', 'unit': '°C',
                      'value': 1452.0, 'source_num': 1}]}
        app = Flask(__name__); app.secret_key = 'x'
        app.register_blueprint(self.ctl.assistant_bp, url_prefix='/assistant')
        self.client = app.test_client()

    def test_extract_save_verify(self):
        r = self.client.post('/assistant/materials/extract', json={
            'answer': 'Никель плавится при 1452 °C [1]', 'question': 'q',
            'sources': [{'source_num': 1, 'citation': 'Статья А'}]}).get_json()
        self.assertEqual(len(r['rows']), 1)
        self.assertIsNotNone(r['matched_id'])
        self.assertIn('Статья А', r['rows'][0]['source'])

        s = self.client.post('/assistant/materials/save', json={
            'material_id': r['matched_id'], 'rows': [{'field': 'melting_point', 'value': 1452.0,
                                                      'condition': 'при 20 °C', 'source': r['rows'][0]['source']}]}).get_json()
        self.assertEqual(s['saved'], 1)

        items = self.client.get('/assistant/materials/provenance').get_json()['items']
        nick = [i for i in items if i['name'] == 'Никель'][0]
        self.assertFalse(nick['verified'])

        w = self.client.get(f"/assistant/materials/check?ids={r['matched_id']}").get_json()['warnings']
        self.assertTrue(w)

        self.assertTrue(self.client.post(f"/assistant/materials/{r['matched_id']}/verify",
                                         json={'verified': True}).get_json()['ok'])

    def test_save_new_and_empty(self):
        short = self.client.post('/assistant/materials/save', json={
            'new': {'name': 'Титан', 'type': 'Металл'},
            'rows': [{'field': 'density', 'value': 4500, 'condition': 'при 20 °C', 'source': 'GigaChat'}]})
        self.assertEqual(short.status_code, 400)   # не хватает обязательных свойств
        full = [{'field': f, 'value': v, 'condition': 'при 20 °C', 'source': 'GigaChat'} for f, v in
                [('density', 4500), ('thermal_conductivity', 21.9), ('heat_capacity', 520),
                 ('thermal_expansion_coef', 8.6)]]
        ok = self.client.post('/assistant/materials/save', json={
            'new': {'name': 'Титан', 'type': 'Металл'}, 'rows': full, 'general': True})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.get_json()['created'])
        self.assertEqual(self.client.post('/assistant/materials/save', json={'rows': []}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
