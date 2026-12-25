# -*- coding: utf-8 -*-
"""
rebuild_figures.py - пересобрать рисунки документов по страницам PDF.

Раньше i-й рисунок PDF сопоставлялся с i-й подписью по порядку во всём документе,
из-за чего подписи и картинки расходились. Теперь подпись и картинка берутся
с одной и той же страницы. GigaChat не используется, токены не тратятся.

Запуск из корня проекта (нужен pymupdf: pip install pymupdf):
    python scripts/rebuild_figures.py --dry-run            # только показать, что найдётся
    python scripts/rebuild_figures.py --only Formirovanie  # один документ
    python scripts/rebuild_figures.py                      # все документы

Перед запуском копируются documents.db и chroma.sqlite3 (папка figures_backup_<время>
внутри ai_assistant/chroma_db). Если в документе рисунков не найдено, его старые
записи остаются без изменений.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from dotenv import load_dotenv
load_dotenv()

PERSIST = 'ai_assistant/chroma_db'
RAW = 'ai_assistant/raw_documents'
IMAGES = os.path.join(PERSIST, 'extracted_images')
COLLECTION = 'thermal_spray_rag_figures'


def find_pdf(filename):
    for root, _, files in os.walk(RAW):
        if filename in files:
            return os.path.join(root, filename)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--only', default='')
    ap.add_argument('--no-backup', action='store_true')
    args = ap.parse_args()

    from ai_assistant import figure_pages
    if not figure_pages.available():
        print('Не установлен pymupdf. Выполните: pip install pymupdf')
        return

    db_path = os.path.join(PERSIST, 'documents.db')
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    docs = con.execute('SELECT doc_id, filename FROM documents').fetchall()
    if args.only:
        docs = [d for d in docs if args.only.lower() in d['filename'].lower()]

    if not args.dry_run and not args.no_backup:
        backup = os.path.join(PERSIST, 'figures_backup_' + time.strftime('%Y%m%d_%H%M%S'))
        os.makedirs(backup)
        for name in ('documents.db', 'chroma.sqlite3'):
            shutil.copy2(os.path.join(PERSIST, name), backup)
        print(f'Резервная копия: {backup}')

    indexer = None
    if not args.dry_run:
        from ai_assistant.chroma_indexer import ChromaIndexer
        from ai_assistant.document_splitter import Chunk
        indexer = ChromaIndexer(collection_name=COLLECTION, persist_directory=PERSIST)

    total_new = 0
    for n, d in enumerate(docs, 1):
        pdf = find_pdf(d['filename'])
        if not pdf:
            print(f"[{n}/{len(docs)}] {d['filename']}: файла нет в raw_documents, пропуск")
            continue
        try:
            figures = figure_pages.extract_page_figures(
                pdf, d['doc_id'], IMAGES if not args.dry_run else os.path.join('scripts', '_figtmp'))
        except Exception as e:
            print(f"[{n}/{len(docs)}] {d['filename']}: ошибка {e}")
            continue

        old = con.execute('SELECT COUNT(*) FROM figures WHERE doc_id = ?', (d['doc_id'],)).fetchone()[0]
        print(f"[{n}/{len(docs)}] {d['filename'][:60]}: было {old}, стало {len(figures)}")
        if not figures or args.dry_run:
            continue

        con.execute('DELETE FROM figures WHERE doc_id = ?', (d['doc_id'],))
        indexer.collection.delete(where={'doc_id': d['doc_id']})
        for f in figures:
            cur = con.execute(
                'INSERT INTO figures (doc_id, image_path, caption, context, source_page) VALUES (?,?,?,?,?)',
                (d['doc_id'], f['image_path'], f['caption'], f['context'], f['source_page']))
            figure_id = cur.lastrowid
            text = f['caption']
            indexer.index_chunks(
                chunks=[Chunk(text=text, index=0, start_char=0, end_char=len(text))],
                document_id=f'figure_{figure_id}',
                document_metadata={
                    'doc_id': d['doc_id'],
                    'filename': d['filename'],
                    'image_path': f['image_path'],
                    'figure_id': figure_id,
                    'source_page': f['source_page'],
                })
        con.commit()
        total_new += len(figures)

    print(f'\nГотово. Записано рисунков: {total_new}')
    con.close()


if __name__ == '__main__':
    main()
