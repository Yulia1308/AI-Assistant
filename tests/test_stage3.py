"""Тесты этапа 3: исправление и проверка режимов, свои эксперименты, источник данных,
пересчёт моделей, удаление документа и повторная загрузка."""
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl  # noqa: E402

from ai_assistant import conversation_store, document_delete, model_builder, model_sync  # noqa: E402
from ai_assistant import regime_selector, selection_store  # noqa: E402
from ai_assistant import regime_store as S  # noqa: E402
from ai_assistant.database_manager import DatabaseManager  # noqa: E402
from ai_assistant.lexical_search import LexicalIndex  # noqa: E402
from ai_assistant.regime_report import build_selection_report  # noqa: E402
from tests.test_regime_selector import METHOD, MATERIAL, clean_regimes  # noqa: E402


def make_db(tmp):
    """Настоящая схема проекта, два документа: d1 (20 режимов) и d2 (5 режимов другого материала)."""
    db = DatabaseManager(db_path=str(Path(tmp) / 'documents.db'))
    con = db.connection
    S.ensure_regime_columns(con)
    for doc, title in (('d1', 'Статья про плазму'), ('d2', 'Вторая статья')):
        con.execute("INSERT INTO documents (doc_id, filename, title, processed_original_path, processed_text_path) "
                    "VALUES (?,?,?,?,?)", (doc, doc + '.pdf', title, f'processed/{doc}.pdf', f'processed/{doc}.txt'))
        con.execute("INSERT INTO citations (doc_id, citation_text) VALUES (?, ?)", (doc, 'Ссылка ' + doc))
        con.execute("INSERT INTO keywords (doc_id, keyword) VALUES (?, ?)", (doc, 'плазма'))
        con.execute("INSERT INTO formulas (doc_id, latex) VALUES (?, ?)", (doc, 'x=1'))
        con.execute("INSERT INTO figures (doc_id, image_path) VALUES (?, ?)", (doc, f'images/{doc}_0.jpg'))
    for r in clean_regimes():
        params = json.loads(r['params_norm_json'])
        raw = {k: f"{v['value']:g} {v['unit']}" for k, v in params.items()}
        con.execute("""INSERT INTO spray_regimes (regime_id, doc_id, method, substrate_material, coating_material,
                       parameters_json, params_norm_json, porosity_percent, hardness, source_page)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (r['regime_id'], 'd1', r['method'], r['substrate_material'], r['coating_material'],
                     json.dumps(raw, ensure_ascii=False), r['params_norm_json'], r['porosity_percent'],
                     r['hardness'], r['source_page']))
    # второй документ: другой материал, мало точек
    for k, (d, por) in enumerate(((100, 9.0), (150, 7.5), (200, 6.0), (250, 5.0), (300, 4.5)), start=1):
        params = {'Дистанция напыления': {'key': 'Дистанция напыления', 'value': d, 'unit': 'мм', 'kind': 'exact', 'issues': []}}
        con.execute("""INSERT INTO spray_regimes (regime_id, doc_id, method, coating_material, parameters_json,
                       params_norm_json, porosity_percent, source_page) VALUES (?,?,?,?,?,?,?,?)""",
                    (100 + k, 'd2', METHOD, 'Материал Б', json.dumps({'Дистанция напыления': f'{d} мм'}, ensure_ascii=False),
                     json.dumps(params, ensure_ascii=False), por, '2'))
    con.commit()
    return db


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = make_db(self.tmp.name)
        from ai_assistant import reference
        con = self.db.connection
        reference.ensure_reference_tables(con)
        reference.seed(con)
        for name in (MATERIAL, 'Материал Б'):
            reference.add_as_new(con, reference.MATERIALS, name)

    def tearDown(self):
        self.db.connection.close()
        self.tmp.cleanup()

    def edits(self, rid):
        return S.get_edits(self.db.connection, rid)

    def models_for(self, mode='all', material=MATERIAL):
        regimes = S.filter_regimes(self.db.get_all_regimes(), mode)
        return [m for m in model_builder.build_models(regimes)['models'] if m['material'] == material]


class Edits(Base):
    def test_edit_saves_history_and_original(self):
        S.update_regime(self.db, 1, {'porosity_percent': '4,2'})
        S.update_regime(self.db, 1, {'porosity_percent': 5, 'substrate_material': 'Сталь 45'})
        card = S.get_regime_card(self.db, 1)
        original = self.db.connection.execute("SELECT porosity_percent FROM spray_regimes WHERE regime_id = 1").fetchone()[0]
        self.assertEqual(original, 5)
        self.assertEqual(card['original']['porosity_percent'], clean_regimes()[0]['porosity_percent'])   # исходное из статьи
        hist = self.edits(1)
        fields = [(e['field'], e['new']) for e in hist]
        self.assertIn(('porosity_percent', '4.2'), fields)
        self.assertIn(('porosity_percent', '5'), fields)
        self.assertIn(('substrate_material', 'Сталь 45'), fields)
        first = next(e for e in hist if e['new'] == '4.2')
        last = next(e for e in hist if e['new'] == '5')
        self.assertEqual(last['old'], '4.2')                    # каждая правка помнит предыдущее значение
        self.assertTrue(first['at'])
        self.assertEqual(len(card['edits']), 3)

    def test_parameter_edit_changes_normalized_value_and_history(self):
        S.update_regime(self.db, 1, {'parameters': {'Дистанция напыления': '100 мм', 'Ток дуги': '350 А'}})
        card = S.get_regime_card(self.db, 1)
        cur = next(p for p in card['parameters'] if p['key'] == 'Ток дуги')
        self.assertEqual(cur['value'], 350)
        self.assertEqual(cur['raw'], '350 А')
        self.assertTrue(any(e['field'] == 'параметр «Ток дуги»' and e['new'] == '350 А' for e in card['edits']))
        self.assertIn('parameters', card['original'])           # исходный набор параметров сохранён

    def test_absurd_value_rejected(self):
        with self.assertRaises(S.StoreError):
            S.update_regime(self.db, 1, {'porosity_percent': 150})
        self.assertEqual(self.edits(1), [])

    def test_filters(self):
        self.db.connection.execute("UPDATE spray_regimes SET substrate_material = '' WHERE doc_id = 'd2'")
        self.db.connection.commit()
        self.assertEqual(len(S.list_regimes(self.db, doc_id='d2')), 5)
        self.assertEqual(len(S.list_regimes(self.db, material=MATERIAL)), 20)
        self.assertEqual(len(S.list_regimes(self.db, method=METHOD, material='Материал Б')), 5)
        self.assertEqual(len(S.list_regimes(self.db, substrate='-')), 5)
        self.assertEqual(len(S.list_regimes(self.db, substrate='Сталь')), 20)
        S.update_regime(self.db, 2, {'porosity_percent': 3})
        self.assertEqual([r['regime_id'] for r in S.list_regimes(self.db, status='edited')], [2])

    def test_substrate_fill(self):
        self.db.connection.execute("UPDATE spray_regimes SET substrate_material = '' WHERE regime_id = 3")
        self.db.connection.commit()
        r = S.update_regime(self.db, 3, {'substrate_material': 'Сталь 40Х'})
        self.assertEqual(r['substrate_material'], 'Сталь 40Х')


class ReviewTab(Base):
    def break_regime(self):
        self.db.connection.execute("UPDATE spray_regimes SET porosity_percent = 150 WHERE regime_id = 5")
        self.db.connection.commit()

    def test_bad_record_visible_with_reason_then_accepted_after_fix(self):
        self.break_regime()
        item = next(i for i in S.review_items(self.db) if i['regime_id'] == 5)
        self.assertIn('values', item['kinds'])
        self.assertTrue(any('вне диапазона' in r['text'] for r in item['reasons']))
        self.assertEqual(S.list_regimes(self.db, status='review')[0]['regime_id'], 5)
        S.update_regime(self.db, 5, {'porosity_percent': 6.4})
        S.set_verified(self.db, 5, True)                       # «Принять»
        self.assertFalse(any(i['regime_id'] == 5 for i in S.review_items(self.db)))
        self.assertEqual(S.get_regime_card(self.db, 5)['state'], 'verified')
        self.assertIn(5, {r['regime_id'] for r in S.filter_regimes(self.db.get_all_regimes(), 'verified')})

    def test_unit_problem_kind(self):
        S.update_regime(self.db, 6, {'parameters': {'Дистанция напыления': '100 мм', 'Ток дуги': '5 абв'}})
        item = next(i for i in S.review_items(self.db, 'units') if i['regime_id'] == 6)
        self.assertEqual(item['kinds'], ['units'])
        self.assertNotIn(6, [i['regime_id'] for i in S.review_items(self.db, 'new_ref')])

    def test_reject_is_kept_but_not_used(self):
        before = {m['property']: m['n_points'] for m in self.models_for()}
        S.set_rejected(self.db, 5, True)
        self.assertEqual(S.get_regime_card(self.db, 5)['state'], 'rejected')
        self.assertEqual(len(S.list_regimes(self.db, status='rejected')), 1)       # хранится
        self.assertFalse(any(i['regime_id'] == 5 for i in S.review_items(self.db)))
        for mode in S.MODES:
            self.assertNotIn(5, {r['regime_id'] for r in S.filter_regimes(self.db.get_all_regimes(), mode)})
        after = {m['property']: m['n_points'] for m in self.models_for()}
        self.assertLess(sum(after.values()), sum(before.values()))

    def test_new_material_link_to_existing(self):
        from ai_assistant import reference
        con = self.db.connection
        reference.ensure_reference_tables(con)
        reference.seed(con)
        con.execute("UPDATE spray_regimes SET coating_material = 'Совсем новый порошок XQ-77', coating_raw = NULL "
                    "WHERE regime_id = 7")
        con.commit()
        reference.apply_to_regime(con, 7)
        item = next(i for i in S.review_items(self.db) if i['regime_id'] == 7)
        self.assertIn('new_ref', item['kinds'])
        target = S.reference_choices(self.db, 'coating_material')[0]
        S.resolve_reference(self.db, 7, 'coating_material', 'link', target['id'])
        row = con.execute("SELECT coating_material, ref_issues FROM spray_regimes WHERE regime_id = 7").fetchone()
        self.assertEqual(row[0], target['name'])
        self.assertFalse(json.loads(row[1] or '[]'))

    def test_new_material_add_as_new(self):
        from ai_assistant import reference
        con = self.db.connection
        reference.ensure_reference_tables(con)
        reference.seed(con)
        con.execute("UPDATE spray_regimes SET coating_material = 'Порошок ZZ-1', coating_raw = NULL WHERE regime_id = 8")
        con.commit()
        reference.apply_to_regime(con, 8)
        self.assertIn('new_ref', next(i for i in S.review_items(self.db) if i['regime_id'] == 8)['kinds'])
        S.resolve_reference(self.db, 8, 'coating_material', 'add')
        self.assertFalse(any(i['regime_id'] == 8 and 'new_ref' in i['kinds'] for i in S.review_items(self.db)))


class Reprocessing(Base):
    def add(self, **kw):
        base = dict(doc_id='d1', method=METHOD, coating_material=MATERIAL, parameters={'Ток дуги': '400 А'},
                    porosity_percent=6.5, source_page='9')
        base.update(kw)
        return self.db.add_regime(**base)

    def test_edited_and_rejected_survive_and_do_not_duplicate(self):
        a = self.add(parameters={'Ток дуги': '410 А'})
        b = self.add(parameters={'Ток дуги': '420 А'})
        c = self.add(parameters={'Ток дуги': '430 А'})
        S.update_regime(self.db, a, {'porosity_percent': 5.5})          # исправлен
        S.set_rejected(self.db, b, True)                                # отклонён
        # повторная обработка статьи: удаление и повторное добавление тех же данных из статьи
        self.db.clear_regimes_for_document('d1')
        ids = {r['regime_id'] for r in self.db.get_all_regimes() if r['doc_id'] == 'd1'}
        self.assertIn(a, ids)
        self.assertIn(b, ids)
        self.assertNotIn(c, ids)                                        # обычная запись заменяется
        self.assertEqual(self.add(parameters={'Ток дуги': '410 А'}), 0)      # исправленная не дублируется
        self.assertEqual(self.add(parameters={'Ток дуги': '420 А'}), 0)      # отклонённая не возвращается
        self.assertGreater(self.add(parameters={'Ток дуги': '430 А'}), 0)
        # исправленное значение осталось
        self.assertEqual(S.get_regime_card(self.db, a)['porosity_percent'], 5.5)
        self.assertEqual(S.get_regime_card(self.db, b)['state'], 'rejected')


class OwnExperiments(Base):
    def workbook(self, rows):
        wb = openpyxl.load_workbook(io.BytesIO(S.build_template()))
        ws = wb.worksheets[0]
        ws.delete_rows(2)
        header = [c.value for c in ws[1]]
        for row in rows:
            ws.append([row.get(h) for h in header])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_excel_two_good_one_bad(self):
        content = self.workbook([
            {'Метод напыления': METHOD, 'Материал покрытия': MATERIAL, 'Пористость, %': 5.1, 'Твёрдость': '640 HV',
             'Дистанция, мм': 150, 'Ток дуги, А': 450, 'Метод измерения': 'шлиф', 'Дата': '2026-10-01'},
            {'Метод напыления': METHOD, 'Материал покрытия': MATERIAL, 'Пористость, %': 4.4, 'Твёрдость': '660 HV',
             'Дистанция, мм': 170, 'Ток дуги, А': 520},
            {'Метод напыления': METHOD, 'Материал покрытия': 'Нет такого материала', 'Пористость, %': 4.0},
        ])
        res = S.import_own_from_excel(self.db, content, source_name='эксперименты.xlsx')
        self.assertEqual(res['added'], 2)
        self.assertEqual(len(res['errors']), 1)
        self.assertIn('Строка 4', res['errors'][0])
        self.assertIn('не найден в справочнике', res['errors'][0])
        own = S.list_regimes(self.db, source='own')
        self.assertEqual(len(own), 2)
        self.assertTrue(all(r['verified'] for r in own))
        self.assertIn('эксперименты.xlsx', own[0]['source_note'])
        self.assertEqual(own[0]['meas_method'], 'шлиф')
        self.assertEqual(own[0]['params']['Ток дуги']['value'], 450)

    def test_bad_unit_and_range_rows_are_reported(self):
        content = self.workbook([
            {'Метод напыления': METHOD, 'Материал покрытия': MATERIAL, 'Пористость, %': 4.0, 'Ток дуги, А': 'abc'},
            {'Метод напыления': METHOD, 'Материал покрытия': MATERIAL, 'Пористость, %': 400},
            {'Метод напыления': METHOD, 'Материал покрытия': MATERIAL},
        ])
        res = S.import_own_from_excel(self.db, content)
        self.assertEqual(res['added'], 0)
        self.assertEqual(len(res['errors']), 3)
        self.assertEqual(S.list_regimes(self.db, source='own'), [])

    def test_own_points_join_models_and_modes_change_point_count(self):
        n_all = len(S.filter_regimes(self.db.get_all_regimes(), 'all'))
        for i, (d, cur) in enumerate(((120, 350), (180, 450), (210, 550))):
            S.add_own_regime(self.db, {'method': METHOD, 'coating_material': MATERIAL, 'porosity_percent': 6 + i,
                                       'hardness': '600 HV', 'parameters': {'Дистанция напыления': f'{d} мм', 'Ток дуги': f'{cur} А'}},
                             strict=True)
        regimes = self.db.get_all_regimes()
        self.assertEqual(len(S.filter_regimes(regimes, 'all')), n_all + 3)
        self.assertEqual(len(S.filter_regimes(regimes, 'own')), 3)
        # проверенные: свои + отмеченные вручную (статейные не проверены)
        self.assertEqual(len(S.filter_regimes(regimes, 'verified')), 3)
        S.set_verified(self.db, 1, True)
        self.assertEqual(len(S.filter_regimes(self.db.get_all_regimes(), 'verified')), 4)
        all_models = self.models_for('all')
        n_points = max(m['n_points'] for m in all_models if m['property'] == 'porosity_percent')
        self.assertEqual(n_points, 23)                          # 20 из статьи + 3 своих участвуют в модели
        own_models = self.models_for('own')
        self.assertTrue(all(m['n_points'] <= 3 for m in own_models))

    def test_strict_rejects_unknown_method(self):
        with self.assertRaises(S.StoreError):
            S.add_own_regime(self.db, {'method': 'какой-то метод', 'coating_material': MATERIAL, 'porosity_percent': 3},
                             strict=True)


class ModelSync(Base):
    def test_correction_changes_model_and_reports_it(self):
        model_sync.recompute(self.db)                           # исходное состояние
        S.update_regime(self.db, 1, {'porosity_percent': 20})
        sync = model_sync.recompute(self.db)
        changed = [c for c in sync['changes'] if c['mode'] == 'all' and c['kind'] == 'changed'
                   and c['property'] == 'porosity_percent']
        self.assertTrue(changed)
        self.assertNotAlmostEqual(changed[0]['before']['r2'], changed[0]['after']['r2'])
        self.assertIn('R²', model_sync.summarize(sync))
        rows = self.db.connection.execute("SELECT COUNT(*) FROM regression_models WHERE data_mode = 'all'").fetchone()[0]
        self.assertGreater(rows, 0)

    def test_too_few_points_removes_model(self):
        model_sync.recompute(self.db)
        before = self.models_for('all', 'Материал Б')
        self.assertTrue(before)
        for rid in (101, 102, 103):
            S.delete_regime(self.db, rid)
        sync = model_sync.recompute(self.db)
        self.assertFalse(self.models_for('all', 'Материал Б'))
        self.assertTrue(any(c['kind'] == 'removed' and c['material'] == 'Материал Б' for c in sync['changes']))
        self.assertTrue(any(s['material'] == 'Материал Б' for s in sync['insufficient']))

    def test_old_selection_gets_stale_warning(self):
        regimes = S.filter_regimes(self.db.get_all_regimes(), 'all')
        result = regime_selector.advise(regimes, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 8}])
        con = self.db.connection
        sel_id = selection_store.save(con, result, result['requirements'], regimes, data_mode='all')
        self.assertFalse(selection_store.get(con, sel_id, regimes)['stale'])
        S.update_regime(self.db, 1, {'porosity_percent': 20})
        regimes2 = S.filter_regimes(self.db.get_all_regimes(), 'all')
        self.assertTrue(selection_store.get(con, sel_id, regimes2)['stale'])

    def test_report_mentions_data_mode(self):
        from docx import Document
        regimes = S.filter_regimes(self.db.get_all_regimes(), 'all')
        result = regime_selector.advise(regimes, METHOD, MATERIAL, [{'field': 'porosity_percent', 'op': '<=', 'value': 8}])
        content = build_selection_report(result, None, None, [], '01.01.2026', data_mode='verified', points=7)
        text = '\n'.join(p.text for p in Document(io.BytesIO(content)).paragraphs)
        self.assertIn('только проверенные режимы и собственные эксперименты', text)
        self.assertIn('Режимов в расчёте: 7', text)


class Excel(Base):
    def test_export_contains_only_filtered_rows(self):
        S.set_verified(self.db, 1, True)
        S.set_verified(self.db, 2, True)
        items = S.list_regimes(self.db, status='verified')
        wb = openpyxl.load_workbook(io.BytesIO(S.export_to_excel(items, 'status = verified')))
        ws = wb['Режимы']
        ids = [r[0] for r in ws.iter_rows(min_row=2, values_only=True)]
        self.assertEqual(sorted(ids), [1, 2])
        header = [c.value for c in ws[1]]
        self.assertTrue(any('Ток дуги' in str(h) for h in header))     # параметры тоже выгружаются
        self.assertIn('Фильтры', wb.sheetnames)


class FakeCollection:
    """Минимальная замена коллекции ChromaDB для проверки удаления."""

    def __init__(self, items, fail_delete=False):
        self.items = dict(items)            # id -> (text, meta)
        self.fail_delete = fail_delete

    def count(self):
        return len(self.items)

    def get(self, where=None, include=None):
        ids = [i for i, (t, m) in self.items.items() if not where or all(m.get(k) == v for k, v in where.items())]
        return {'ids': ids, 'documents': [self.items[i][0] for i in ids], 'metadatas': [self.items[i][1] for i in ids],
                'embeddings': None}

    def delete(self, ids):
        if self.fail_delete:
            raise RuntimeError('индекс недоступен')
        for i in ids:
            self.items.pop(i, None)

    def add(self, ids, documents, metadatas, embeddings=None):
        for i, t, m in zip(ids, documents, metadatas):
            self.items[i] = (t, m)


class Indexer:
    def __init__(self, items, **kw):
        self.collection = FakeCollection(items, **kw)


class DocumentDeletion(Base):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name) / 'project'
        (self.root / 'processed').mkdir(parents=True)
        (self.root / 'images').mkdir()
        self.files = [self.root / 'processed' / n for n in ('d1.pdf', 'd1.txt', 'd2.pdf', 'd2.txt')] + \
                     [self.root / 'images' / 'd1_0.jpg', self.root / 'images' / 'd2_0.jpg']
        for f in self.files:
            f.write_text('x')
        self.text = Indexer({
            't1': ('Покрытие NiCrBSi наплавляют лазером при высокой мощности', {'document_id': 'd1', 'filename': 'd1.pdf'}),
            't2': ('Керамика из диоксида циркония защищает лопатки турбины', {'document_id': 'd2', 'filename': 'd2.pdf'}),
        })
        self.formulas = Indexer({'f1': ('x=1', {'doc_id': 'd1'}), 'f2': ('y=2', {'doc_id': 'd2'})})
        self.figs = Indexer({'g1': ('рис', {'doc_id': 'd1'}), 'g2': ('рис', {'doc_id': 'd2'})})
        self.indexers = [self.text, self.formulas, self.figs]
        self.lex = LexicalIndex(self.text.collection)

    def delete(self, doc='d1', **kw):
        return document_delete.delete_document(self.db, doc, indexers=self.indexers, lexical=self.lex, root=self.root, **kw)

    def count(self, table, doc):
        return self.db.connection.execute(f'SELECT COUNT(*) FROM {table} WHERE doc_id = ?', (doc,)).fetchone()[0]

    def test_preview_counts_and_text(self):
        S.update_regime(self.db, 1, {'porosity_percent': 5})
        S.update_regime(self.db, 2, {'porosity_percent': 5})
        p = document_delete.preview(self.db, 'd1')
        self.assertEqual((p['regimes'], p['edited']), (20, 2))
        self.assertEqual(p['model_groups'], [{'method': METHOD, 'material': MATERIAL}])
        text = document_delete.preview_text(p)
        self.assertIn('Статья про плазму', text)
        self.assertIn('исправлено вручную: 2', text)
        self.assertIn('исправления будут потеряны', text)
        self.assertIn(MATERIAL, text)

    def test_delete_removes_everything_and_recalculates(self):
        model_sync.recompute(self.db)
        self.assertTrue(self.models_for('all'))
        self.assertTrue(self.lex.search('наплавляют лазером', 5))       # до удаления ответ находится
        report = self.delete('d1')
        self.assertTrue(report['deleted'])
        for table in ('spray_regimes', 'figures', 'formulas', 'citations', 'keywords'):
            self.assertEqual(self.count(table, 'd1'), 0, table)
        self.assertIsNone(self.db.connection.execute("SELECT 1 FROM documents WHERE doc_id = 'd1'").fetchone())
        # соседний документ не тронут
        for table in ('spray_regimes', 'figures', 'formulas', 'citations', 'keywords'):
            self.assertGreater(self.count(table, 'd2'), 0, table)
        # индексы: смысловой (текст, формулы, рисунки) и словесный
        self.assertEqual(list(self.text.collection.items), ['t2'])
        self.assertEqual(list(self.formulas.collection.items), ['f2'])
        self.assertEqual(list(self.figs.collection.items), ['g2'])
        self.assertEqual(self.lex.search('наплавляют лазером', 5), [])
        self.assertTrue(self.lex.search('диоксида циркония', 5))
        # файлы
        self.assertFalse((self.root / 'processed' / 'd1.pdf').exists())
        self.assertFalse((self.root / 'images' / 'd1_0.jpg').exists())
        self.assertTrue((self.root / 'processed' / 'd2.pdf').exists())
        # модели пересчитаны: группы документа d1 больше нет
        self.assertFalse(self.models_for('all'))
        self.assertTrue(report['models']['changes'])
        self.assertTrue(self.models_for('all', 'Материал Б'))

    def test_failure_rolls_everything_back(self):
        self.formulas.collection.fail_delete = True               # второй индекс «падает»
        with self.assertRaises(document_delete.DeleteError):
            self.delete('d1')
        self.assertIsNotNone(self.db.connection.execute("SELECT 1 FROM documents WHERE doc_id = 'd1'").fetchone())
        self.assertEqual(self.count('spray_regimes', 'd1'), 20)
        self.assertEqual(self.count('figures', 'd1'), 1)
        self.assertIn('t1', self.text.collection.items)           # уже удалённые фрагменты возвращены
        self.assertTrue((self.root / 'processed' / 'd1.pdf').exists())

    def test_conversation_references_are_marked_not_deleted(self):
        con = self.db.connection
        conv = conversation_store.create_conversation(con)
        conversation_store.add_message(con, conv, 'user', 'Что с пористостью?')
        conversation_store.add_message(con, conv, 'assistant', 'Пористость падает [1][2].', origin='articles',
                                       sources=[{'source_num': 1, 'citation': 'Статья 1', 'doc_id': 'd1', 'filename': 'd1.pdf'},
                                                {'source_num': 2, 'citation': 'Статья 2', 'doc_id': 'd2', 'filename': 'd2.pdf'}],
                                       figures=[{'doc_id': 'd1', 'image_path': 'images/d1_0.jpg', 'caption': 'рис'}])
        self.delete('d1')
        msgs = conversation_store.get_conversation(con, conv)['messages']
        self.assertEqual(msgs[1]['text'], 'Пористость падает [1][2].')      # ответ остаётся
        self.assertEqual([s['deleted'] for s in msgs[1]['sources']], [True, False])
        self.assertTrue(msgs[1]['figures'][0]['deleted'])

    def test_repeat_upload_is_recognised_by_sha256(self):
        f = self.root / 'new.pdf'
        f.write_bytes(b'%PDF-1.4 one article')
        sha = document_delete.sha256_of(f)
        self.assertIsNone(document_delete.find_duplicate(self.db.connection, sha))
        # документ добавляется под идентификатором из первых 16 символов суммы
        self.db.connection.execute("INSERT INTO documents (doc_id, filename, title) VALUES (?,?,?)",
                                   (sha[:16], 'new.pdf', 'Новая статья'))
        self.db.connection.commit()
        dup = document_delete.find_duplicate(self.db.connection, sha)
        self.assertEqual(dup['title'], 'Новая статья')
        # то же содержимое под другим именем - тоже дубликат
        g = self.root / 'copy.pdf'
        g.write_bytes(b'%PDF-1.4 one article')
        self.assertIsNotNone(document_delete.find_duplicate(self.db.connection, document_delete.sha256_of(g)))
        # после удаления файл можно загрузить снова
        document_delete.delete_document(self.db, sha[:16], indexers=[], root=self.root)
        self.assertIsNone(document_delete.find_duplicate(self.db.connection, sha))

    def test_remember_hash_for_legacy_documents(self):
        document_delete.remember_hash(self.db.connection, 'd2', 'f' * 64)
        self.assertEqual(document_delete.find_duplicate(self.db.connection, 'f' * 64)['doc_id'], 'd2')


class Routes(Base):
    def setUp(self):
        super().setUp()
        from flask import Flask
        from tests.test_material_routes import _load_controller
        self.ctl = _load_controller()
        self.text = Indexer({'t1': ('текст', {'document_id': 'd1'})})
        pipe = types.SimpleNamespace(db=self.db, indexer=self.text, formula_indexer=Indexer({}), figure_indexer=Indexer({}),
                                     _lexical=None)
        self.ctl.get_pipeline = lambda: pipe
        app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app', 'templates'))
        app.secret_key = 'x'
        app.register_blueprint(self.ctl.assistant_bp)
        self.client = app.test_client()

    def test_table_card_update_flow(self):
        t = self.client.get('/assistant/regimes/table?material=' + MATERIAL).get_json()
        self.assertEqual(t['total'], 20)
        r = self.client.post('/assistant/regimes/1/update', json={'porosity_percent': 9.9}).get_json()
        self.assertEqual(r['item']['porosity_percent'], 9.9)
        self.assertIn('Модели пересчитаны', r['models_text'])
        card = self.client.get('/assistant/regimes/1').get_json()['item']
        self.assertEqual(card['edits'][0]['new'], '9.9')
        self.assertEqual(self.client.post('/assistant/regimes/1/update', json={'porosity_percent': 500}).status_code, 400)
        self.assertEqual(self.client.get('/assistant/regimes/99999').status_code, 404)

    def test_review_accept_reject_count(self):
        self.db.connection.execute("UPDATE spray_regimes SET porosity_percent = 150 WHERE regime_id = 4")
        self.db.connection.commit()
        d = self.client.get('/assistant/regimes/review').get_json()
        self.assertEqual(d['to_review'], 1)
        self.assertEqual(self.client.get('/assistant/regimes/review/count').get_json()['count'], 1)
        self.assertEqual(self.client.post('/assistant/regimes/4/reject', json={}).get_json()['item']['state'], 'rejected')
        self.assertEqual(self.client.get('/assistant/regimes/review/count').get_json()['count'], 0)

    def test_import_and_export_routes(self):
        wb = openpyxl.load_workbook(io.BytesIO(S.build_template()))
        ws = wb.worksheets[0]
        ws.delete_rows(2)
        header = [c.value for c in ws[1]]
        for row in ({'Метод напыления': METHOD, 'Материал покрытия': MATERIAL, 'Пористость, %': 5},
                    {'Метод напыления': METHOD, 'Материал покрытия': 'Нет', 'Пористость, %': 5}):
            ws.append([row.get(h) for h in header])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        res = self.client.post('/assistant/regimes/import', data={'file': (buf, 'own.xlsx')},
                               content_type='multipart/form-data').get_json()
        self.assertEqual((res['added'], len(res['errors'])), (1, 1))
        xl = self.client.get('/assistant/regimes/export.xlsx?source=own')
        sheet = openpyxl.load_workbook(io.BytesIO(xl.data))['Режимы']
        self.assertEqual(sheet.max_row, 2)                      # заголовок и одна своя строка

    def test_document_delete_routes(self):
        p = self.client.get('/assistant/documents/d1/delete-preview').get_json()
        self.assertEqual(p['regimes'], 20)
        self.assertIn('Удалить', p['text'])
        self.assertEqual(self.client.get('/assistant/documents/nope/delete-preview').status_code, 404)
        out = self.client.post('/assistant/documents/d1/delete').get_json()
        self.assertTrue(out['deleted'])
        self.assertEqual(self.client.get('/assistant/regimes/table?doc_id=d1').get_json()['total'], 0)
        self.assertEqual(self.client.post('/assistant/documents/d1/delete').status_code, 409)

    def test_pages_render(self):
        for url in ('/assistant/regimes/data', '/assistant/regimes', '/assistant/documents'):
            self.assertEqual(self.client.get(url).status_code, 200, url)


if __name__ == '__main__':
    unittest.main()
