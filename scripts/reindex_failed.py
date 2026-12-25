# -*- coding: utf-8 -*-
"""
reindex_failed.py — переиндексировать документы, у которых не извлеклись метаданные
(в списке источников они выглядят как «[Ошибка извлечения] имя_файла.pdf»).

Запуск из корня проекта:
    python scripts/reindex_failed.py            # показать список, ничего не менять
    python scripts/reindex_failed.py --run      # переиндексировать (нужен GigaChat)

Делайте бэкап ai_assistant/chroma_db перед --run. Ручные режимы этих документов
(если были) будут перезаписаны заново извлечёнными.
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

PERSIST = 'ai_assistant/chroma_db'
RAW = 'ai_assistant/raw_documents'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run', action='store_true')
    ap.add_argument('--only', default='', help='часть имени файла: переиндексировать только подходящие')
    args = ap.parse_args()

    con = sqlite3.connect(os.path.join(PERSIST, 'documents.db'))
    con.row_factory = sqlite3.Row
    bad = con.execute("SELECT doc_id, filename, title FROM documents "
                      "WHERE title LIKE '[Ошибка извлечения]%' OR title IS NULL OR title = ''").fetchall()
    if args.only:
        bad = [b for b in bad if args.only.lower() in b['filename'].lower()]
    print(f'Документов с ошибкой метаданных: {len(bad)}')
    paths = []
    for r in bad:
        found = None
        for root, _, files in os.walk(RAW):
            if r['filename'] in files:
                found = os.path.join(root, r['filename'])
                break
        print(f"  - {r['filename']}  {'(файл найден)' if found else '(ФАЙЛА НЕТ в raw_documents)'}")
        if found:
            paths.append(found)

    if not args.run or not paths:
        if paths:
            print('\nДля переиндексации запустите с --run')
        return

    from ai_assistant.rag_pipeline import RAGPipeline
    pipeline = RAGPipeline(collection_name='thermal_spray_rag', persist_directory=PERSIST,
                           extract_metadata_via_llm=True, gigachat_model='GigaChat-Pro')
    for i, path in enumerate(paths, 1):
        print(f'\n[{i}/{len(paths)}] {path}')
        try:
            pipeline.add_document(path, force_reindex=True)
        except Exception as e:
            print(f'   {e}')
        time.sleep(2)  # не упираться в лимиты GigaChat
    print('\nГотово. Проверьте снова: python scripts/reindex_failed.py')


if __name__ == '__main__':
    main()
