#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
chroma_indexer.py

Модуль для индексации документов в ChromaDB.

Функции:
- Создание/подключение к коллекции
- Индексация chunks с метаданными
- Семантический поиск
- Фильтрация по метаданным
- Мультиязычная модель эмбеддингов (см. get_embedding_function) — можно
  задать через переменную окружения RAG_EMBEDDING_MODEL, чтобы русские
  запросы находили русские фрагменты не хуже английских
"""

import os
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime

try:
    import chromadb
    from chromadb.config import Settings
    CHROMA_AVAILABLE = True
except ImportError:
    CHROMA_AVAILABLE = False
    print(" chromadb не установлен. Установите: pip install chromadb")

# Импорт наших модулей
from .document_splitter import Chunk


# Кэш уже загруженных моделей эмбеддингов, чтобы не перезагружать
# sentence-transformers модель заново при каждом создании ChromaIndexer
# (их у нас несколько: текст, формулы, изображения).
_EMBEDDING_FUNCTIONS_CACHE = {}


def get_embedding_function(model_name: str):
    """
    Вернуть embedding_function для ChromaDB на основе указанной
    sentence-transformers модели (например, 'paraphrase-multilingual-MiniLM-L12-v2').

    Используется как в ChromaIndexer (через переменную окружения
    RAG_EMBEDDING_MODEL), так и напрямую в scripts/reembed_multilingual.py
    при миграции существующих коллекций на новую модель.
    """
    if model_name in _EMBEDDING_FUNCTIONS_CACHE:
        return _EMBEDDING_FUNCTIONS_CACHE[model_name]

    from chromadb.utils import embedding_functions
    ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name=model_name)
    _EMBEDDING_FUNCTIONS_CACHE[model_name] = ef
    return ef


class ChromaIndexer:
    """
    Индексатор документов в ChromaDB.
    """

    def __init__(
        self,
        collection_name: str = "thermal_spray_docs",
        persist_directory: str = "./chroma_db",
        embedding_function=None
    ):
        """
        Args:
            collection_name: имя коллекции в ChromaDB
            persist_directory: путь для хранения базы
            embedding_function: явно заданная embedding_function ChromaDB.
                Если не передана — берётся модель из переменной окружения
                RAG_EMBEDDING_MODEL (если она задана), иначе используется
                модель ChromaDB по умолчанию (all-MiniLM-L6-v2, английская).
        """
        if not CHROMA_AVAILABLE:
            raise ImportError("chromadb не установлен")

        self.collection_name = collection_name
        self.persist_directory = persist_directory

        # Создать директорию если нет
        Path(persist_directory).mkdir(parents=True, exist_ok=True)

        # Инициализировать клиент с персистентным хранилищем
        self.client = chromadb.PersistentClient(path=persist_directory)

        # Если embedding_function не задана явно — попробовать взять модель
        # из .env (RAG_EMBEDDING_MODEL). Важно использовать ТУ ЖЕ модель, что
        # использовалась при индексации/миграции коллекции — иначе поиск
        # будет работать некорректно (эмбеддинги из разных моделей несравнимы).
        if embedding_function is None:
            # по умолчанию та же многоязычная модель, на которой построена база знаний:
            # без неё (нет строки в .env) поиск по русским статьям молча ухудшился бы
            model_name = os.getenv('RAG_EMBEDDING_MODEL') or 'paraphrase-multilingual-MiniLM-L12-v2'
            if model_name:
                try:
                    embedding_function = get_embedding_function(model_name)
                    print(f"   Модель эмбеддингов: {model_name}")
                except Exception as e:
                    print(f"   Не удалось загрузить модель эмбеддингов '{model_name}': {e}")
                    print(f"      Используется модель ChromaDB по умолчанию")
                    embedding_function = None

        # Получить или создать коллекцию
        self.collection = self.client.get_or_create_collection(
            name=collection_name,
            embedding_function=embedding_function,
            metadata={"description": "Thermal spray and coatings documents"}
        )

        print(f"ChromaDB инициализирован")
        print(f"   Коллекция: {collection_name}")
        print(f"   Путь: {persist_directory}")
        print(f"   Документов в коллекции: {self.collection.count()}")

    def index_chunks(
        self,
        chunks: List[Chunk],
        document_id: str,
        document_metadata: Dict = None
    ) -> int:
        """
        Индексировать список chunks в коллекцию.

        Args:
            chunks: список Chunk объектов
            document_id: уникальный ID документа (например, filename или hash)
            document_metadata: общие метаданные документа (title, authors, etc.)

        Returns:
            количество добавленных chunks
        """
        if not chunks:
            return 0

        document_metadata = document_metadata or {}

        ids = []
        documents = []
        metadatas = []

        for chunk in chunks:
            # Уникальный ID для каждого chunk
            chunk_id = f"{document_id}_chunk_{chunk.index}"

            # Объединить метаданные документа и chunk
            chunk_meta = {
                'document_id': document_id,
                'chunk_index': chunk.index,
                'start_char': chunk.start_char,
                'end_char': chunk.end_char,
                'word_count': chunk.word_count,
                'char_count': chunk.char_count,
                'indexed_at': datetime.now().isoformat(),
            }

            # Добавить section если есть
            if chunk.section:
                chunk_meta['section'] = chunk.section

            # Добавить метаданные документа
            for key, value in document_metadata.items():
                # ChromaDB поддерживает только str, int, float, bool
                if isinstance(value, (str, int, float, bool)):
                    chunk_meta[key] = value
                elif isinstance(value, list):
                    chunk_meta[key] = ', '.join(str(v) for v in value)
                elif value is not None:
                    chunk_meta[key] = str(value)

            ids.append(chunk_id)
            documents.append(chunk.text)
            metadatas.append(chunk_meta)

        # Добавить в коллекцию (ChromaDB автоматически создаст эмбеддинги)
        self.collection.add(
            ids=ids,
            documents=documents,
            metadatas=metadatas
        )

        return len(ids)

    def search(
        self,
        query: str,
        n_results: int = 5,
        where: Dict = None,
        where_document: Dict = None
    ) -> List[Dict]:
        """
        Семантический поиск по коллекции.

        Args:
            query: текстовый запрос
            n_results: количество результатов
            where: фильтр по метаданным, например {"doc_type": "article"}
            where_document: фильтр по тексту документа

        Returns:
            список результатов с текстом, метаданными и distance
        """
        results = self.collection.query(
            query_texts=[query],
            n_results=n_results,
            where=where,
            where_document=where_document,
            include=["documents", "metadatas", "distances"]
        )

        # Преобразовать в удобный формат
        formatted_results = []

        if results and results['ids'] and results['ids'][0]:
            for i, chunk_id in enumerate(results['ids'][0]):
                result = {
                    'id': chunk_id,
                    'text': results['documents'][0][i] if results['documents'] else '',
                    'metadata': results['metadatas'][0][i] if results['metadatas'] else {},
                    'distance': results['distances'][0][i] if results['distances'] else 0.0,
                }
                formatted_results.append(result)

        return formatted_results

    def search_by_document(
        self,
        document_id: str,
        n_results: int = 100
    ) -> List[Dict]:
        """
        Получить все chunks определённого документа.
        """
        return self.search(
            query="",  # Пустой запрос
            n_results=n_results,
            where={"document_id": document_id}
        )

    def delete_document(self, document_id: str) -> int:
        """
        Удалить все chunks документа из коллекции.

        Returns:
            количество удалённых chunks
        """
        # Найти все chunks документа
        results = self.collection.get(
            where={"document_id": document_id},
            include=["metadatas"]
        )

        if not results['ids']:
            return 0

        # Удалить
        self.collection.delete(ids=results['ids'])
        return len(results['ids'])

    def get_statistics(self) -> Dict:
        """
        Получить статистику коллекции.
        """
        total_count = self.collection.count()

        # Получить уникальные document_id
        if total_count > 0:
            all_data = self.collection.get(include=["metadatas"])
            document_ids = set()
            doc_types = {}
            languages = {}

            for meta in all_data['metadatas']:
                if meta:
                    doc_id = meta.get('document_id', 'unknown')
                    document_ids.add(doc_id)

                    doc_type = meta.get('doc_type', 'unknown')
                    doc_types[doc_type] = doc_types.get(doc_type, 0) + 1

                    lang = meta.get('language', 'unknown')
                    languages[lang] = languages.get(lang, 0) + 1

            return {
                'total_chunks': total_count,
                'total_documents': len(document_ids),
                'documents': list(document_ids),
                'doc_types': doc_types,
                'languages': languages
            }

        return {
            'total_chunks': 0,
            'total_documents': 0,
            'documents': [],
            'doc_types': {},
            'languages': {}
        }

    def clear_collection(self) -> int:
        """
        Очистить всю коллекцию.

        Returns:
            количество удалённых chunks
        """
        count = self.collection.count()
        if count > 0:
            # Получить все ID и удалить
            all_ids = self.collection.get()['ids']
            self.collection.delete(ids=all_ids)
        return count


# =====================
#  Тестер
# =====================

def _run_indexer_test() -> None:
    """
    Тест полного пайплайна: извлечение -> анализ -> разбиение -> индексация -> поиск.
    """
    from .text_extractor import TextExtractor
    from .document_analyzer import DocumentAnalyzer
    from .document_splitter import DocumentSplitter

    base_dir = Path(__file__).resolve().parent
    raw_dir = base_dir / "raw_documents"

    # Инициализация компонентов
    text_extractor = TextExtractor()
    doc_analyzer = DocumentAnalyzer()
    splitter = DocumentSplitter(chunk_size=500, chunk_overlap=100)

    try:
        indexer = ChromaIndexer(
            collection_name="test_thermal_spray",
            persist_directory="./chroma_db_test"
        )
    except Exception as e:
        print(f"Ошибка инициализации ChromaDB: {e}")
        return

    # Очистить коллекцию для чистого теста
    cleared = indexer.clear_collection()
    print(f" Очищено {cleared} старых chunks\n")

    # Тестовые файлы
    test_files = [
        "An_investigation_of_the_effect_of_therma-1.pdf",
        "ВЛИЯНИЕ_СОСТАВА _ТЕХНОЛОГИИ_НАНЕСЕНИЯ.docx",
    ]

    print("=" * 70)
    print("ЭТАП 1: ИНДЕКСАЦИЯ ДОКУМЕНТОВ")
    print("=" * 70)

    for fname in test_files:
        file_path = raw_dir / fname
        print(f"\nОбработка: {fname}")

        if not file_path.exists():
            print(f"   Файл не найден, пропускаем")
            continue

        # 1. Извлечь текст
        extract_result = text_extractor.extract(file_path)
        if not extract_result['success']:
            print(f"   Ошибка извлечения: {extract_result['error']}")
            continue

        text = extract_result['text']
        meta = extract_result['metadata']
        print(f"   Извлечено: {meta['words']} слов, {meta['pages']} страниц")

        # 2. Определить тип
        doc_type = doc_analyzer.analyze_document_type(text, filename=fname, metadata=meta)
        language = doc_analyzer.detect_language(text)
        print(f"   Тип: {doc_type}, Язык: {language}")

        # 3. Разбить на chunks
        chunks = splitter.split_document(text=text, doc_type=doc_type)
        print(f"   Chunks: {len(chunks)}")

        # 4. Индексировать
        doc_metadata = {
            'filename': fname,
            'doc_type': doc_type,
            'language': language,
            'pages': meta['pages'],
            'total_words': meta['words'],
            'file_hash': meta['file_hash'][:16]
        }

        indexed = indexer.index_chunks(
            chunks=chunks,
            document_id=meta['file_hash'][:16],
            document_metadata=doc_metadata
        )
        print(f"   Индексировано: {indexed} chunks")

    # Статистика
    print("\n" + "=" * 70)
    print("СТАТИСТИКА КОЛЛЕКЦИИ")
    print("=" * 70)
    stats = indexer.get_statistics()
    print(f"Всего chunks: {stats['total_chunks']}")
    print(f"Всего документов: {stats['total_documents']}")
    print(f"Типы документов: {stats['doc_types']}")
    print(f"Языки: {stats['languages']}")

    # Тестовые запросы
    print("\n" + "=" * 70)
    print("ЭТАП 2: ТЕСТОВЫЕ ЗАПРОСЫ")
    print("=" * 70)

    test_queries = [
        "thermal barrier coating microstructure",
        "теплозащитное покрытие температуропроводность",
        "plasma spraying zirconia",
    ]

    for query in test_queries:
        print(f"\nЗапрос: '{query}'")
        results = indexer.search(query, n_results=3)

        if results:
            for i, res in enumerate(results):
                print(f"\n   [{i+1}] Distance: {res['distance']:.4f}")
                print(f"       Doc: {res['metadata'].get('filename', 'N/A')}")
                print(f"       Section: {res['metadata'].get('section', 'N/A')}")
                preview = res['text'][:150].replace('\n', ' ')
                print(f"       Text: {preview}...")
        else:
            print("   Ничего не найдено")

    print("\n" + "=" * 70)
    print("ТЕСТ ЗАВЕРШЁН")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    _run_indexer_test()