#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_report.py

Выгрузка результата подбора режима в Word: задача, итоговый режим с указанием источника
каждого значения, все варианты, использованные модели и предупреждения.
"""

import io
from datetime import date
from typing import Dict, Optional

from docx import Document
from docx.shared import Pt

from .answer_export import style_document
from .model_builder import fnum as _fn
from .regime_selector import exact_limit_text


def _fmt(v) -> str:
    if v is None or v == '':
        return 'н/д'
    if isinstance(v, float):
        return _fn(v)
    return str(v)


def _table(doc, header, rows):
    t = doc.add_table(rows=1, cols=len(header))
    t.style = 'Table Grid'
    for i, h in enumerate(header):
        cell = t.rows[0].cells[i]
        cell.text = ''
        run = cell.paragraphs[0].add_run(h)
        run.bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = _fmt(val)
    return t


def build_report(result: Dict, variant_number: Optional[int] = None) -> bytes:
    """Собрать документ Word по результату advise(); вернуть содержимое .docx."""
    variants = result.get('variants') or []
    chosen = None
    if variants:
        feasible = [v for v in variants if v['feasible']]
        by_num = {v['number']: v for v in variants}
        chosen = by_num.get(variant_number) or (feasible[0] if feasible else variants[0])

    doc = Document()
    style_document(doc)

    doc.add_heading('Подбор режима напыления', level=1)
    doc.add_paragraph(f'Дата: {date.today().strftime("%d.%m.%Y")}')

    doc.add_heading('1. Задача', level=2)
    method, _, material = result['group'].partition(' | ')
    doc.add_paragraph(f'Метод: {method}. Материал покрытия: {material or "н/д"}.')
    _table(doc, ['Свойство', 'Условие', 'Значение'],
           [[r['name'], r['op_text'], r['value']] for r in result['requirements']])

    doc.add_heading('2. Итоговый режим', level=2)
    if chosen is None:
        doc.add_paragraph('Режим подобрать не удалось.')
    else:
        if not chosen['feasible']:
            doc.add_paragraph('Внимание: выбранный вариант не удовлетворяет требованиям. '
                              + (chosen.get('infeasible_reason') or ''))
        elif not result.get('feasible'):
            doc.add_paragraph(result.get('unreachable_reason', ''))
        models = {m['property']: m for m in result.get('models', [])}
        src_model = ', '.join(
            f'{m["property"]}: R² = {_fn(m["r2"])}, точек {m["n_points"]}' for m in models.values())
        rows = [
            ['Метод напыления', method, 'Задание инженера'],
            ['Материал покрытия', material or 'н/д', 'Задание инженера'],
            ['Дистанция напыления', f'{_fmt(chosen["distance"])} мм',
             f'Подбор по моделям «дистанция + температура» ({src_model})'],
            ['Температура', f'{_fmt(chosen["temperature"])} °C',
             f'Подбор по моделям «дистанция + температура» ({src_model})'],
        ]
        for c in chosen['checks']:
            status = 'выполнено' if c['ok'] else 'НЕ выполнено'
            m = models.get(c['name'])
            rows.append([f'Ожидаемая {c["name"].lower()}',
                         f'{_fmt(c["forecast"])} ({c["op_text"]} {_fmt(c["limit"])}, {status})',
                         'Прогноз модели' + (f' (R² = {_fn(m["r2"])}, точек {m["n_points"]})' if m else '')])
        s = chosen.get('similar_real_regime')
        if s:
            where = f'«{s["doc_title"]}»' if s.get('doc_title') else 'документ из базы'
            page = f', стр. {s["source_page"]}' if s.get('source_page') else ''
            rows.append(['Похожий реальный режим',
                         f'дистанция {_fmt(s["distance_mm"])} мм, температура {_fmt(s["temperature_c"])} °C, '
                         f'пористость {_fmt(s["porosity_percent"])}, твёрдость {_fmt(s["hardness"])}',
                         f'Статья {where}{page}'])
        _table(doc, ['Параметр', 'Значение', 'Откуда взято'], rows)

    doc.add_heading('3. Варианты режима', level=2)
    vrows = []
    for v in variants:
        forecasts = '; '.join(f'{c["name"]}: {_fmt(c["forecast"])}' for c in v['checks'])
        state = 'реализуем' if v['feasible'] else 'нереализуем'
        vrows.append([v['number'], v['title'], f'{_fmt(v["distance"])} мм', f'{_fmt(v["temperature"])} °C',
                      forecasts, state])
    _table(doc, ['№', 'Вариант', 'Дистанция', 'Температура', 'Прогноз', 'Статус'], vrows)
    for v in variants:
        if v.get('infeasible_reason'):
            doc.add_paragraph(f'Вариант {v["number"]}: {v["infeasible_reason"]}')

    if chosen and chosen.get('sensitivity'):
        doc.add_heading('4. Чувствительность выбранного варианта', level=2)
        doc.add_paragraph('Изменение прогноза при увеличении параметра на единицу.')
        _table(doc, ['Свойство', 'на +1 мм дистанции', 'на +1 °C температуры'],
               [[s['name'], s['per_mm'], s['per_degC']] for s in chosen['sensitivity']])

    doc.add_heading('5. Использованные модели', level=2)
    _table(doc, ['Модель', 'R²', 'Точек данных'],
           [[m['key'], _fn(m['r2']), m['n_points']] for m in result.get('models', [])])
    dr = result.get('data_range') or {}
    if dr:
        doc.add_paragraph(
            f'Область данных из статей: дистанция {_fmt(dr["distance"][0])}–{_fmt(dr["distance"][1])} мм, '
            f'температура {_fmt(dr["temperature"][0])}–{_fmt(dr["temperature"][1])} °C. '
            'Рекомендации даны только внутри этой области.')

    doc.add_heading('6. Оговорки', level=2)
    for w in result.get('warnings', []):
        doc.add_paragraph(w, style='List Bullet')
    if result.get('note'):
        doc.add_paragraph(result['note'], style='List Bullet')

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_selection_report(result, variant_number=None, graph_png=None, sources=None, created_at=None,
                           data_mode=None, points=None, regime_card=None, stale=False):
    """Документ Word по результату regime_selector.advise: задача, итоговый режим с источниками, варианты,
    модели, график, статьи, оговорки."""
    from . import regime_selector

    variants = result.get('variants') or []
    table = regime_selector.final_table(result, variant_number)
    chosen = next((v for v in variants if v['number'] == table['variant']), None)

    doc = Document()
    style_document(doc)
    doc.add_heading('Подбор режима напыления', level=1)
    doc.add_paragraph(f'Дата: {created_at or date.today().strftime("%d.%m.%Y")}')

    if stale:
        doc.add_paragraph('Данные изменились после подбора. Приведены сохранённые результаты расчёта. '
                          'График доступен после пересчёта.')

    doc.add_heading('1. Задача', level=2)
    doc.add_paragraph(f'Метод: {result["method"]}. Материал покрытия: {result["material"]}.')
    if data_mode:
        names = {'all': 'все режимы (из статей и собственные эксперименты)',
                 'verified': 'только проверенные режимы и собственные эксперименты',
                 'own': 'только собственные эксперименты'}
        extra = f' Режимов в расчёте: {points}.' if points is not None else ''
        doc.add_paragraph(f'Данные для моделей: {names.get(data_mode, data_mode)}.{extra}')
    _table(doc, ['Свойство', 'Условие', 'Значение'],
           [[r['name'], r['op_text'], f'{exact_limit_text(r["value"])} {r.get("unit", "")}'.strip()] for r in result['requirements']])
    if result.get('allow_risky'):
        doc.add_paragraph('Разрешено использование моделей с высоким риском: результат ориентировочный.')

    doc.add_heading('2. Итоговый режим', level=2)
    if chosen is None:
        doc.add_paragraph('Режим подобрать не удалось.')
    else:
        if not chosen['feasible']:
            doc.add_paragraph('Внимание: выбранный вариант не удовлетворяет требованиям. ' + (chosen.get('infeasible_reason') or ''))
        elif not result.get('feasible'):
            doc.add_paragraph(result.get('unreachable_reason', ''))
        _table(doc, ['Параметр', 'Значение', 'Откуда взято'], table['rows'])

    doc.add_heading('3. Варианты режима', level=2)
    pkeys = [p['key'] for p in variants[0]['params']] if variants else []
    header = ['№', 'Вариант'] + pkeys + ['Прогноз', 'Требования']
    vrows = []
    for v in variants:
        vals = {p['key']: f'{_fn(p["value"])} {p["unit"]}' for p in v['params']}
        forecasts = '; '.join(f'{c["name"]}: {_fn(c["forecast"])} {c["unit"]}' for c in v['checks'])
        state = 'Выполняются по прогнозу' if v['feasible'] else 'Не выполняются по прогнозу'
        vrows.append([v['number'], v['title']] + [vals.get(k, '') for k in pkeys] + [forecasts, state])
    _table(doc, header, vrows)
    for v in variants:
        if v.get('infeasible_reason'):
            doc.add_paragraph(f'Вариант {v["number"]}: {v["infeasible_reason"]}')
    if not result.get('feasible') and result.get('unreachable_reason'):
        doc.add_paragraph(result['unreachable_reason'])

    doc.add_heading('4. Использованные модели', level=2)
    _table(doc, ['Свойство', 'Уравнение', 'R²', 'RMSE', 'Точек', 'Статей', 'Надёжность'],
           [[m['property'], m['equation'], _fn(m['r2']), f'{_fn(m["loo_rmse"])} {m["unit_y"]}', m['n_points'], m.get('n_articles'), m['reliability']]
            for m in result['models']])
    rng = result.get('param_ranges') or {}
    if rng:
        doc.add_paragraph('Диапазоны исходных данных: ' + '; '.join(
            f'{k}: {_fn(v["min"])}–{_fn(v["max"])} {v["unit"]}' for k, v in rng.items()) + '. Рекомендации даны только внутри неё.')
    doc.add_paragraph(result.get('rule', ''))

    if graph_png:
        doc.add_heading('5. График', level=2)
        from docx.shared import Inches
        doc.add_picture(io.BytesIO(graph_png), width=Inches(5.8))
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    if sources:
        doc.add_heading(f'{5 + bool(graph_png)}. Источники данных', level=2)
        for s in sources:
            page = f', стр. {s["page"]}' if s.get('page') else ''
            kind = ' (собственный эксперимент)' if s.get('own') else ''
            doc.add_paragraph(f'{s["title"]}{page}{kind}', style='List Bullet')

    if regime_card:
        doc.add_heading('Карточка ближайшего режима', level=2)
        for item in regime_card['observations']:
            doc.add_heading(f'Наблюдение № {item["regime_id"]}', level=3)
            source = ('Собственный эксперимент' if item['source_kind'] == 'own' else
                      f'{item["doc_title"] or item["doc_id"]}, стр. {item["source_page"] or "—"}')
            doc.add_paragraph(source)
            _table(doc, ['Показатель', 'Значение'], [
                ['Метод', item['method']], ['Покрытие', item['coating_material']],
                ['Подложка', item['substrate_material']], ['Статус', item['state_text']],
                ['Пористость, %', _fmt(item['porosity_percent'])], ['Твёрдость', item['hardness']],
                ['Адгезия', item['bond_strength']], ['Слой', item['layer']],
                ['Вид пористости', item['porosity_kind']], ['Метод измерения', item['meas_method']],
                ['Дата', item['meas_date']], ['Примечание', item['other_properties']],
                ['Автор или файл', item['source_note']], ['Контекст', item['context']],
                ['Дистанция, мм', item['distance_mm']], ['Температура, °C', item['temperature_c']],
                ['Расход порошка', item['feed_rate']],
            ])
            hv = item.get('hardness_details')
            if hv and (hv['spread_hv'] is not None or hv['load_label']):
                _table(doc, ['Твёрдость, HV', 'Разброс, HV', 'Обозначение нагрузки'], [
                    [hv['value_hv'], hv['spread_hv'], 'HV' + hv['load_label'] if hv['load_label'] else '—'],
                ])
            _table(doc, ['Параметр', 'Исходное', 'В основных единицах'], [
                [p['key'], str(p['raw']), f'{_fmt(p["value"])} {p["unit"]}']
                for p in item['parameters']
            ])
            if item['edits']:
                _table(doc, ['Правка', 'Было', 'Стало', 'Дата'],
                       [[e['title'], e['old'], e['new'], e['at']] for e in item['edits']])
    if chosen and chosen['feasible']:
        risky = [f'{m["property"]} — высокий риск.' for m in result['models'] if m['reliability'] == 'высокий риск']
        doc.add_paragraph(' '.join(['По прогнозу требования выполняются.', *risky, 'Требуется экспериментальная проверка.']))

    doc.add_heading(f'{5 + bool(graph_png) + bool(sources)}. Оговорки', level=2)
    for w in result.get('warnings', []):
        doc.add_paragraph(w, style='List Bullet')
    doc.add_paragraph('Прогноз требует экспериментальной проверки.',
                      style='List Bullet')

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
