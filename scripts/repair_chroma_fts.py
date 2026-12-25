"""Rebuild Chroma's SQLite full-text index while the application is stopped."""
import argparse
from datetime import datetime
from pathlib import Path
import sqlite3


def _check_fts(connection):
    connection.execute("INSERT INTO embedding_fulltext_search(embedding_fulltext_search, rank) "
                       "VALUES ('integrity-check', 1)")


def repair(database: Path):
    database = database.resolve()
    with sqlite3.connect(database.as_uri() + '?mode=rw', uri=True) as connection:
        status = connection.execute('PRAGMA integrity_check').fetchall()
        expected = 'malformed inverted index for FTS5 table main.embedding_fulltext_search'
        if status == [('ok',)]:
            try:
                with connection:
                    _check_fts(connection)
                return None
            except sqlite3.DatabaseError as error:
                if getattr(error, 'sqlite_errorcode', 0) & 0xFF != sqlite3.SQLITE_CORRUPT:
                    raise
        elif any(message != expected for message, in status):
            raise RuntimeError(f'Обнаружена другая ошибка SQLite: {status}')
        backup = database.with_name(f'{database.name}.{datetime.now():%Y%m%d-%H%M%S-%f}.bak')
        with sqlite3.connect(backup) as copy:
            connection.backup(copy)
        with connection:
            connection.execute("INSERT INTO embedding_fulltext_search(embedding_fulltext_search) VALUES ('rebuild')")
            _check_fts(connection)
            if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise RuntimeError(f'Проверка после восстановления не прошла. Резервная копия: {backup}')
    return backup


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Восстановление полнотекстового индекса Chroma')
    parser.add_argument('--database', type=Path,
                        default=Path(__file__).resolve().parents[1] / 'ai_assistant/chroma_db/chroma.sqlite3')
    args = parser.parse_args()
    saved = repair(args.database)
    print(f'Индекс восстановлен. Резервная копия: {saved}' if saved else 'Проверка целостности пройдена.')
