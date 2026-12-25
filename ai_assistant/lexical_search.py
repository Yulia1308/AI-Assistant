# -*- coding: utf-8 -*-
"""
lexical_search.py — лексический (BM25) поиск по фрагментам ChromaDB.

Дополняет семантический поиск: многоязычная модель эмбеддингов видит только
начало фрагмента (~128 токенов) и плохо ловит таблицы с числами и редкие термины.
BM25 находит фрагменты по словам вопроса («открытая пористость», «электродуговая
металлизация»), а результаты затем объединяются с семантическими (см. rrf_merge).
"""
import math
import re
from collections import defaultdict
from typing import Dict, List

_TOKEN_RE = re.compile(r'[a-zа-яё0-9]+', re.IGNORECASE)
_STOP = {
    # русские служебные и вопросительные слова
    'какая', 'какой', 'какие', 'какое', 'каком', 'каких', 'каким', 'какую', 'как', 'что', 'чем', 'это', 'при',
    'для', 'или', 'его', 'ее', 'их', 'над', 'под', 'про', 'без', 'между', 'чтобы', 'если', 'тоже', 'также',
    'такое', 'такой', 'такая', 'такие', 'которые', 'который', 'которая', 'которое', 'используются',
    'используется', 'есть', 'быть', 'был', 'была', 'были', 'можно', 'нужно', 'очень', 'почему', 'зачем',
    'когда', 'где', 'кто', 'чего', 'этот', 'эта', 'эти', 'того', 'так', 'там', 'тут', 'еще', 'уже', 'только',
    'расскажи', 'скажи', 'покажи', 'объясни', 'опиши',
    # английские служебные слова
    'the', 'and', 'for', 'with', 'what', 'which', 'how', 'are', 'is', 'was', 'were', 'be', 'been', 'being',
    'of', 'in', 'on', 'to', 'by', 'at', 'as', 'an', 'it', 'its', 'do', 'does', 'did', 'can', 'could', 'would',
    'should', 'will', 'may', 'might', 'must', 'have', 'has', 'had', 'who', 'whom', 'whose', 'why', 'when',
    'where', 'like', 'about', 'from', 'into', 'such', 'than', 'then', 'there', 'their', 'this', 'that',
    'these', 'those', 'between', 'during', 'after', 'before', 'over', 'under', 'also', 'other', 'more',
    'most', 'some', 'any', 'each', 'many', 'much', 'very', 'tell', 'give', 'show', 'explain', 'describe',
    'used', 'using', 'use', 'make', 'made', 'get', 'got',
}


def _stem(w: str) -> str:
    if w.isdigit():
        return w
    if re.match(r'[а-яё]', w):
        return w[:5] if len(w) <= 7 else w[:6]
    return w[:5]


_REF_RE = re.compile(r'\[\d{1,3}\]|\bet al\b|\bpp?\.\s*\d+|\bvol\.|\bдои\b|\bdoi\b|//', re.IGNORECASE)


def looks_like_references(text: str) -> bool:
    """Фрагмент — список литературы: ключевые слова там повторяются, но ответа нет."""
    return len(_REF_RE.findall(text or '')) >= 5


def tokenize(text: str) -> List[str]:
    out = []
    for w in _TOKEN_RE.findall((text or '').lower()):
        if w in _STOP or (len(w) < 3 and not w.isdigit()):
            continue
        out.append(_stem(w))
    return out


class LexicalIndex:
    K1 = 1.5
    B = 0.75

    def __init__(self, collection):
        self.collection = collection
        self._count = -1
        self._ids: List[str] = []
        self._docs: List[str] = []
        self._metas: List[Dict] = []
        self._len: List[int] = []
        self._ref: List[bool] = []
        self._inv = {}
        self._avg = 1.0

    def _build(self):
        n = self.collection.count()
        if n == self._count:
            return
        data = self.collection.get(include=['documents', 'metadatas'])
        self._ids = list(data['ids'])
        self._docs = list(data['documents'])
        self._metas = [m or {} for m in data['metadatas']]
        inv = defaultdict(list)
        lens = []
        for i, d in enumerate(self._docs):
            toks = tokenize(d)
            lens.append(len(toks))
            tf = defaultdict(int)
            for t in toks:
                tf[t] += 1
            for t, c in tf.items():
                inv[t].append((i, c))
        self._inv = inv
        self._ref = [looks_like_references(d) for d in self._docs]
        self._len = lens
        self._avg = (sum(lens) / len(lens)) if lens else 1.0
        self._count = n

    def search(self, query: str, n_results: int = 10) -> List[Dict]:
        try:
            self._build()
        except Exception as e:  # поиск не должен ломать ответ
            print(f"   Лексический индекс недоступен: {e}")
            return []
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms or not self._docs:
            return []
        N = len(self._docs)
        scores = defaultdict(float)
        matched = defaultdict(set)
        for t in terms:
            plist = self._inv.get(t)
            if not plist:
                continue
            idf = math.log(1 + (N - len(plist) + 0.5) / (len(plist) + 0.5))
            for i, tf in plist:
                denom = tf + self.K1 * (1 - self.B + self.B * self._len[i] / self._avg)
                scores[i] += idf * tf * (self.K1 + 1) / denom
                matched[i].add(t)
        need = 2 if len(terms) >= 3 else 1
        for i in scores:
            if self._ref[i]:
                scores[i] *= 0.25
        ranked = [i for i in scores if len(matched[i]) >= need]
        ranked.sort(key=lambda i: scores[i], reverse=True)
        res = []
        for i in ranked[:n_results]:
            res.append({'id': self._ids[i], 'text': self._docs[i], 'metadata': self._metas[i],
                        'distance': None, 'lexical_score': scores[i],
                        'matched': len(matched[i]), 'query_terms': len(terms)})
        return res


def rrf_merge(semantic: List[Dict], lexical, limit: int, k: int = 60) -> List[Dict]:
    """Объединить ранжированные списки (Reciprocal Rank Fusion).
    lexical — один список или список списков (например, отдельно RU и EN запрос)."""
    if lexical and isinstance(lexical[0], dict):
        lexical = [lexical]
    score: Dict[str, float] = {}
    item: Dict[str, Dict] = {}
    for rank, r in enumerate(semantic):
        score[r['id']] = score.get(r['id'], 0.0) + 1.0 / (k + rank)
        item[r['id']] = r
    best_sem = semantic[0]['distance'] if semantic else 0.5
    for lst in lexical:
        for rank, r in enumerate(lst):
            score[r['id']] = score.get(r['id'], 0.0) + 1.0 / (k + rank)
            if r['id'] not in item:
                r = dict(r)
                r['distance'] = best_sem  # условное значение для лексических находок
                item[r['id']] = r
    order = sorted(score, key=lambda i: score[i], reverse=True)
    return [item[i] for i in order[:limit]]


def is_on_topic(lexical_lists) -> bool:
    """Вопрос по теме базы, если хотя бы в одном фрагменте совпали минимум два слова вопроса
    (для вопросов из одного слова достаточно одного совпадения)."""
    for lst in lexical_lists:
        for r in lst:
            if r.get('matched', 0) >= min(2, r.get('query_terms', 1)):
                return True
    return False
