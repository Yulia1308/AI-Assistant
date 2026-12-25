# -*- coding: utf-8 -*-
"""
index_folder.py — проиндексировать все PDF из папки в базу знаний ассистента.

Запуск из корня проекта:
    python scripts/index_folder.py                      # показать, что будет добавлено
    python scripts/index_folder.py --run                # добавить новые файлы из ai_assistant/raw_documents
    python scripts/index_folder.py --run --dir D:\\pdf   # взять файлы из другой папки
    python scripts/index_folder.py --run --force        # переиндексировать и уже добавленные
    python scripts/index_folder.py --run --limit 10     # добавить только первые 10 новых файлов (проверка расхода токенов)
    python scripts/index_folder.py --run --only список_для_индексации.txt   # только файлы из списка (по одному имени в строке)

Уже добавленные файлы (по имени) пропускаются. Для каждого нового файла вызывается GigaChat
(метаданные, режимы напыления, формулы), поэтому на большом числе файлов расходуются токены.
Сервер (python run.py) на время индексации лучше остановить.
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

PERSIST = 'ai_assistant/chroma_db'
DEFAULT_DIR = 'ai_assistant/raw_documents'


def indexed_names():
    path = os.path.join(PERSIST, 'documents.db')
    if not os.path.exists(path):
        return set()
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute('SELECT filename FROM documents')}
    except sqlite3.Error:
        return set()
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run', action='store_true', help='действительно индексировать')
    ap.add_argument('--dir', default=DEFAULT_DIR, help='папка с PDF')
    ap.add_argument('--force', action='store_true', help='переиндексировать уже добавленные')
    ap.add_argument('--limit', type=int, default=0, help='взять только первые N новых файлов (0 = все)')
    ap.add_argument('--only', default='', help='текстовый файл со списком имён PDF (по одному в строке): брать только их')
    args = ap.parse_args()

    if not os.path.isdir(args.dir):
        print(f'Папка не найдена: {args.dir}')
        return

    done = indexed_names()
    only = None
    if args.only:
        with open(args.only, encoding='utf-8') as fh:
            only = {line.strip() for line in fh if line.strip()}
    todo, skipped = [], 0
    for root, _, files in os.walk(args.dir):
        for name in sorted(files):
            if not name.lower().endswith('.pdf'):
                continue
            if only is not None and name not in only:
                continue
            if name in done and not args.force:
                skipped += 1
                continue
            todo.append(os.path.join(root, name))

    if args.limit > 0:
        todo = todo[:args.limit]
    print(f'К индексации: {len(todo)} файлов, уже в базе (пропущено): {skipped}')
    for p in todo:
        print('  -', p)
    if not args.run or not todo:
        if todo:
            print('\nДля индексации запустите с --run')
        return

    from ai_assistant.rag_pipeline import RAGPipeline
    pipeline = RAGPipeline(collection_name='thermal_spray_rag', persist_directory=PERSIST,
                           extract_metadata_via_llm=True, gigachat_model='GigaChat-Pro')
    ok = 0
    for i, path in enumerate(todo, 1):
        print(f'\n[{i}/{len(todo)}] {path}')
        try:
            res = pipeline.add_document(path, force_reindex=args.force)
            if res.get('success'):
                ok += 1
        except Exception as e:
            print(f'   ошибка: {e}')
        time.sleep(2)  # не упираться в лимиты GigaChat
    print(f'\nГотово: добавлено {ok} из {len(todo)}')


if __name__ == '__main__':
    main()
