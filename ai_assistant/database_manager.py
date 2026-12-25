#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
database_manager.py

Модуль для управления метаданными документов в SQLite3.

Структура БД:
- documents: основная информация о документах
- citations: полные библиографические ссылки для отчётов

Использование:
    db = DatabaseManager()
    db.add_document(
        doc_id="abc123",
        filename="paper.pdf",
        title="Title",
        authors=["Author1", "Author2"],
        doc_type="article",
        language="en",
        summary="Brief summary...",
        citation="Author, A. (2024). Title. Journal, 10(2), 123-145."
    )
"""

import sqlite3
import json
import threading
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime



class DatabaseManager:
    """Менеджер SQLite3 базы данных для метаданных документов."""

    def __init__(self, db_path: str = "./documents.db"):
        """
        Args:
            db_path: путь к файлу SQLite3 базы данных
        """
        # Flask обрабатывает запросы в разных потоках, а один sqlite-курсор нельзя
        # использовать из нескольких потоков одновременно ("Recursive use of cursors").
        # Поэтому соединение и курсор хранятся отдельно для каждого потока.
        self._local = threading.local()
        self.connection = None
        self.cursor = None

        try:
            self.db_path = Path(db_path)
            self._connect()
            self._create_tables()
            print(f"DatabaseManager инициализирован")
            print(f"   БД: {self.db_path}")
        except Exception as e:
            print(f"Ошибка инициализации DatabaseManager: {e}")
            raise

    @property
    def connection(self):
        """Соединение текущего потока (создаётся при первом обращении)."""
        conn = getattr(self._local, 'connection', None)
        if conn is None and getattr(self, 'db_path', None) is not None:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            self._local.connection = conn
        return conn

    @connection.setter
    def connection(self, value) -> None:
        self._local.connection = value

    @property
    def cursor(self):
        """Курсор текущего потока."""
        cur = getattr(self._local, 'cursor', None)
        if cur is None:
            conn = self.connection
            if conn is None:
                return None
            cur = conn.cursor()
            self._local.cursor = cur
        return cur

    @cursor.setter
    def cursor(self, value) -> None:
        self._local.cursor = value

    def _connect(self) -> None:
        """Подключиться к БД (или создать, если нет)."""
        self.connection = None
        self.cursor = None
        _ = self.cursor  # создаёт соединение и курсор для текущего потока

    def _create_tables(self) -> None:
        """Создать таблицы БД, если их нет."""
        # Таблица документов
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                doc_id TEXT PRIMARY KEY,
                filename TEXT NOT NULL UNIQUE,
                filepath TEXT,
                processed_text_path TEXT,            
                processed_original_path TEXT,    
                title TEXT,
                authors TEXT,
                doc_type TEXT,
                language TEXT,
                pages INTEGER,
                total_words INTEGER,
                quality_score REAL,
                summary TEXT,
                indexed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Таблица цитирований (для оформления по стандартам)
        self.cursor.execute("""
        CREATE TABLE IF NOT EXISTS citations (
            citation_id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id TEXT NOT NULL,
            citation_text TEXT NOT NULL,
            citation_format TEXT DEFAULT 'harvard',
            doi TEXT,
            url TEXT,
            FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
        )
        """)
        
        # Таблица ключевых слов/тегов
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS keywords (
                keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                keyword TEXT NOT NULL,
                FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            )
        """)

        # Таблица формул
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS formulas
                (formula_id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                latex TEXT NOT NULL,
                description TEXT,
                context TEXT,
                source_page TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            )
        """)

        # Таблица изображений/графиков
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS figures (
                figure_id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                image_path TEXT NOT NULL,
                caption TEXT,
                context TEXT,
                source_page TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            )
        """)
        # Таблица режимов напыления
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS spray_regimes (
                regime_id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                method TEXT,
                substrate_material TEXT,
                coating_material TEXT,
                parameters_json TEXT,
                distance_mm REAL,
                temperature_c REAL,
                feed_rate REAL,
                porosity_percent REAL,
                bond_strength TEXT,
                hardness TEXT,
                other_properties TEXT,
                context TEXT,
                source_page TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            )
        """)

        # служебные столбцы режимов: проверено, источник (статья / свой эксперимент), исходные значения
        from .regime_store import ensure_regime_columns
        ensure_regime_columns(self.connection)

        self.connection.commit()

    def add_figure(self, doc_id: str, image_path: str, caption: str = '', context: str = '',
                   source_page: str = None) -> int:
        """Добавить изображение документа. Возвращает figure_id."""
        try:
            self.cursor.execute("""
                INSERT INTO figures (doc_id, image_path, caption, context, source_page)
                VALUES (?, ?, ?, ?, ?)
            """, (doc_id, image_path, caption, context, source_page))
            self.connection.commit()
            return self.cursor.lastrowid
        except Exception as e:
            print(f"Ошибка добавления изображения: {e}")
            return -1

    def add_regime(self, doc_id: str, method: str = '', substrate_material: str = '',
                   coating_material: str = '', parameters: dict = None,
                   distance_mm: float = None, temperature_c: float = None,
                   feed_rate: float = None,
                   porosity_percent: float = None, bond_strength: str = '',
                   hardness: str = '', other_properties: str = '', context: str = '',
                   source_page: str = None) -> int:
        """Добавить режим напыления. Возвращает regime_id.

        Если такой же режим из этой статьи уже есть среди исправленных, проверенных или отклонённых
        (при повторной обработке статьи), новый не добавляется: возвращается 0."""
        try:
            try:
                from . import regime_store
                candidate = {
                    'method': method, 'coating_material': coating_material, 'substrate_material': substrate_material,
                    'source_page': source_page, 'distance_mm': distance_mm, 'temperature_c': temperature_c,
                    'feed_rate': feed_rate, 'porosity_percent': porosity_percent,
                    'hardness': hardness, 'bond_strength': bond_strength,
                    'parameters_json': json.dumps(parameters or {}, ensure_ascii=False),
                }
                if regime_store.is_protected_duplicate(self.connection, doc_id, candidate):
                    return 0
            except Exception as guard_error:
                print(f"Проверка защищённых режимов не выполнена: {guard_error}")
            parameters_json = json.dumps(parameters or {}, ensure_ascii=False)
            norm_json, issues_json = None, None
            try:
                from . import units
                normalized = units.normalize_parameters(parameters or {})
                norm_json = json.dumps(normalized['params'], ensure_ascii=False)
                issues_json = json.dumps(normalized['issues'], ensure_ascii=False) if normalized['issues'] else None
            except Exception as unit_error:
                print(f"Единицы режима не приведены: {unit_error}")
            self.cursor.execute("""
                INSERT INTO spray_regimes
                (doc_id, method, substrate_material, coating_material, parameters_json,
                 distance_mm, temperature_c, feed_rate,
                 porosity_percent, bond_strength, hardness, other_properties, context,
                 source_page, params_norm_json, unit_issues)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (doc_id, method, substrate_material, coating_material, parameters_json,
                  distance_mm, temperature_c, feed_rate,
                  porosity_percent, bond_strength, hardness, other_properties, context,
                  source_page, norm_json, issues_json))
            self.connection.commit()
            regime_id = self.cursor.lastrowid
            try:
                from . import regime_store
                regime_store.fill_layer_and_porosity(self.connection, regime_id)
            except Exception as layer_error:
                print(f"Слой и вид пористости не определены: {layer_error}")
            try:
                from . import reference
                reference.ensure_reference_tables(self.connection)
                reference.seed(self.connection)
                reference.apply_to_regime(self.connection, regime_id)
            except Exception as ref_error:
                print(f"Справочники не применены к режиму {regime_id}: {ref_error}")
            return regime_id
        except Exception as e:
            print(f"Ошибка добавления режима напыления: {e}")
            return -1

    def get_regimes_for_document(self, doc_id: str) -> List[Dict]:
        """Получить все режимы напыления документа."""
        try:
            self.cursor.execute("""
                SELECT * FROM spray_regimes WHERE doc_id = ?
            """, (doc_id,))
            rows = self.cursor.fetchall()
            result = []
            for row in rows:
                d = dict(row)
                try:
                    d['parameters'] = json.loads(d.get('parameters_json') or '{}')
                except json.JSONDecodeError:
                    d['parameters'] = {}
                result.append(d)
            return result
        except Exception as e:
            print(f"Ошибка получения режимов напыления: {e}")
            return []

    def get_all_regimes(self) -> List[Dict]:
        """Получить ВСЕ режимы напыления из базы (для регрессии в задаче 7)."""
        try:
            # Отдельный курсор: страница режимов делает несколько запросов
            # одновременно, а общий self.cursor из разных потоков использовать нельзя.
            cur = self.connection.cursor()
            cur.execute("SELECT * FROM spray_regimes")
            rows = cur.fetchall()
            cur.close()
            result = []
            for row in rows:
                d = dict(row)
                try:
                    d['parameters'] = json.loads(d.get('parameters_json') or '{}')
                except json.JSONDecodeError:
                    d['parameters'] = {}
                result.append(d)
            from .regime_sources import mark_observations
            return mark_observations(self.connection, result)
        except Exception as e:
            print(f"Ошибка получения всех режимов напыления: {e}")
            return []

    def clear_regimes_for_document(self, doc_id: str) -> None:
        """Удалить режимы напыления документа (перед переиндексацией).

        Исправленные, проверенные и отклонённые режимы остаются: исправления не теряются при повторной
        обработке статьи, а отклонённая запись не появляется снова."""
        try:
            try:
                from . import regime_store
                regime_store.delete_unprotected_for_document(self.connection, doc_id)
                return
            except Exception as guard_error:
                print(f"Защита исправленных режимов не применена: {guard_error}")
            self.cursor.execute("DELETE FROM spray_regimes WHERE doc_id = ?", (doc_id,))
            self.connection.commit()
        except Exception as e:
            print(f"Ошибка очистки режимов напыления: {e}")

    def get_figures_for_document(self, doc_id: str) -> List[Dict]:
        """Получить все изображения документа."""
        try:
            self.cursor.execute("""
                SELECT * FROM figures WHERE doc_id = ?
            """, (doc_id,))
            rows = self.cursor.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            print(f"Ошибка получения изображений: {e}")
            return []

    def clear_figures_for_document(self, doc_id: str) -> None:
        """Удалить изображения документа (перед переиндексацией)."""
        try:
            self.cursor.execute("DELETE FROM figures WHERE doc_id = ?", (doc_id,))
            self.connection.commit()
        except Exception as e:
            print(f"Ошибка очистки изображений: {e}")

    def add_formula(self, doc_id: str, latex: str, description: str = '', context: str = '',
                    source_page: str = None) -> int:
        """Добавить формулу документа. Возвращает formula_id."""
        try:
            self.cursor.execute("""
                INSERT INTO formulas (doc_id, latex, description, context, source_page)
                VALUES (?, ?, ?, ?, ?)
            """, (doc_id, latex, description, context, source_page))
            self.connection.commit()
            return self.cursor.lastrowid
        except Exception as e:
            print(f"Ошибка добавления формулы: {e}")
            return -1

    def get_formulas_for_document(self, doc_id: str) -> List[Dict]:
        """Получить все формулы документа."""
        try:
            self.cursor.execute("""
                SELECT * FROM formulas WHERE doc_id = ?
            """, (doc_id,))
            rows = self.cursor.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            print(f"Ошибка получения формул: {e}")
            return []

    def clear_formulas_for_document(self, doc_id: str) -> None:
        """Удалить формулы документа (перед переиндексацией)."""
        try:
            self.cursor.execute("DELETE FROM formulas WHERE doc_id = ?", (doc_id,))
            self.connection.commit()
        except Exception as e:
            print(f"Ошибка очистки формул: {e}")

    def add_document(
        self,
        doc_id: str,
        filename: str,
        filepath: str = None,
        processed_text_path: str = None,         
        processed_original_path: str = None,  
        title: str = None,
        authors: List[str] = None,
        doc_type: str = None,
        language: str = None,
        pages: int = None,
        total_words: int = None,
        quality_score: float = None,
        summary: str = None,
        citation: str = None,
        keywords: List[str] = None,
        doi: str = None,
        url: str = None,
    ) -> bool:
        """
        Добавить документ в БД.

        Args:
            doc_id: уникальный ID документа (обычно file_hash[:16])
            filename: имя файла
            filepath: путь к файлу в raw_documents
            title: название документа
            authors: список авторов
            doc_type: тип документа (article, book, review, abstract, thesis_abstract)
            language: язык документа (en, ru)
            pages: количество страниц
            total_words: общее количество слов
            quality_score: оценка качества извлечения (0-1)
            summary: краткое содержание документа
            citation: библиографическая ссылка для отчётов
            keywords: список ключевых слов

        Returns:
            True если успешно, False если ошибка
        """
        try:
            authors_str = ", ".join(authors) if authors else None
            
            self.cursor.execute("""
            INSERT OR REPLACE INTO documents
            (doc_id, filename, filepath, processed_text_path, processed_original_path, 
             title, authors, doc_type, language, pages, total_words, quality_score, 
             summary, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                doc_id, filename, filepath, 
                processed_text_path,        
                processed_original_path, 
                title, authors_str, doc_type, language,
                pages, total_words, quality_score, summary, datetime.now().isoformat()
            ))
            
            # Добавить цитирование если есть
            # Добавить цитирование если есть
            if citation:
                self.cursor.execute("""
                DELETE FROM citations WHERE doc_id = ?
                """, (doc_id,))
                self.cursor.execute("""
                INSERT INTO citations (doc_id, citation_text, citation_format, doi, url)
                VALUES (?, ?, ?, ?, ?)
                """, (doc_id, citation, 'harvard', doi, url))
            
            # Добавить ключевые слова если есть
            if keywords:
                self.cursor.execute("""
                    DELETE FROM keywords WHERE doc_id = ?
                """, (doc_id,))
                
                for keyword in keywords:
                    self.cursor.execute("""
                        INSERT INTO keywords (doc_id, keyword)
                        VALUES (?, ?)
                    """, (doc_id, keyword))
            
            self.connection.commit()
            return True
            
        except Exception as e:
            print(f"Ошибка добавления документа: {e}")
            return False

    def get_document(self, doc_id: str) -> Optional[Dict]:
        """
        Получить информацию о документе.

        Returns:
            dict с информацией или None если не найден
        """
        try:
            self.cursor.execute("""
            SELECT d.*,
                   c.citation_text AS citation,
                   c.doi AS doi,
                   c.url AS url
            FROM documents d
            LEFT JOIN citations c ON d.doc_id = c.doc_id
            WHERE d.doc_id = ?
            """, (doc_id,))
            row = self.cursor.fetchone()
            if not row:
                return None

            doc_dict = dict(row)

            # Добавить авторов как список
            if doc_dict['authors']:
                doc_dict['authors'] = [a.strip() for a in doc_dict['authors'].split(",")]
            else:
                doc_dict['authors'] = []

                  
            # Получить ключевые слова
            self.cursor.execute("""
                SELECT keyword FROM keywords WHERE doc_id = ?
            """, (doc_id,))
            keywords_rows = self.cursor.fetchall()
            doc_dict['keywords'] = [kw['keyword'] for kw in keywords_rows]
            
            return doc_dict
            
        except Exception as e:
            print(f"Ошибка получения документа: {e}")
            return None

    def get_citation(self, doc_id: str, format: str = 'harvard') -> Optional[str]:
        """
        Получить библиографическую ссылку документа.

        Args:
            doc_id: ID документа
            format: формат цитирования ('harvard', 'apa', 'mla')

        Returns:
            текст цитирования или None
        """
        try:
            self.cursor.execute("""
                SELECT citation_text FROM citations 
                WHERE doc_id = ? AND citation_format = ?
            """, (doc_id, format))
            
            row = self.cursor.fetchone()
            return row['citation_text'] if row else None
            
        except Exception as e:
            print(f"Ошибка получения цитирования: {e}")
            return None

    def get_all_documents(self) -> List[Dict]:
        """Получить все документы из БД."""
        try:
            self.cursor.execute("SELECT doc_id, filename, title, language FROM documents")
            rows = self.cursor.fetchall()
            return [dict(row) for row in rows]
            
        except Exception as e:
            print(f"Ошибка получения документов: {e}")
            return []

    def search_documents(self, query: str) -> List[Dict]:
        """
        Поиск документов по названию, авторам, ключевым словам.

        Args:
            query: поисковая строка

        Returns:
            список найденных документов
        """
        try:
            search_pattern = f"%{query}%"
            self.cursor.execute("""
            SELECT DISTINCT d.*,
                            c.citation_text AS citation,
                            c.doi AS doi,
                            c.url AS url
            FROM documents d
            LEFT JOIN keywords k ON d.doc_id = k.doc_id
            LEFT JOIN citations c ON d.doc_id = c.doc_id
            WHERE d.title LIKE ? 
               OR d.authors LIKE ?
               OR k.keyword LIKE ?
            """, (search_pattern, search_pattern, search_pattern))
            
            rows = self.cursor.fetchall()
            results = []
            for row in rows:
                doc_dict = dict(row)
                # Получить ключевые слова если их нет
                if 'keywords' not in doc_dict or not doc_dict['keywords']:
                    self.cursor.execute("""
                        SELECT keyword FROM keywords WHERE doc_id = ?
                    """, (doc_dict['doc_id'],))
                    keywords_rows = self.cursor.fetchall()
                    doc_dict['keywords'] = [kw['keyword'] for kw in keywords_rows]
                results.append(doc_dict)
            return results
            
        except Exception as e:
            print(f"Ошибка поиска: {e}")
            return []

    def delete_document(self, doc_id: str) -> bool:
        """Удалить документ из БД."""
        try:
            self.cursor.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
            self.connection.commit()
            return True
            
        except Exception as e:
            print(f"Ошибка удаления: {e}")
            return False


    def get_statistics(self) -> Dict:
        """Получить статистику БД."""
        try:
            self.cursor.execute("SELECT COUNT(*) as count FROM documents")
            total_docs = self.cursor.fetchone()['count']
            
            self.cursor.execute("""
                SELECT language, COUNT(*) as count 
                FROM documents 
                GROUP BY language
            """)
            langs = {row['language']: row['count'] for row in self.cursor.fetchall()}
            
            self.cursor.execute("""
                SELECT doc_type, COUNT(*) as count 
                FROM documents 
                GROUP BY doc_type
            """)
            types = {row['doc_type']: row['count'] for row in self.cursor.fetchall()}
            
            return {
                'total_documents': total_docs,
                'by_language': langs,
                'by_type': types
            }
            
        except Exception as e:
            print(f"Ошибка статистики: {e}")
            return {}

    def export_to_json(self, filepath: str) -> bool:
        """Экспортировать БД в JSON."""
        try:
            import json
            docs = self.get_all_documents()
            
            export_data = []
            for doc in docs:
                full_doc = self.get_document(doc['doc_id'])
                export_data.append(full_doc)
            
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(export_data, f, ensure_ascii=False, indent=2)
            
            print(f"Экспортировано {len(export_data)} документов в {filepath}")
            return True
            
        except Exception as e:
            print(f"Ошибка экспорта: {e}")
            return False

    def close(self) -> None:
        """Закрыть соединение с БД."""
        conn = getattr(self._local, 'connection', None)
        if conn is not None:
            conn.close()
            self._local.connection = None
            self._local.cursor = None
            print("БД закрыта")

    def __del__(self):
        """Автоматическое закрытие при удалении объекта."""
        try:
            if hasattr(self, '_local'):
                self.close()
        except:
            pass  # Игнорируем ошибки при удалении


# =====================
#  Тестер
# =====================

def _run_db_test() -> None:
    """Тест DatabaseManager."""
    print("\n================= ТЕСТ DatabaseManager =================\n")
    
    db = DatabaseManager("./test_documents.db")
    
    # Добавить тестовые документы
    print("Добавление тестовых документов...")
    
    db.add_document(
        doc_id="abc123",
        filename="paper1.pdf",
        filepath="raw_documents/paper1.pdf",
        title="An Investigation of Thermal Barrier Coatings",
        authors=["A. El-Turki", "G. C. Allen", "C. M. Younes", "J. C. C. Day"],
        doc_type="article",
        language="en",
        pages=6,
        total_words=3206,
        quality_score=0.95,
        summary="Study on microstructural changes and cracking of plasma-sprayed zirconia/NiCrAlY thermal barrier coatings during thermal cycling.",
        citation="El-Turki, A., Allen, G. C., Younes, C. M., & Day, J. C. C. (2004). An investigation of the effect of thermal cycling on plasma-sprayed zirconia/NiCoCrA thermal barrier coating. Materials and Corrosion, 55(12), 927-935.",
        keywords=["thermal barrier coatings", "plasma spraying", "zirconia", "thermal cycling"]
    )
    
    db.add_document(
        doc_id="def456",
        filename="book1.pdf",
        filepath="raw_documents/Защитные_покрытия.pdf",
        title="Защитные покрытия",
        authors=["М. Л. Лобанов", "А. С. Юровских", "Н. И. Кардонина", "Н. Г. Россина"],
        doc_type="book",
        language="ru",
        pages=202,
        total_words=51898,
        quality_score=0.85,
        summary="Учебное пособие по защитным покрытиям, включающее описание методов нанесения, материалов и свойств покрытий.",
        citation="Лобанов, М. Л., Юровских, А. С., Кардонина, Н. И., & Россина, Н. Г. (2024). Защитные покрытия: Учебное пособие. Издательство.",
        keywords=["защитные покрытия", "напыление", "материалы", "технологии"]
    )
    
    print("Документы добавлены\n")
    
    # Получить информацию
    print("Получение информации о документе...")
    doc = db.get_document("abc123")
    if doc:
        print(f"   Название: {doc['title']}")
        print(f"   Авторы: {', '.join(doc['authors'])}")
        print(f"   Язык: {doc['language']}")
        print(f"   Ключевые слова: {', '.join(doc['keywords'])}")
        print()
    
    # Получить цитирование
    print("Получение цитирования...")
    citation = db.get_citation("abc123")
    if citation:
        print(f"   {citation}\n")
    
    # Поиск
    print("Поиск документов...")
    results = db.search_documents("thermal")
    print(f"   Найдено {len(results)} документов:")
    for result in results:
        print(f"   - {result['title']}")
    print()
    
    # Статистика
    print("Статистика БД...")
    stats = db.get_statistics()
    print(f"   Всего документов: {stats['total_documents']}")
    print(f"   По языкам: {stats['by_language']}")
    print(f"   По типам: {stats['by_type']}")
    print()
    
    # Экспорт
    print("Экспорт в JSON...")
    db.export_to_json("./exported_docs.json")
    
    print("\n================= ТЕСТ ЗАВЕРШЁН =================\n")



if __name__ == "__main__":
    _run_db_test()
