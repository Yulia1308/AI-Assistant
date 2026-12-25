# -*- coding: utf-8 -*-
"""Проверка ask() на заглушках (без chromadb и GigaChat). Запуск из корня проекта."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ai_assistant import rag_pipeline  # noqa: E402
from ai_assistant.rag_pipeline import RAGPipeline  # noqa: E402


class FakeDB:
    DOCS = {
        'docA': {'title': 'Исследование открытой пористости', 'citation': 'Стручков Н.Ф. Исследование открытой пористости'},
        'docB': {'title': 'Импульсные камеры сгорания', 'citation': 'Харламов Ю.А. Импульсные камеры сгорания'},
    }
    def get_document(self, doc_id):
        return self.DOCS.get(doc_id)


class FakeIndexer:
    def __init__(self, items):
        self.items = items
        self.last_where = None
    def search(self, query, n_results=5, where=None, **kw):
        self.last_where = where
        out = self.items
        if where:
            allowed = where['doc_id']['$in']
            out = [i for i in out if i['metadata']['doc_id'] in allowed]
        return out[:n_results]


class FakeLexical:
    """Заглушка лексического поиска (BM25): в этих тестах проверяется постобработка ответа."""
    def search(self, query, n_results=5):
        return []


@pytest.fixture(autouse=True)
def _lexical_gate_off(monkeypatch):
    # проверка «вне темы» по словам здесь не тестируется (для неё есть отдельные тесты)
    monkeypatch.setattr(rag_pipeline, 'LEXICAL_GATE', False)


class FakeLLM:
    model = 'fake'
    def __init__(self, answer):
        self.answer = answer
        self.prompt = None
    def ask(self, messages, max_tokens=0, temperature=0):
        self.prompt = messages[0]['content']
        return self.answer


def make(answer):
    p = object.__new__(RAGPipeline)
    chunks = [
        {'id': 'c1', 'text': 'Наименьшее значение 1,64% открытой пористости, режим №6, I=280-300A, U=35В, L=130мм.',
         'metadata': {'document_id': 'docA', 'filename': 'a.pdf'}, 'distance': 0.3},
        {'id': 'c2', 'text': 'Единичный рабочий цикл детонационно-газового напыления включает четыре стадии.',
         'metadata': {'document_id': 'docB', 'filename': 'b.pdf'}, 'distance': 0.5},
    ]
    p.search = lambda q, n_results=5, **kw: chunks
    p._detect_query_language = lambda q: 'ru'
    p._translate_query = lambda q, l: q
    p.db = FakeDB()
    p.formula_extractor = None
    p.image_extractor = object()
    p.formula_indexer = FakeIndexer([])
    p.figure_indexer = FakeIndexer([
        {'text': 'Рис.1 Пористость покрытия', 'metadata': {'doc_id': 'docA', 'image_path': 'x/a1.png', 'filename': 'a.pdf'}, 'distance': 0.9},
        {'text': 'Схема катодного распыления', 'metadata': {'doc_id': 'docZ', 'image_path': 'x/z1.png', 'filename': 'z.pdf'}, 'distance': 0.4},
    ])
    p.llm_client = FakeLLM(answer)
    p._lexical = FakeLexical()
    return p


def test_renumber_verify_figures():
    # модель сослалась на источник 1 (docA) и выдумала 99 %
    p = make('Пористость составила 1,64 % [1]. Ещё одно значение 99 % [1]. Четыре стадии цикла [2].')
    r = p.ask('какая пористость покрытия')
    assert 'Экземпляр' not in r['answer']
    print(r['answer'])
    assert '99' in r['answer'] and 'не найдено ни в одном' in r['answer'], 'предупреждение о выдуманном числе'
    assert [s['doc_id'] for s in r['sources']] == ['docA', 'docB']
    # рисунки только из процитированных документов (docZ отфильтрован)
    assert [f['doc_id'] for f in r['figures']] == ['docA'], r['figures']
    assert r['figures'][0]['source_num'] == 1
    assert p.figure_indexer.last_where == {'doc_id': {'$in': ['docA', 'docB']}}
    assert 'Источник 1: Исследование открытой пористости' in p.llm_client.prompt


def test_uncited_source_dropped_and_renumbered():
    p = make('Четыре стадии цикла [2].')
    r = p.ask('вопрос про камеры')
    assert r['answer'].startswith('Четыре стадии цикла [1]'), r['answer']
    assert [s['doc_id'] for s in r['sources']] == ['docB']
    assert [s['source_num'] for s in r['sources']] == [1]
    assert r['figures'] == []  # у docB нет рисунков


def test_invalid_citation_removed():
    p = make('Пористость 1,64 % [1, 7].')
    r = p.ask('пористость')
    assert '[1]' in r['answer'] and '7' not in r['answer'].split('\n')[0]


def test_refusal_hides_sources_and_figures():
    p = make('В найденных источниках этого нет.')
    r = p.ask('импульсные камеры сгорания')
    assert r['sources'] == [] and r['figures'] == [], r


def test_uncited_answer_has_no_figures():
    p = make('Пористость зависит от режима.')
    r = p.ask('пористость')
    assert r['figures'] == []
    assert len(r['sources']) == 2  # источники не скрываем, ответ просто без ссылок


def test_simple_math_unwrapped():
    p = make('Напряжение $U = 35$ В, добавка $\\mathrm{Al}_2\\mathrm{O}_3$, пористость $1{,}64\\%$ [1].')
    r = p.ask('пористость')
    assert r['answer'].startswith('Напряжение U = 35 В, добавка Al₂O₃, пористость 1,64% [1].'), r['answer']


def test_placeholder_caption_figures_skipped():
    p = make('Пористость 1,64 % [1].')
    p.figure_indexer = FakeIndexer([
        {'text': 'Рисунок 1 (без подписи в тексте)', 'metadata': {'doc_id': 'docA', 'image_path': 'x/cover.png', 'filename': 'a.pdf'}, 'distance': 0.5},
        {'text': 'Рис.1 Пористость покрытия', 'metadata': {'doc_id': 'docA', 'image_path': 'x/a1.png', 'filename': 'a.pdf'}, 'distance': 0.9},
    ])
    r = p.ask('пористость')
    assert [f['image_path'] for f in r['figures']] == ['x/a1.png'], r['figures']


@pytest.mark.parametrize('lexical_fails, has_sources', [(False, True), (True, True), (True, False)])
def test_lexical_gate_with_empty_or_failed_bm25(monkeypatch, lexical_fails, has_sources):
    monkeypatch.setattr(rag_pipeline, 'LEXICAL_GATE', True)
    pipeline = make('Пористость 1,64 % [1].')

    def fail(*args, **kwargs):
        raise RuntimeError('BM25 temporarily unavailable')

    if lexical_fails:
        pipeline._lexical.search = fail
    if not has_sources:
        pipeline.search = lambda *args, **kwargs: []
    result = pipeline.ask('пористость')
    assert bool(result.get('off_topic')) is not lexical_fails
    assert bool(result.get('sources')) is (lexical_fails and has_sources)
    if lexical_fails and has_sources:
        assert '1,64' in result['answer']


if __name__ == '__main__':
    rag_pipeline.LEXICAL_GATE = False
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and name != 'test_lexical_gate_with_empty_or_failed_bm25':
            fn()
            print('OK ', name)