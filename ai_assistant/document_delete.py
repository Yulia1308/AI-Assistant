# -*- coding: utf-8 -*-
"""
document_delete.py

Удаление документа целиком и защита от повторной загрузки (этап 3.5 плана).

Из статьи программа извлекает фрагменты текста, формулы, рисунки и режимы, а по режимам строит
модели. Поэтому удаляется всё:
  * запись документа, цитаты, ключевые слова;
  * фрагменты из поисковых индексов (текст, формулы, рисунки); смысловой и словесный поиск работают
    по одной коллекции, словесный индекс сбрасывается;
  * рисунки (записи и файлы), формулы;
  * режимы, их история исправлений и отметки проверки;
  * файл оригинала и сохранённый текст;
  * затем пересчитываются модели.

Удаление выполняется целиком: записи базы удаляются в одной транзакции, индексы - до её фиксации
с копией фрагментов. Если на каком-то шаге ошибка, транзакция откатывается, а удалённые фрагменты
индексов возвращаются на место. Файлы удаляются в самом конце, когда база уже сохранена.

Повторная загрузка того же файла распознаётся по контрольной сумме SHA-256: идентификатор документа
- первые 16 символов этой суммы, полная сумма хранится в documents.sha256.
"""

import hashlib
import os
from pathlib import Path
from typing import Dict, List, Optional

from . import model_sync
from . import regime_store


class DeleteError(RuntimeError):
    """Документ не удалён, всё возвращено как было."""


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def ensure_columns(con) -> None:
    have = {r[1] for r in con.execute('PRAGMA table_info(documents)')}
    if have and 'sha256' not in have:
        con.execute('ALTER TABLE documents ADD COLUMN sha256 TEXT')
        con.commit()


def remember_hash(con, doc_id: str, sha256: str) -> None:
    ensure_columns(con)
    con.execute('UPDATE documents SET sha256 = ? WHERE doc_id = ?', (sha256, doc_id))
    con.commit()


def find_duplicate(con, sha256: str) -> Optional[Dict]:
    """Документ с такой же контрольной суммой (или идентификатором - у документов, загруженных раньше,
    сумма не сохранялась, но идентификатор построен из неё)."""
    ensure_columns(con)
    row = con.execute('SELECT doc_id, title, filename FROM documents WHERE sha256 = ? OR doc_id = ?',
                      (sha256, sha256[:16])).fetchone()
    if row is None:
        return None
    return {'doc_id': row[0], 'title': row[1] or row[2], 'filename': row[2]}


def _doc_row(con, doc_id: str):
    ensure_columns(con)
    row = con.execute('SELECT doc_id, title, filename, filepath, processed_text_path, processed_original_path '
                      'FROM documents WHERE doc_id = ?', (doc_id,)).fetchone()
    if row is None:
        raise DeleteError('Документ не найден (возможно, уже удалён)')
    return row


def preview(db, doc_id: str, characteristics: Optional[List[Dict]] = None) -> Dict:
    """Что будет удалено: для окна подтверждения. characteristics - значения материалов, сохранённые из
    этой статьи (считает раздел «Материалы»): [{'material': 'Ni', 'count': 4}]."""
    con = db.connection
    regime_store.ensure_regime_columns(con)
    doc_id_, title, filename, *_ = _doc_row(con, doc_id)
    regimes = con.execute('SELECT regime_id, method, coating_material, edited_at, verified, rejected '
                          'FROM spray_regimes WHERE doc_id = ?', (doc_id,)).fetchall()
    edited = sum(1 for r in regimes if r[3])
    verified = sum(1 for r in regimes if r[4])
    groups = sorted({(r[1] or '', r[2] or '') for r in regimes if r[1] and r[2]})
    # пересчитаются модели тех связок «метод + материал», в которых были режимы этой статьи
    model_groups = [{'method': m, 'material': c} for m, c in groups]
    figures = con.execute('SELECT COUNT(*) FROM figures WHERE doc_id = ?', (doc_id,)).fetchone()[0]
    formulas = con.execute('SELECT COUNT(*) FROM formulas WHERE doc_id = ?', (doc_id,)).fetchone()[0]
    return {'doc_id': doc_id_, 'title': title or filename, 'filename': filename,
            'regimes': len(regimes), 'edited': edited, 'verified': verified,
            'figures': figures, 'formulas': formulas, 'model_groups': model_groups,
            'characteristics': list(characteristics or [])}


def preview_text(p: Dict) -> str:
    """Текст окна подтверждения."""
    text = f"Удалить «{p['title']}»?"
    if p['regimes']:
        text += f" Из неё взято режимов: {p['regimes']}"
        if p['edited']:
            text += f", из них исправлено вручную: {p['edited']} (исправления будут потеряны)"
        text += '.'
        if p['model_groups']:
            text += ' Будут пересчитаны модели: ' + '; '.join(
                f"{g['method']}, {g['material']}" for g in p['model_groups']) + '.'
    if p['figures'] or p['formulas']:
        text += f" Также удалятся рисунки ({p['figures']}) и формулы ({p['formulas']})."
    if p.get('characteristics'):
        text += ' Из неё сохранены характеристики: ' + '; '.join(
            f"{c['material']} – {c['count']} {_values_word(c['count'])}" for c in p['characteristics']) + '.'
    return text


def _values_word(n: int) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return 'значение'
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return 'значения'
    return 'значений'


def _backup(collection, where: Dict) -> Dict:
    data = collection.get(where=where, include=['documents', 'metadatas', 'embeddings'])
    return {'ids': list(data['ids']), 'documents': data.get('documents'),
            'metadatas': data.get('metadatas'), 'embeddings': data.get('embeddings')}


def _restore(collection, backup: Dict) -> None:
    if not backup or not backup['ids']:
        return
    kwargs = {'ids': backup['ids'], 'documents': backup['documents'], 'metadatas': backup['metadatas']}
    emb = backup.get('embeddings')
    if emb is not None and len(emb):
        kwargs['embeddings'] = emb
    collection.add(**kwargs)


def _safe_remove(path: Path, root: Path, removed: List[str], problems: List[str]) -> None:
    try:
        p = path.resolve()
        if root.resolve() not in p.parents:
            return                                  # за пределы проекта не выходим
        if p.is_file():
            p.unlink()
            removed.append(p.name)
    except Exception as e:  # noqa: BLE001
        problems.append(f'{path.name}: {e}')


def _rel(root: Path, value: Optional[str]) -> Optional[Path]:
    if not value:
        return None
    p = Path(str(value).replace('\\', '/'))
    return p if p.is_absolute() else root / p


def delete_document(db, doc_id: str, indexers: List = (), lexical=None, root: Path = None,
                    raw_dir: Path = None) -> Dict:
    """Удалить документ и всё извлечённое из него; пересчитать модели.

    indexers - объекты ChromaIndexer (основной, формулы, рисунки): из их коллекций удаляются фрагменты
    документа; lexical - словесный индекс (сбрасывается). Возвращает отчёт об удалённом."""
    root = Path(root) if root else project_root()
    con = db.connection
    regime_store.ensure_regime_columns(con)
    ensure_columns(con)
    info = preview(db, doc_id)
    _, title, filename, filepath, text_path, orig_path = _doc_row(con, doc_id)
    figure_files = [r[0] for r in con.execute('SELECT image_path FROM figures WHERE doc_id = ?', (doc_id,))]
    regime_ids = [r[0] for r in con.execute('SELECT regime_id FROM spray_regimes WHERE doc_id = ?', (doc_id,))]

    # 1. копия фрагментов индексов (чтобы вернуть, если что-то пойдёт не так)
    backups = []                                    # (collection, backup)
    try:
        for idx in indexers:
            col = idx.collection
            for key in ('document_id', 'doc_id'):
                b = _backup(col, {key: doc_id})
                if b['ids']:
                    backups.append((col, b))
    except Exception as e:  # noqa: BLE001
        raise DeleteError(f'Не удалось прочитать индексы, документ не тронут: {e}')

    # 2. база данных: всё в одной транзакции
    deleted_chunks = 0
    done_cols = []
    try:
        cur = con.cursor()
        for rid in regime_ids:
            cur.execute('DELETE FROM regime_edits WHERE regime_id = ?', (rid,))
        cur.execute('DELETE FROM spray_regimes WHERE doc_id = ?', (doc_id,))
        for table in ('figures', 'formulas', 'citations', 'keywords'):
            cur.execute(f'DELETE FROM {table} WHERE doc_id = ?', (doc_id,))
        cur.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))

        # 3. индексы
        for col, b in backups:
            col.delete(ids=b['ids'])
            done_cols.append((col, b))
            deleted_chunks += len(b['ids'])
        con.commit()
    except Exception as e:  # noqa: BLE001
        con.rollback()
        problems = []
        for col, b in done_cols:
            try:
                _restore(col, b)
            except Exception as restore_error:  # noqa: BLE001
                problems.append(str(restore_error))
        extra = f' (не удалось вернуть фрагменты индекса: {"; ".join(problems)})' if problems else ''
        raise DeleteError(f'Удаление отменено, документ сохранён: {e}{extra}')

    if lexical is not None:
        try:
            lexical._count = -1                     # словесный индекс перестроится при следующем поиске
        except Exception:  # noqa: BLE001
            pass

    # 4. файлы (база уже сохранена; ошибка файла не откатывает удаление, но попадает в отчёт)
    removed, problems = [], []
    for value in (orig_path, text_path, filepath):
        p = _rel(root, value)
        if p is not None:
            _safe_remove(p, root, removed, problems)
    if raw_dir is None:
        raw_dir = root / 'ai_assistant' / 'raw_documents'
    if filename:
        _safe_remove(Path(raw_dir) / filename, root, removed, problems)
    for value in figure_files:
        p = _rel(root, value)
        if p is not None:
            _safe_remove(p, root, removed, problems)

    # 5. модели
    sync = model_sync.recompute(db)
    return {'deleted': True, 'doc_id': doc_id, 'title': info['title'], 'regimes': info['regimes'],
            'edited': info['edited'], 'figures': info['figures'], 'formulas': info['formulas'],
            'chunks': deleted_chunks, 'files_removed': removed, 'file_problems': problems,
            'models': sync, 'models_text': model_sync.summarize(sync)}
