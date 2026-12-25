#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
rag_pipeline.py

Главный модуль RAG-системы для научно-технических документов.

Объединяет:
- TextExtractor: извлечение текста
- DocumentAnalyzer: определение типа документа
- MetadataExtractor: извлечение метаданных через LLM
- DocumentSplitter: разбиение на chunks
- ChromaIndexer: индексация и поиск в ChromaDB
- FormulaExtractor: извлечение математических формул
- ImageExtractor: извлечение изображений/графиков

LLM-бэкенд: GigaChat (Сбер) через gigachat_client.py
"""

import os
import re
import json
import shutil
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

from .text_extractor import TextExtractor
from .document_analyzer import DocumentAnalyzer
from .document_splitter import DocumentSplitter
from .chroma_indexer import ChromaIndexer

from .gigachat_client import GigaChatClient
from .formula_extractor import FormulaExtractor
from .image_extractor import ImageExtractor
from .regime_extractor import RegimeExtractor
try:
    from .table_extractor import pages_with_tables
except Exception:  # PyMuPDF недоступен: режимы извлекаются как раньше, по тексту
    pages_with_tables = None
from .lexical_search import LexicalIndex, rrf_merge, tokenize, is_on_topic
from . import answer_verifier as av
from . import material_extract
from .terminology import GLOSSARY_PROMPT

# Заглушка-подпись, которую ImageExtractor подставляет, если рядом с картинкой
# в тексте не нашлось реальной подписи "Рис. N: ...". Такие картинки нельзя
# осмысленно показать пользователю — исключаем их из поиска и показа.
_PLACEHOLDER_CAPTION_RE = re.compile(r'^Рисунок\s+\d+\s*\(без подписи в тексте\)$')

# Режим автопроверки чисел в ответе: 'off' | 'flag' (предупреждение) | 'strip' (удалять предложения с выдуманными числами)
VERIFY_MODE = os.environ.get('RAG_VERIFY_MODE', 'flag').lower()
# Максимальное расстояние (чем меньше, тем строже) для рисунков и формул
FIGURE_MAX_DISTANCE = float(os.environ.get('RAG_FIGURE_MAX_DISTANCE', '1.3'))
FORMULA_MAX_DISTANCE = float(os.environ.get('RAG_FORMULA_MAX_DISTANCE', '1.4'))


try:
    from .metadata_extractor import MetadataExtractor
    METADATA_EXTRACTOR_AVAILABLE = True
except Exception:
    METADATA_EXTRACTOR_AVAILABLE = False


LEXICAL_GATE = os.environ.get('RAG_LEXICAL_GATE', '1') != '0'
FIGURE_REQUIRE_OVERLAP = os.environ.get('RAG_FIGURE_REQUIRE_OVERLAP', '1') != '0'

try:
    RAG_MAX_DISTANCE = float(os.getenv('RAG_MAX_DISTANCE', '0') or 0)
except ValueError:
    RAG_MAX_DISTANCE = 0.0


def _select_figures(figs: List[Dict], question: str, limit: int = 2,
                    extra_questions: Optional[List[str]] = None) -> List[Dict]:
    """Убрать повторы (одна и та же картинка/подпись) и рисунки, подпись которых
    не имеет общих слов с вопросом (логотипы, схемы не по теме).
    extra_questions: перевод вопроса на другой язык: подпись рисунка может быть
    на английском, а вопрос на русском."""
    variants = [set(tokenize(q)) for q in [question] + list(extra_questions or []) if q]
    q_terms = variants[0] if variants else set()
    seen, out = set(), []
    for f in figs:
        key = (f.get('doc_id'), (f.get('caption') or '').strip().lower())
        path_key = f.get('image_path')
        if key in seen or (path_key and path_key in seen):
            continue
        if FIGURE_REQUIRE_OVERLAP:
            # хватает одного общего слова только у коротких вопросов; иначе нужно два,
            # чтобы не показывать рисунок из того же документа по одному случайному слову
            cap_terms = set(tokenize(f.get('caption') or ''))
            if not any(len(v & cap_terms) >= min(2, len(v)) for v in variants if v):
                continue
        seen.add(key)
        if path_key:
            seen.add(path_key)
        out.append(f)
        if len(out) >= limit:
            break
    return out


def _clean_answer_text(text: str) -> str:
    """Убрать «Источники: [1], .» (список выводится отдельно) и висящие запятые после удалённых ссылок."""
    text = re.sub(r'(?im)^[ \t]*(?:\*\*)?Источники?(?:\*\*)?:.*$', '', text)
    text = re.sub(r'\s+,', ',', text)
    text = re.sub(r'\[(\d+(?:,\s*\d+)*)\]\s*,\s*(?=[.\n]|$)', r'[\1]', text)
    text = re.sub(r',\s*\.', '.', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()



class RAGPipeline:
    """
    Полный RAG-пайплайн для научно-технических документов.
    LLM-бэкенд: GigaChat.
    """

    def __init__(
        self,
        collection_name: str = "thermal_spray_rag",
        persist_directory="./chroma_db",
        chunk_size: int = 800,
        chunk_overlap: int = 150,
        extract_metadata_via_llm: bool = False,
        gigachat_model: str = "GigaChat-Pro"
    ):
        print("Инициализация RAG Pipeline...")

        # Компоненты обработки
        self.text_extractor = TextExtractor()
        self.doc_analyzer = DocumentAnalyzer()
        self.splitter = DocumentSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap
        )

        # ChromaDB (основная коллекция — текст)
        self.indexer = ChromaIndexer(
            collection_name=collection_name,
            persist_directory=persist_directory
        )

        # Опционально: MetadataExtractor
        self.extract_metadata_via_llm = extract_metadata_via_llm
        self.metadata_extractor = None
        if extract_metadata_via_llm and METADATA_EXTRACTOR_AVAILABLE:
            try:
                self.metadata_extractor = MetadataExtractor()
                print("   MetadataExtractor включён")
            except Exception as e:
                print(f"   MetadataExtractor недоступен: {e}")

        # GigaChat клиент для генерации ответов
        self.llm_client = None
        # Ключ по умолчанию (серверный) берётся из .env. Если его нет, клиент всё равно
        # создаётся: пользователь может ввести свой ключ на странице (см. gigachat_client).
        gigachat_key = os.getenv('GIGACHAT_AUTHORIZATION_KEY') or ''
        try:
            self.llm_client = GigaChatClient(
                authorization_key=gigachat_key,
                model=gigachat_model,
                scope=os.getenv('GIGACHAT_SCOPE', 'GIGACHAT_API_PERS')
            )
            if gigachat_key:
                print(f"   GigaChat клиент инициализирован (модель: {gigachat_model})")
            else:
                print("   GIGACHAT_AUTHORIZATION_KEY не найден: ключ должен ввести пользователь на странице")
        except Exception as e:
            print(f"   Ошибка инициализации GigaChat: {e}")

        # Индексатор и экстрактор формул
        self.formula_indexer = ChromaIndexer(
            collection_name=f"{collection_name}_formulas",
            persist_directory=persist_directory
        )
        self.formula_extractor = FormulaExtractor(self.llm_client) if self.llm_client else None

        # Индексатор и экстрактор изображений
        self.figure_indexer = ChromaIndexer(
            collection_name=f"{collection_name}_figures",
            persist_directory=persist_directory
        )
        images_output_dir = str(Path(persist_directory) / "extracted_images")
        self.image_extractor = ImageExtractor(output_dir=images_output_dir)

        # Database Manager для метаданных
        from .database_manager import DatabaseManager
        db_path = persist_directory + "/documents.db"
        self.db = DatabaseManager(db_path=db_path)
        print("   Database Manager инициализирован")

        # Экстрактор режимов напыления
        self.regime_extractor = RegimeExtractor(self.llm_client) if self.llm_client else None
        self._lexical = LexicalIndex(self.indexer.collection)

        print("RAG Pipeline готов\n")

    def _translate_query(self, query: str, target_lang: str) -> str:
        if not self.llm_client:
            return query

        if target_lang == 'en':
            prompt = (
                "Translate the following Russian text to English. "
                "Return ONLY the translation, nothing else:\n\n" + query
            )
        else:
            prompt = (
                "Translate the following English text to Russian. "
                "Return ONLY the translation, nothing else:\n\n" + query
            )

        try:
            messages = [{"role": "user", "content": prompt}]
            translated = self.llm_client.ask(messages, max_tokens=500, temperature=0.1)
            if translated:
                translated = translated.strip()
                # GigaChat на некоторые вопросы отвечает отговоркой вместо перевода — такой «перевод» не годится для поиска
                if av.is_refusal(translated) or len(translated) > 4 * len(query) + 80:
                    print("   Перевод запроса отклонён (отговорка или слишком длинный ответ), используем исходный текст")
                    return query
                return translated
            return query
        except Exception as e:
            print(f"   Ошибка перевода: {e}")
            return query

    def _detect_query_language(self, query: str) -> str:
        cyrillic_count = sum(1 for c in query if '\u0400' <= c <= '\u04FF')
        if cyrillic_count > len(query) * 0.3:
            return 'ru'
        return 'en'

    def clear_index(self):
        deleted = self.indexer.clear_collection()
        print(f" Очистили индекс: удалено {deleted} chunks")

    def add_document(
        self,
        file_path: str,
        force_reindex: bool = False
    ) -> Dict:
        file_path = Path(file_path)
        print(f"Обработка: {file_path.name}")

        result = {
            'filename': file_path.name,
            'success': False,
            'error': None,
            'chunks_indexed': 0,
            'metadata': {}
        }

        # 1. Извлечь текст
        print("   1️⃣ Извлечение текста...")
        extract_result = self.text_extractor.extract(file_path)

        if not extract_result['success']:
            result['error'] = extract_result['error']
            print(f"   Ошибка: {result['error']}")
            return result

        text = extract_result['text']
        file_meta = extract_result['metadata']
        document_id = file_meta['file_hash'][:16]

        # page_texts есть только для PDF (см. text_extractor.py, шаг A) —
        # для остальных форматов (TXT/DOCX/ODT) считаем весь текст "страницей 1"
        page_texts = file_meta.get('page_texts') or [(1, text)]

        print(f"      Слов: {file_meta['words']}, Страниц: {file_meta['pages']}")

        if not force_reindex:
            existing = self.indexer.search_by_document(document_id)
            if existing:
                print(f"   ⏭️ Документ уже проиндексирован ({len(existing)} chunks)")
                result['success'] = True
                result['chunks_indexed'] = len(existing)
                result['metadata'] = {'already_indexed': True}
                return result

        # 2. Определить тип документа
        print("   2️⃣ Анализ типа документа...")
        doc_type = self.doc_analyzer.analyze_document_type(
            text, filename=file_path.name, metadata=file_meta
        )
        language = self.doc_analyzer.detect_language(text)
        structure = self.doc_analyzer.analyze_structure(text)

        if doc_type == 'abstract' and file_path.suffix.lower() == '.pdf' and language == 'en':
            doc_type = 'article'

        print(f"      Тип: {doc_type}, Язык: {language}")

        # 3. Извлечь метаданные через LLM (опционально)
        llm_metadata = {}
        if self.extract_metadata_via_llm:
            if self.metadata_extractor:
                print("   3️⃣ Извлечение метаданных через LLM...")
                try:
                    llm_metadata = self.metadata_extractor.extract_metadata(
                        full_text=text,
                        filename=file_path.name,
                        doc_type=doc_type
                    )
                    print(f"   Название: {llm_metadata.get('title', 'N/A')[:50]}...")
                except Exception as e:
                    print(f"   Ошибка LLM: {e}")
            else:
                print("   MetadataExtractor не доступен")
        else:
            llm_metadata = {
                'title': file_path.stem,
                'authors': [],
                'abstract': f"Документ: {file_path.name}\nТип: {doc_type}\nЯзык: {language}",
                'keywords': [doc_type, language],
                'citation': f"{file_path.name} (Quality: {file_meta['quality_score']})"
            }
            print("   3️⃣ Используются базовые метаданные (LLM отключён)")

        # 4. Разбить на chunks
        print("   4️⃣ Разбиение на chunks...")
        chunks = self.splitter.split_document(
            text=text,
            doc_type=doc_type,
            metadata={'filename': file_path.name}
        )
        stats = self.splitter.get_statistics(chunks)
        print(f"      Chunks: {stats['total_chunks']}, Среднее слов: {stats['avg_words_per_chunk']}")

        # 5. Индексировать в ChromaDB
        print("   5️⃣ Индексация в ChromaDB...")

        if force_reindex:
            deleted = self.indexer.delete_document(document_id)
            if deleted:
                print(f"      Удалено старых: {deleted}")

        doc_metadata = {
            'filename': file_path.name,
            'doc_type': doc_type,
            'language': language,
            'pages': file_meta['pages'],
            'total_words': file_meta['words'],
            'quality_score': file_meta['quality_score'],
            'has_chapters': structure['has_chapters'],
            'has_references': structure['has_references'],
        }

        if llm_metadata:
            doc_metadata['title'] = llm_metadata.get('title', '')[:200]
            doc_metadata['authors'] = llm_metadata.get('authors', [])
            doc_metadata['doi'] = llm_metadata.get('doi', '')
            doc_metadata['publication_date'] = llm_metadata.get('publication_date', '')
            doc_metadata['journal'] = llm_metadata.get('journal', '')

        indexed = self.indexer.index_chunks(
            chunks=chunks,
            document_id=document_id,
            document_metadata=doc_metadata
        )

        print(f"   Проиндексировано: {indexed} chunks")

        doc_id = file_meta['file_hash'][:16]

        # 7. Сохранить текст и исходник в processed_texts/
        processed_text_path = ''
        processed_original_path = ''
        try:
            base_processed = Path("processed_texts")

            topic_category = llm_metadata.get("topic_category") if isinstance(llm_metadata, dict) else None
            if isinstance(topic_category, dict):
                topic_category = topic_category.get("text", None)

            category = None
            if topic_category in ("materials", "technologies", "applications",
                                  "characterization", "modeling", "modeling_simulation", "books"):
                category = topic_category
            else:
                if doc_type in ("book", "textbook", "monograph"):
                    category = "books"
                elif doc_type in ("article", "review", "abstract", "thesis_abstract"):
                    category = "technologies"
                else:
                    category = "applications"

            if category == "modeling":
                category = "modeling_simulation"

            category_dir = base_processed / category
            texts_dir = category_dir / "texts"
            original_dir = category_dir / "original"
            texts_dir.mkdir(parents=True, exist_ok=True)
            original_dir.mkdir(parents=True, exist_ok=True)

            text_path = texts_dir / f"{doc_id}.txt"
            with open(text_path, "w", encoding="utf-8") as f_out:
                f_out.write(text)

            original_name = f"{doc_id}__{file_path.name}"
            original_path = original_dir / original_name
            try:
                shutil.copy2(str(file_path), str(original_path))
            except Exception as e_copy:
                print(f" Не удалось скопировать исходный файл в processed_texts: {e_copy}")

            try:
                processed_text_path = str(text_path.relative_to(Path.cwd())) if text_path.is_absolute() else str(text_path)
                processed_original_path = str(original_path.relative_to(Path.cwd())) if original_path.is_absolute() else str(original_path)
            except ValueError:
                processed_text_path = str(text_path)
                processed_original_path = str(original_path)

            print(f" Сохранено в processed_texts/{category}:")
            print(f"     текст:    {text_path}")
            print(f"     исходник: {original_path}")

        except Exception as e:
            print(f" Ошибка сохранения в processed_texts: {e}")

        # 6. Сохранить метаданные в SQLite3
        print("   6️⃣ Сохранение метаданных в БД...")

        llm_title = llm_metadata.get('title', file_path.stem)
        if isinstance(llm_title, dict):
            llm_title = llm_title.get('text', file_path.stem)

        llm_authors = llm_metadata.get('authors', [])
        if isinstance(llm_authors, dict):
            llm_authors = list(llm_authors.values()) if llm_authors else []
        elif isinstance(llm_authors, str):
            llm_authors = [llm_authors]

        llm_summary = llm_metadata.get('abstract', '')
        if isinstance(llm_summary, dict):
            llm_summary = str(llm_summary)

        is_short_txt_abstract = (
            doc_type == 'abstract'
            and file_path.suffix.lower() in ('.txt', '.md')
            and file_meta.get('words', 0) <= 400
            and language == 'en'
        )

        if is_short_txt_abstract and self.llm_client:
            try:
                translated = self._translate_query(text, 'ru')
                if translated:
                    llm_summary = translated
            except Exception as e:
                print(f" Ошибка перевода реферата статьи: {e}")

        llm_keywords = llm_metadata.get('keywords', [])
        if isinstance(llm_keywords, dict):
            llm_keywords = list(llm_keywords.values()) if llm_keywords else []
        elif isinstance(llm_keywords, str):
            llm_keywords = [llm_keywords]

        llm_citation = llm_metadata.get('citation', '')
        if isinstance(llm_citation, dict):
            llm_citation = str(llm_citation)

        llm_doi = llm_metadata.get('doi', '')
        if isinstance(llm_doi, dict):
            llm_doi = str(llm_doi)

        llm_url = llm_metadata.get('url', '')
        if isinstance(llm_url, dict):
            llm_url = str(llm_url)

        db_success = self.db.add_document(
            doc_id=doc_id,
            filename=file_path.name,
            processed_text_path=processed_text_path,
            processed_original_path=processed_original_path,
            title=llm_title,
            authors=llm_authors,
            doc_type=doc_type,
            language=language,
            pages=file_meta['pages'],
            total_words=file_meta['words'],
            quality_score=file_meta['quality_score'],
            summary=llm_summary,
            citation=llm_citation,
            keywords=llm_keywords,
            doi=llm_doi,
            url=llm_url,
        )

        if db_success:
            print(f" Метаданные сохранены в БД")
            try:
                from . import document_delete
                document_delete.remember_hash(self.db.connection, doc_id, file_meta['file_hash'])
            except Exception as hash_error:
                print(f" Контрольная сумма не сохранена: {hash_error}")
        else:
            print(f" Ошибка сохранения в БД (индексация продолжена)")

        # 8. Извлечь и проиндексировать формулы
        if self.formula_extractor:
            print("   8️⃣ Извлечение формул...")
            try:
                self.db.clear_formulas_for_document(doc_id)
                self.formula_indexer.collection.delete(where={'doc_id': doc_id})

                formulas = self.formula_extractor.extract_formulas(page_texts, filename=file_path.name)

                for formula in formulas:
                    formula_id = self.db.add_formula(
                        doc_id=doc_id,
                        latex=formula['latex'],
                        description=formula['description'],
                        context=formula['context'],
                        source_page=formula.get('source_page'),
                    )

                    if formula['description']:
                        self.formula_indexer.index_chunks(
                            chunks=[self._make_text_chunk(formula['description'])],
                            document_id=f"formula_{formula_id}",
                            document_metadata={
                                'doc_id': doc_id,
                                'filename': file_path.name,
                                'latex': formula['latex'],
                                'formula_id': formula_id,
                                'source_page': formula.get('source_page'),
                            }
                        )

                print(f"   Найдено формул: {len(formulas)}")
            except Exception as e:
                print(f"   Ошибка извлечения формул: {e}")
        else:
            print("   FormulaExtractor недоступен (нет LLM), формулы пропущены")

        # 9. Извлечь и проиндексировать изображения
        if self.image_extractor:
            print("   9️⃣ Извлечение изображений...")
            try:
                self.db.clear_figures_for_document(doc_id)
                self.figure_indexer.collection.delete(where={'doc_id': doc_id})

                from . import figure_pages
                if figure_pages.available():
                    # подпись и картинка берутся с одной страницы PDF
                    figures = figure_pages.extract_page_figures(
                        str(file_path), doc_id, str(self.image_extractor.output_dir))
                else:
                    figures = self.image_extractor.extract_images(str(file_path), doc_id, full_text=text)

                for figure in figures:
                    figure_id = self.db.add_figure(
                        doc_id=doc_id,
                        image_path=figure['image_path'],
                        caption=figure['caption'],
                        context=figure['context'],
                        source_page=figure.get('source_page'),
                    )

                    if figure['caption']:
                        self.figure_indexer.index_chunks(
                            chunks=[self._make_text_chunk(figure['caption'])],
                            document_id=f"figure_{figure_id}",
                            document_metadata={
                                'doc_id': doc_id,
                                'filename': file_path.name,
                                'image_path': figure['image_path'],
                                'figure_id': figure_id,
                                'source_page': figure.get('source_page'),
                            }
                        )

                print(f"   Найдено изображений: {len(figures)}")
            except Exception as e:
                print(f"   Ошибка извлечения изображений: {e}")
        else:
            print("   ImageExtractor недоступен, изображения пропущены")

        # 10. Извлечь и сохранить режимы напыления
        if self.regime_extractor:
            print("   Извлечение режимов напыления...")
            try:
                self.db.clear_regimes_for_document(doc_id)

                regime_pages = page_texts
                if pages_with_tables is not None:
                    try:
                        regime_pages = pages_with_tables(file_path, page_texts)
                    except Exception as table_error:
                        print(f"   Таблицы не извлечены ({table_error}), режимы берутся из текста")
                regimes = self.regime_extractor.extract_regimes(regime_pages, filename=file_path.name)

                for regime in regimes:
                    normalized = self.regime_extractor.normalize_parameters(regime['parameters'])
                    self.db.add_regime(
                        doc_id=doc_id,
                        method=regime['method'],
                        substrate_material=regime['substrate_material'],
                        coating_material=regime['coating_material'],
                        parameters=regime['parameters'],
                        distance_mm=normalized['distance_mm'],
                        temperature_c=normalized['temperature_c'],
                        feed_rate=normalized['feed_rate'],
                        porosity_percent=regime['porosity_percent'],
                        bond_strength=regime['bond_strength'],
                        hardness=regime['hardness'],
                        other_properties=regime['other_properties'],
                        context=regime['context'],
                        source_page=regime.get('source_page'),
                    )

                print(f"   Найдено режимов напыления: {len(regimes)}")
            except Exception as e:
                print(f"   Ошибка извлечения режимов напыления: {e}")
        else:
            print("   RegimeExtractor недоступен (нет LLM), режимы пропущены")

        result['success'] = True
        result['chunks_indexed'] = indexed
        result['metadata'] = doc_metadata
        return result

    def _make_text_chunk(self, text: str):
        """Обернуть произвольный текст (описание формулы/подпись картинки) в Chunk для индексации в ChromaDB."""
        from .document_splitter import Chunk
        return Chunk(
            text=text,
            index=0,
            start_char=0,
            end_char=len(text),
        )

    def search_formulas(self, query: str, n_results: int = 5,
                        doc_ids: Optional[List[str]] = None) -> List[Dict]:
        """Семантический поиск формул по описанию (опционально — только в указанных документах)."""
        where = None
        if doc_ids is not None:
            if not doc_ids:
                return []
            where = {'doc_id': {'$in': list(doc_ids)}}
        results = self.formula_indexer.search(query=query, n_results=n_results, where=where)
        formatted = []
        for res in results:
            formatted.append({
                'latex': res['metadata'].get('latex', ''),
                'description': res['text'],
                'doc_id': res['metadata'].get('doc_id', ''),
                'filename': res['metadata'].get('filename', ''),
                'distance': res['distance'],
            })
        return formatted

    def search_figures(self, query: str, n_results: int = 5,
                       doc_ids: Optional[List[str]] = None) -> List[Dict]:
        """Семантический поиск изображений по подписи (опционально — только в указанных документах)."""
        where = None
        if doc_ids is not None:
            if not doc_ids:
                return []
            where = {'doc_id': {'$in': list(doc_ids)}}
        results = self.figure_indexer.search(query=query, n_results=n_results, where=where)
        formatted = []
        for res in results:
            caption = res['text']
            if _PLACEHOLDER_CAPTION_RE.match(caption.strip()):
                continue  # пропускаем картинки без реальной подписи
            formatted.append({
                'image_path': res['metadata'].get('image_path', ''),
                'caption': caption,
                'doc_id': res['metadata'].get('doc_id', ''),
                'filename': res['metadata'].get('filename', ''),
                'distance': res['distance'],
            })
        return formatted

    def get_all_regimes(self) -> List[Dict]:
        """Получить все собранные режимы напыления (для задачи 7 — регрессии)."""
        return self.db.get_all_regimes()

    def add_directory(
        self,
        directory_path: str,
        recursive: bool = False,
        force_reindex: bool = False
    ) -> List[Dict]:
        directory = Path(directory_path)
        results = []

        extensions = self.text_extractor.supported_formats.keys()
        files = []

        for ext in extensions:
            if recursive:
                files.extend(directory.rglob(f"*{ext}"))
            else:
                files.extend(directory.glob(f"*{ext}"))

        files = sorted(files)
        print(f"Найдено файлов: {len(files)}\n")

        for file_path in files:
            result = self.add_document(str(file_path), force_reindex=force_reindex)
            results.append(result)
            print()

        return results

    def reindex_category_from_processed(
        self,
        category: str,
        force_reindex: bool = True,
    ) -> None:
        base_processed = Path("processed_texts")
        category_dir = base_processed / category
        texts_dir = category_dir / "texts"

        if not texts_dir.exists():
            print(f"Каталог с текстами не найден: {texts_dir}")
            return

        text_files = sorted(texts_dir.glob("*.txt"))
        if not text_files:
            print(f"В категории '{category}' нет текстов для переиндексации")
            return

        print(f"\nПереиндексация категории '{category}' из {texts_dir}")
        print(f"   Найдено файлов: {len(text_files)}\n")

        for text_path in text_files:
            doc_id = text_path.stem
            print("=" * 60)
            print(f"Документ: {doc_id}")
            print(f"Текст:    {text_path}")

            try:
                text = text_path.read_text(encoding="utf-8")
            except Exception as e:
                print(f" Ошибка чтения текста: {e}")
                continue

            db_doc = self.db.get_document(doc_id)
            if not db_doc:
                print(f" Документ {doc_id} не найден в БД, пропускаем")
                continue

            doc_metadata = {
                "filename": db_doc.get("filename"),
                "doc_type": db_doc.get("doc_type"),
                "language": db_doc.get("language"),
                "pages": db_doc.get("pages"),
                "total_words": db_doc.get("total_words"),
                "quality_score": db_doc.get("quality_score"),
            }

            doc_metadata["title"] = db_doc.get("title")
            doc_metadata["has_chapters"] = False
            doc_metadata["has_references"] = False

            chunks = self.splitter.split_document(
                text=text,
                doc_type=db_doc.get("doc_type"),
                metadata={"filename": db_doc.get("filename")},
            )

            stats = self.splitter.get_statistics(chunks)
            print(f"  Chunks: {stats['total_chunks']}, Среднее слов: {stats['avg_words_per_chunk']}")

            if force_reindex:
                deleted = self.indexer.delete_document(doc_id)
                if deleted:
                    print(f"  Удалено старых чанков: {deleted}")

            indexed = self.indexer.index_chunks(
                chunks=chunks,
                document_id=doc_id,
                document_metadata=doc_metadata,
            )

            print(f"  Проиндексировано заново: {indexed} chunks\n")

        print(f"Завершена переиндексация категории '{category}'\n")

    def search(
        self,
        query: str,
        n_results: int = 5,
        doc_type: str = None,
        language: str = None
    ) -> List[Dict]:
        where = {}
        if doc_type:
            where['doc_type'] = doc_type
        if language:
            where['language'] = language

        where_filter = where if where else None

        return self.indexer.search(
            query=query,
            n_results=n_results,
            where=where_filter
        )

    def ask(
        self,
        question: str,
        n_context_chunks: int = 16,
        language: str = None
    ) -> Dict:
        result = {
            'question': question,
            'answer': '',
            'sources': [],
            'figures': [],
            'model': None
        }

        query_lang = self._detect_query_language(question)
        print(f"   Язык запроса: {query_lang}")

        if query_lang == 'ru':
            query_ru = question
            query_en = self._translate_query(question, 'en')
            print(f"   Перевод на EN: {query_en[:80]}...")
        else:
            query_en = question
            query_ru = self._translate_query(question, 'ru')
            print(f"   Перевод на RU: {query_ru[:80]}...")

        print("   Поиск по русским источникам...")
        results_ru = self.search(query_ru, n_results=n_context_chunks // 2)

        print("   Поиск по английским источникам...")
        results_en = self.search(query_en, n_results=n_context_chunks // 2)

        seen_ids = set()
        all_results = []

        for res in results_ru + results_en:
            res_id = res.get('id', '')
            if res_id not in seen_ids:
                seen_ids.add(res_id)
                all_results.append(res)

        all_results.sort(key=lambda x: x['distance'])
        sem_results = all_results[:n_context_chunks]
        best_sem_distance = sem_results[0]['distance'] if sem_results else None

        # гибридный поиск: добавляем лексические (BM25) совпадения по словам вопроса
        lex_ru, lex_en = [], []
        lexical_failed = False
        try:
            lex_ru = self._lexical.search(query_ru, n_results=n_context_chunks)
            lex_en = self._lexical.search(query_en, n_results=n_context_chunks)
            lex_results = [l for l in (lex_ru, lex_en) if l]
        except Exception as e:
            # сбой поиска не означает «вне темы»: не применяем проверку по словам
            lexical_failed = True
            print(f"   ОШИБКА лексического поиска (проверка «вне темы» пропущена): {e}")
            lex_results = []
        print(f"   Лексических совпадений: RU={len(lex_ru)}, EN={len(lex_en)}")
        # вопрос не по теме: ни одного совпадения по словам ни в русском, ни в английском виде
        if LEXICAL_GATE and not lexical_failed and not is_on_topic([lex_ru, lex_en]):
            print("   Нет совпадений по ключевым словам — вопрос вне темы базы, ответ без вызова LLM")
            result['answer'] = "В найденных источниках этого нет."
            result['off_topic'] = True
            return result

        all_results = rrf_merge(sem_results, lex_results, n_context_chunks) if lex_results else sem_results

        print(f"   Найдено уникальных chunks: {len(all_results)}")

        if all_results and best_sem_distance is not None:
            best = best_sem_distance
            print(f"   Лучшая distance: {best:.3f} (порог RAG_MAX_DISTANCE={RAG_MAX_DISTANCE or 'выкл.'})")
            if RAG_MAX_DISTANCE and best > RAG_MAX_DISTANCE:
                result['answer'] = "В найденных источниках этого нет."
                return result

        context_doc_ids = []
        for r in all_results:
            d = r['metadata'].get('document_id', '')
            if d and d not in context_doc_ids:
                context_doc_ids.append(d)

        if not all_results:
            result['answer'] = "К сожалению, не найдено релевантной информации в базе знаний."
            return result

        # 4.5 Поиск релевантных формул
        formula_results = []
        if self.formula_extractor:
            try:
                # только формулы из документов, попавших в контекст ответа
                formula_results = self.search_formulas(question, n_results=3, doc_ids=context_doc_ids)
                formula_results = [f for f in formula_results if f['distance'] < FORMULA_MAX_DISTANCE]
            except Exception as e:
                print(f"   Ошибка поиска формул: {e}")

        print(f"   Найдено релевантных формул: {len(formula_results)}")

        # 4.6 Рисунки ищутся ПОСЛЕ генерации ответа — только в документах, на которые он ссылается
        result['figures'] = []

        # 5. Группировка по документам и получение цитирований
        documents_map = {}
        chunk_to_doc_mapping = {}

        for i, res in enumerate(all_results):
            doc_id = res['metadata'].get('document_id', '')
            if not doc_id:
                doc_id = res['metadata'].get('filename', f"unknown_{i}")

            if doc_id not in documents_map:
                db_doc = self.db.get_document(doc_id)
                raw_citation = None
                doi = None
                url = None

                if db_doc:
                    raw_citation = db_doc.get('citation')
                    doi = db_doc.get('doi') or ""
                    url = db_doc.get('url') or ""

                if not raw_citation:
                    title = res['metadata'].get('title', res['metadata'].get('filename', 'N/A'))
                    authors = res['metadata'].get('authors', [])
                    if authors and isinstance(authors, list):
                        author_str = ', '.join(authors)
                        raw_citation = f"{author_str}. {title}"
                    else:
                        raw_citation = title

                full_citation = raw_citation
                if doi:
                    full_citation += f". DOI: {doi}"
                elif url:
                    full_citation += f". URL: {url}"

                doc_title = ((db_doc or {}).get('title')
                             or res['metadata'].get('title')
                             or res['metadata'].get('filename', ''))
                documents_map[doc_id] = {
                    'title': str(doc_title).replace('[Ошибка извлечения] ', '').strip()[:160],
                    'citation': full_citation,
                    'filename': res['metadata'].get('filename', 'N/A'),
                    'chunks': [],
                    'source_num': len(documents_map) + 1,
                    'doi': doi,
                    'url': url,
                }

            documents_map[doc_id]['chunks'].append(i)
            chunk_to_doc_mapping[i] = doc_id

        print(f"   Уникальных документов: {len(documents_map)}")

        context_parts = []
        for i, res in enumerate(all_results):
            doc_id = chunk_to_doc_mapping.get(i)
            if doc_id and doc_id in documents_map:
                source_num = documents_map[doc_id]['source_num']
                part = f"[Источник {source_num}: {documents_map[doc_id]['title']}]\n{res['text']}"
                context_parts.append(part)
            else:
                part = f"[Источник ?]\n{res['text']}"
                context_parts.append(part)

        context = "\n\n".join(context_parts)

        source_texts = {}
        for i, res in enumerate(all_results):
            d = chunk_to_doc_mapping.get(i)
            if d in documents_map:
                n = documents_map[d]['source_num']
                source_texts[n] = source_texts.get(n, '') + '\n' + res['text']

        result['sources'] = []
        for doc_id, doc_info in documents_map.items():
            result['sources'].append({
                'source_num': doc_info['source_num'],
                'citation': doc_info['citation'],
                'filename': doc_info['filename'],
                'doc_id': doc_id,
                'chunks_count': len(doc_info['chunks'])
            })

        result['sources'].sort(key=lambda x: x['source_num'])

        if not self.llm_client:
            result['answer'] = f"LLM недоступен. Найденный контекст:\n\n{context[:2000]}..."
            return result

        MAX_CONTEXT_CHARS = 80_000
        if len(context) > MAX_CONTEXT_CHARS:
            context = context[:MAX_CONTEXT_CHARS] + "\n\n[... контекст обрезан ...]"

        formulas_block = ""
        if formula_results:
            formulas_block = "\n\nРЕЛЕВАНТНЫЕ ФОРМУЛЫ (используй, если вопрос требует расчёта или формулы):\n"
            for i, f in enumerate(formula_results, 1):
                formulas_block += f"\nФормула {i} (из {f['filename']}):\n{f['latex']}\n{f['description']}\n"

        table_rule = ('\n' + material_extract.TABLE_RULE) if material_extract.is_properties_question(question) else ''
        prompt = f"""Ты — научный ассистент по термическому напылению, защитным покрытиям и материаловедению.
Твоя задача — точно передать сведения из источников. Главное требование: данные в ответе не должны противоречить друг другу и источникам.

КОНТЕКСТ (фрагменты источников на русском и английском; у каждого указаны номер и название):

{context}
{formulas_block}

{GLOSSARY_PROMPT}

ПРАВИЛА:
1. Отвечай на РУССКОМ языке.
2. Используй ТОЛЬКО сведения из контекста. Знания вне контекста не добавляй. Если на часть вопроса в контексте нет ответа, напиши: «В найденных источниках этого нет».
2а. Если пользователь просит показать рисунок, микрофотографию, схему или график, а в контексте есть подпись или описание такого рисунка («Рис. N. ...»), не отвечай отказом: кратко перескажи, что на нём изображено (по подписи и окружающему тексту) со ссылкой на источник. Сам рисунок система покажет отдельно.
3. Каждое утверждение с числом или свойством сопровождай ссылкой на номер источника из контекста: [1], [2]. Используй только номера из заголовков «[Источник N: ...]»; в тексте не пиши слова «Источник N», только ссылку в квадратных скобках. Несколько источников: [1, 2].
4. Числа и единицы переноси из источника дословно: без пересчёта, округления и усреднения. Указывай условия, при которых получено значение (материал, метод напыления, режим, метод измерения).
5. Если разные источники дают разные значения одной и той же характеристики, приведи ОБА значения с условиями и ссылками («по [1] ... при ..., по [2] ... при ...»). Не усредняй, не выбирай «правильное» и не объединяй их в одно утверждение.
6. Не переноси свойства, термины и режимы одного метода напыления или материала на другой. Если источник посвящён другому методу, чем спрашивает пользователь, скажи об этом.
6а. Не переноси зависимость или оптимум с одной характеристики на другую. Если в источнике «оптимальная дистанция» или тенденция указана для КИМ (коэффициента использования материала), твёрдости, прочности сцепления и т. п., а вопрос про пористость, так и напиши («по [1] для КИМ…»), а не выдавай это за результат по пористости. Называй именно ту характеристику, для которой значение приведено в источнике.
7. Числа, единицы и химические формулы пиши обычным текстом (Al2O3, 1,64 %, 280–300 А). LaTeX ($$...$$) используй только для формул из раздела РЕЛЕВАНТНЫЕ ФОРМУЛЫ: приведи формулу и объясни обозначения.
8. Не создавай список источников в конце: он выводится отдельно.
9. Структурируй ответ подзаголовками, если тема обширная.{table_rule}

ВОПРОС: {question}

ОТВЕТ:"""

        try:
            messages = [{"role": "user", "content": prompt}]
            answer = self.llm_client.ask(messages, max_tokens=2000, temperature=0.1)
            if answer:
                result['answer'] = answer
            else:
                result['answer'] = "GigaChat не вернул ответ. Попробуйте повторить запрос."
            result['model'] = self.llm_client.model
        except Exception as e:
            result['answer'] = (
                f"Ошибка генерации ответа GigaChat: {e}\n\n"
                f"Найденный контекст:\n{context[:1500]}..."
            )

        self._postprocess_answer(result, question, source_texts, context_doc_ids,
                                   other_question=(query_en if query_lang == 'ru' else query_ru))
        return result

    def _postprocess_answer(self, result: Dict, question: str,
                            source_texts: Dict[int, str], context_doc_ids: List[str],
                            other_question: Optional[str] = None) -> None:
        """
        1) проверка чисел ответа по тексту источников;
        2) перенумерация ссылок [n] по порядку упоминания, в списке остаются только процитированные источники;
        3) рисунки — только из процитированных документов.
        Любая ошибка здесь не должна ломать ответ.
        """
        answer = result.get('answer') or ''
        sources = result.get('sources') or []
        if not answer or not sources or not result.get('model'):
            return

        if av.is_refusal(answer):
            # Модель честно сказала, что ответа в источниках нет — показывать
            # список источников и картинки в этом случае вводит в заблуждение,
            # как будто на них что-то опирается.
            result['sources'] = []
            result['figures'] = []
            return

        try:
            valid = {s['source_num'] for s in sources}

            report = None
            if VERIFY_MODE != 'off':
                report = av.verify_answer_numbers(answer, question, source_texts)
                result['verification'] = report
                if VERIFY_MODE == 'strip':
                    answer = av.strip_unsupported(answer, report)

            # модель иногда пишет «[Источник 3]» вместо «[3]»: приводим к единому виду,
            # иначе ссылки не распознаются, а рисунки подбираются не по тем документам
            answer = re.sub(r'\[\s*Источник[а-я]*\s+(\d+(?:\s*,\s*\d+)*)\s*\]', r'[\1]', answer)
            answer, mapping = av.renumber_citations(answer, valid)
            if mapping:
                cited = []
                for s in sources:
                    if s['source_num'] in mapping:
                        cited.append(dict(s, source_num=mapping[s['source_num']]))
                cited.sort(key=lambda x: x['source_num'])
                result['sources'] = cited
                fig_doc_ids = [s['doc_id'] for s in cited]
            else:
                # В ответе нет ссылок [n]. Оставляем только источники, в тексте которых
                # встречаются числа из ответа (иначе показали бы все найденные документы).
                ans_nums = {v for _, v in av.significant_numbers(answer)}
                if ans_nums:
                    hit = [s for s in sources
                           if ans_nums & av.number_set(source_texts.get(s['source_num'], ''))]
                    if hit:
                        hit.sort(key=lambda s: -len(ans_nums & av.number_set(source_texts.get(s['source_num'], ''))))
                        best = len(ans_nums & av.number_set(source_texts.get(hit[0]['source_num'], '')))
                        keep = [s for s in hit if len(ans_nums & av.number_set(source_texts.get(s['source_num'], ''))) >= max(1, best // 2)]
                        result['sources'] = [dict(s, source_num=i + 1) for i, s in enumerate(keep)]
                # картинки без ссылок не показываем: неясно, к какому документу их привязать
                fig_doc_ids = []

            if report and VERIFY_MODE == 'flag':
                warning = av.format_warning(report)
                if warning:
                    answer = answer.rstrip() + '\n\n' + warning

            answer = av.unwrap_simple_math(answer)
            answer = _clean_answer_text(answer)
            result['answer'] = answer

            if self.image_extractor and fig_doc_ids:
                num_by_doc = {s['doc_id']: s['source_num'] for s in result['sources']}
                figs = self.search_figures(question, n_results=8, doc_ids=fig_doc_ids)
                other_q = other_question
                if other_q and other_q != question:
                    # поиск и по переводу вопроса: подписи рисунков бывают на другом языке
                    by_key = {(f.get('image_path'), f.get('caption')): f for f in figs}
                    for f in self.search_figures(other_q, n_results=8, doc_ids=fig_doc_ids):
                        k = (f.get('image_path'), f.get('caption'))
                        if k not in by_key or f['distance'] < by_key[k]['distance']:
                            by_key[k] = f
                    figs = sorted(by_key.values(), key=lambda f: f['distance'])
                for f in figs:
                    print(f"   рисунок {f.get('filename','')}: distance={f['distance']:.3f} | {f['caption'][:60]!r}")
                figs = [f for f in figs if f['distance'] < FIGURE_MAX_DISTANCE]
                figs = _select_figures(figs, question, limit=2, extra_questions=[other_q])
                for f in figs:
                    f['source_num'] = num_by_doc.get(f['doc_id'])
                result['figures'] = figs
            print(f"   Найдено релевантных изображений: {len(result['figures'])}")
        except Exception as e:
            print(f"   Ошибка постобработки ответа: {e}")

    def _format_sources_output(self, result: Dict) -> str:
        if not result.get('sources'):
            return ""

        output = "\nИСТОЧНИКИ:\n"
        output += "=" * 80 + "\n"

        for src in result['sources']:
            output += f"[{src['source_num']}] {src['citation']}\n"

        output += "=" * 80 + "\n"
        return output

    def get_document_summary(self, doc_id: str) -> Dict:
        db_doc = self.db.get_document(doc_id)

        if not db_doc:
            return {
                'success': False,
                'error': 'Документ не найден в БД'
            }

        citation = db_doc.get('citation') or ''
        doi = db_doc.get('doi') or ''
        url = db_doc.get('url') or ''

        full_citation = citation
        if doi:
            full_citation = f"{citation} DOI: {doi}"
        elif url:
            full_citation = f"{citation} URL: {url}"

        return {
            'success': True,
            'title': db_doc.get('title'),
            'authors': db_doc.get('authors', []),
            'doc_type': db_doc.get('doc_type'),
            'language': db_doc.get('language'),
            'pages': db_doc.get('pages'),
            'total_words': db_doc.get('total_words'),
            'summary': db_doc.get('summary'),
            'keywords': db_doc.get('keywords', []),
            'citation': full_citation,
            'processed_text_path': db_doc.get('processed_text_path'),
            'processed_original_path': db_doc.get('processed_original_path'),
            'doi': doi,
            'url': url,
        }

    def search_documents_by_metadata(self, query: str) -> List[Dict]:
        return self.db.search_documents(query)

    def get_statistics(self) -> Dict:
        return self.indexer.get_statistics()


def interactive_mode():
    print("\n" + "=" * 70)
    print("RAG СИСТЕМА ДЛЯ НАУЧНО-ТЕХНИЧЕСКИХ ДОКУМЕНТОВ (GigaChat)")
    print("=" * 70)

    pipeline = RAGPipeline(
        collection_name="thermal_spray_rag",
        persist_directory="./chroma_db",
        extract_metadata_via_llm=True,
        gigachat_model="GigaChat-Pro"
    )

    stats = pipeline.get_statistics()
    print(f"\nВ базе: {stats['total_chunks']} chunks из {stats['total_documents']} документов")

    print("Команды:")
    print(" /add <путь_к_файлу>         - добавить ОДИН документ из raw_documents")
    print(" /reindex <путь_к_файлу>     - переиндексировать ОДИН документ")
    print(" /adddir <путь_к_каталогу>   - добавить/переиндексировать ВСЕ документы в каталоге")
    print(" /stats                      - общая статистика по индексам")
    print(" /search <запрос>            - быстрый поиск по чанкам")
    print(" /quit                       - выход")
    print(" <вопрос>                    - задать произвольный вопрос к RAG\n")

    while True:
        try:
            user_input = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nДо свидания!")
            break

        if not user_input:
            continue

        if user_input.lower() in ['/quit', 'quit', 'выход', 'exit', 'q']:
            print("До свидания!")
            break

        elif user_input.startswith('/add '):
            path = user_input[5:].strip()
            pipeline.add_document(path)

        elif user_input.startswith('/reindex '):
            path = user_input[9:].strip()
            pipeline.add_document(path, force_reindex=True)

        elif user_input.startswith('/adddir '):
            path = user_input[8:].strip()
            pipeline.add_directory(path, force_reindex=True)

        elif user_input == '/stats':
            stats = pipeline.get_statistics()
            print(f"\nСтатистика:")
            print(f"   Chunks: {stats['total_chunks']}")
            print(f"   Документов: {stats['total_documents']}\n")

        elif user_input.startswith('/search '):
            query = user_input[8:].strip()
            results = pipeline.search(query, n_results=3)
            for i, res in enumerate(results):
                print(f"\n   [{i+1}] {res['metadata'].get('filename', 'N/A')}")
                print(f"       {res['text'][:150]}...")

        else:
            print("\nДумаю...")
            result = pipeline.ask(user_input, n_context_chunks=10)
            print(f"\nОТВЕТ:")
            print(result['answer'])
            sources_output = pipeline._format_sources_output(result)
            print(sources_output)


if __name__ == "__main__":
    interactive_mode()