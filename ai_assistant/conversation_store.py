# -*- coding: utf-8 -*-
"""
conversation_store.py

Беседы ассистента в базе (задача 2.1): таблицы conversations и messages, настройки ассистента.
Беседу можно открыть, продолжить, переименовать, удалить. У каждого сообщения ассистента хранится,
откуда ответ: из статей, от GigaChat (общие знания) или от советника по подбору режима.
"""

import json
from datetime import datetime
from typing import Dict, List, Optional

ORIGINS = ('articles', 'gigachat', 'advisor')
SETTINGS_DEFAULTS = {'history_turns': 5, 'general_enabled': True}
HISTORY_TURNS_RANGE = (1, 10)
TITLE_LIMIT = 70


class ConversationError(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime('%d.%m.%Y %H:%M')


def ensure_tables(con) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS conversations (
        conv_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, created_at TEXT, updated_at TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS messages (
        msg_id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id INTEGER NOT NULL, role TEXT NOT NULL, text TEXT,
        standalone_question TEXT, sources_json TEXT, figures_json TEXT, origin TEXT, created_at TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS assistant_settings (key TEXT PRIMARY KEY, value TEXT)""")
    con.commit()


# ---------------- настройки ----------------

def get_settings(con) -> Dict:
    ensure_tables(con)
    out = dict(SETTINGS_DEFAULTS)
    for key, value in con.execute('SELECT key, value FROM assistant_settings'):
        if key == 'history_turns':
            try:
                out[key] = min(max(int(value), HISTORY_TURNS_RANGE[0]), HISTORY_TURNS_RANGE[1])
            except (TypeError, ValueError):
                pass
        elif key == 'general_enabled':
            out[key] = str(value) in ('1', 'true', 'True')
    return out


def save_settings(con, data: Dict) -> Dict:
    ensure_tables(con)
    if 'history_turns' in data:
        try:
            n = int(data['history_turns'])
        except (TypeError, ValueError):
            raise ConversationError('Число учитываемых вопросов должно быть целым')
        if not HISTORY_TURNS_RANGE[0] <= n <= HISTORY_TURNS_RANGE[1]:
            raise ConversationError(f'Число учитываемых вопросов: от {HISTORY_TURNS_RANGE[0]} до {HISTORY_TURNS_RANGE[1]}')
        con.execute('INSERT OR REPLACE INTO assistant_settings (key, value) VALUES (?, ?)', ('history_turns', str(n)))
    if 'general_enabled' in data:
        con.execute('INSERT OR REPLACE INTO assistant_settings (key, value) VALUES (?, ?)',
                    ('general_enabled', '1' if data['general_enabled'] else '0'))
    con.commit()
    return get_settings(con)


# ---------------- беседы ----------------

def _title_from(text: str) -> str:
    t = ' '.join((text or '').split())
    return (t[:TITLE_LIMIT].rstrip() + '…') if len(t) > TITLE_LIMIT else (t or 'Новая беседа')


def create_conversation(con, title: Optional[str] = None) -> int:
    ensure_tables(con)
    cur = con.execute('INSERT INTO conversations (title, created_at, updated_at) VALUES (?,?,?)',
                      (title or 'Новая беседа', _now(), _now()))
    con.commit()
    return cur.lastrowid


def _exists(con, conv_id: int) -> bool:
    return con.execute('SELECT 1 FROM conversations WHERE conv_id = ?', (conv_id,)).fetchone() is not None


def list_conversations(con) -> List[Dict]:
    ensure_tables(con)
    rows = con.execute("""SELECT c.conv_id, c.title, c.created_at, c.updated_at,
        (SELECT COUNT(*) FROM messages m WHERE m.conv_id = c.conv_id AND m.role = 'user')
        FROM conversations c ORDER BY c.conv_id DESC""").fetchall()
    return [{'id': r[0], 'title': r[1], 'created_at': r[2], 'updated_at': r[3], 'questions': r[4]} for r in rows]


def rename(con, conv_id: int, title: str) -> None:
    ensure_tables(con)
    title = ' '.join((title or '').split())
    if not title:
        raise ConversationError('Название не может быть пустым')
    cur = con.execute('UPDATE conversations SET title = ? WHERE conv_id = ?', (title[:200], conv_id))
    if cur.rowcount == 0:
        raise ConversationError('Беседа не найдена')
    con.commit()


def delete(con, conv_id: int) -> None:
    ensure_tables(con)
    con.execute('DELETE FROM messages WHERE conv_id = ?', (conv_id,))
    con.execute('DELETE FROM conversations WHERE conv_id = ?', (conv_id,))
    con.commit()


def add_message(con, conv_id: int, role: str, text: str, standalone_question: Optional[str] = None,
                sources: Optional[List] = None, figures: Optional[List] = None, origin: Optional[str] = None) -> int:
    ensure_tables(con)
    if role not in ('user', 'assistant'):
        raise ConversationError('Неизвестная роль сообщения')
    if role == 'assistant' and origin not in ORIGINS:
        raise ConversationError('Не указано, откуда ответ')
    if not _exists(con, conv_id):
        raise ConversationError('Беседа не найдена')
    cur = con.execute(
        """INSERT INTO messages (conv_id, role, text, standalone_question, sources_json, figures_json, origin, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (conv_id, role, text, standalone_question, json.dumps(sources or [], ensure_ascii=False),
         json.dumps(figures or [], ensure_ascii=False), origin if role == 'assistant' else None, _now()))
    first_user = role == 'user' and con.execute(
        "SELECT COUNT(*) FROM messages WHERE conv_id = ? AND role = 'user'", (conv_id,)).fetchone()[0] == 1
    if first_user:
        title = con.execute('SELECT title FROM conversations WHERE conv_id = ?', (conv_id,)).fetchone()[0]
        if title == 'Новая беседа':
            con.execute('UPDATE conversations SET title = ? WHERE conv_id = ?', (_title_from(text), conv_id))
    con.execute('UPDATE conversations SET updated_at = ? WHERE conv_id = ?', (_now(), conv_id))
    con.commit()
    return cur.lastrowid


def get_conversation(con, conv_id: int) -> Dict:
    ensure_tables(con)
    row = con.execute('SELECT title, created_at, updated_at FROM conversations WHERE conv_id = ?', (conv_id,)).fetchone()
    if row is None:
        raise ConversationError('Беседа не найдена')
    msgs = []
    for (mid, role, text, sq, src, fig, origin, created) in con.execute(
            """SELECT msg_id, role, text, standalone_question, sources_json, figures_json, origin, created_at
               FROM messages WHERE conv_id = ? ORDER BY msg_id""", (conv_id,)):
        msgs.append({'id': mid, 'role': role, 'text': text, 'standalone_question': sq,
                     'sources': json.loads(src or '[]'), 'figures': json.loads(fig or '[]'),
                     'origin': origin, 'created_at': created})
    _mark_deleted_documents(con, msgs)
    return {'id': conv_id, 'title': row[0], 'created_at': row[1], 'updated_at': row[2], 'messages': msgs}


def _mark_deleted_documents(con, msgs: List[Dict]) -> None:
    """Ссылки на удалённые документы помечаются «документ удалён» (сами ответы не удаляются)."""
    try:
        ids = {r[0] for r in con.execute('SELECT doc_id FROM documents')}
        names = {r[0] for r in con.execute('SELECT filename FROM documents')}
    except Exception:  # noqa: BLE001
        return
    for m in msgs:
        for s in m['sources']:
            if isinstance(s, dict) and (s.get('doc_id') or s.get('filename')):
                s['deleted'] = not ((s.get('doc_id') in ids) or (s.get('filename') in names))
        for f in m['figures']:
            if isinstance(f, dict) and f.get('doc_id') is not None:
                f['deleted'] = f.get('doc_id') not in ids


def history_turns(con, conv_id: int, limit: Optional[int] = None) -> List[Dict[str, str]]:
    """Последние вопросы беседы с началом ответа (для переписывания уточняющего вопроса)."""
    if limit is None:
        limit = get_settings(con)['history_turns']
    conv = get_conversation(con, conv_id)
    turns, pending = [], None
    for m in conv['messages']:
        if m['role'] == 'user':
            pending = {'q': m['standalone_question'] or m['text'], 'a': ''}
            turns.append(pending)
        elif pending is not None and not pending['a']:
            pending['a'] = (m['text'] or '')[:300]
    return turns[-limit:]
