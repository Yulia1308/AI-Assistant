#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_extractor.py

Извлечение технологических режимов напыления (метод, параметры процесса,
результирующие свойства покрытия) из текста статьи с помощью GigaChat.

В отличие от формул, режимы напыления сильно различаются по набору
параметров в зависимости от метода (плазменное, детонационное,
газопламенное, холодное напыление и т.д.) — поэтому параметры процесса
хранятся гибко, в виде произвольного набора "ключ: значение", а не в
жёстко заданных колонках.
"""

import json
import re
from typing import Dict, List, Tuple


def primary_parameters(normalized):
    keys = {'distance_mm': 'Дистанция напыления', 'temperature_c': 'Температура частиц',
            'feed_rate': 'Расход порошка'}
    return {field: normalized[key].get('value') for field, key in keys.items() if key in normalized}


class RegimeExtractor:
    """
    Извлекает описанные в тексте технологические режимы напыления
    вместе с полученными результатами (пористость, прочность сцепления,
    твёрдость и т.д.) через LLM (GigaChat).
    """

    CHUNK_CHARS = 4500
    MIN_MARKER_HITS = 3
    DEBUG = True
    MAX_TOKENS = 4000

    HEURISTIC_MARKERS = [
        'режим', 'параметр', 'ток дуги', 'расход', 'расстояние напыления',
        'скорость напыления', 'давление', 'пористост', 'прочность сцепления',
        'адгези', 'твёрдост', 'твердост', 'напряжение дуги', 'подача порошка',
        'мощность', 'температур',
        # английские статьи
        'spray distance', 'standoff', 'stand-off', 'porosity', 'bond strength',
        'microhardness', 'hardness', 'arc current', 'current', 'voltage',
        'powder feed', 'feed rate', 'gas flow', 'flow rate', 'parameters',
        'spraying', 'substrate', 'adhesion', 'coating',
    ]
    # Ключевые слова для распознавания нормализованных параметров.
    # Порядок важен не имеет значения — ищем по вхождению подстроки в
    # названии параметра, которое вернула модель.
    DISTANCE_KEYS = ['дистанция', 'расстояние напыления', 'distance']
    TEMPERATURE_KEYS = ['температур', 'temperature']
    FEED_RATE_KEYS = ['подача порошка', 'расход порошка', 'feed rate', 'feed_rate']
    # Названия параметров, описывающие РАЗНИЦУ или ПРИРОСТ ("на сколько изменилась
    # температура"), а не само значение параметра. Такие числа нельзя считать
    # абсолютной температурой/дистанцией и конвертировать из K в °C.
    DELTA_NAME_MARKERS = ['разниц', 'прирост', 'увеличен', 'уменьшен', 'изменен',
                          'повышен', 'снижен', 'понижен', 'отклонен', 'delta', 'differ',
                          'increase', 'decrease', 'Δ']

    @classmethod
    def _is_delta_parameter(cls, param_name, raw):
        """True, если параметр — разница/прирост, а не абсолютное значение."""
        name = str(param_name or '').lower()
        if any(m.lower() in name for m in cls.DELTA_NAME_MARKERS):
            return True
        # значение со знаком в начале ("+230 K", "-92 m/s") — тоже относительное
        return str(raw or '').strip()[:1] in ('+', '\u2212') or \
            (str(raw or '').strip()[:1] == '-' and len(str(raw).strip()) > 1 and str(raw).strip()[1].isdigit())

    @classmethod
    def has_meaningful_content(cls, regime):
        """Отбрасывает ровно один вид мусора: запись, где параметры ЕСТЬ, но все они
        разницы/приросты ("+230 K", "разница скорости"), а результата (пористость,
        прочность сцепления, твёрдость) нет. Записи с пустыми параметрами не трогаем:
        в них значения могут быть в тексте или в прочих свойствах."""
        def filled(v):
            return v not in (None, '', 'null') and str(v).strip() != ''
        if any(filled(regime.get(k)) for k in ('porosity_percent', 'bond_strength', 'hardness')):
            return True
        params = regime.get('parameters') or {}
        if not params:
            return True
        return any(not cls._is_delta_parameter(n, v) for n, v in params.items())

    @staticmethod
    def _parse_value_with_unit(raw):
        """
        Извлечь число и единицу измерения из строки вида "120 мм", "12 см",
        "180 °C", "0,25÷0,9 м" (диапазон усредняется, запятая -> точка).
        Возвращает (значение, единица) или (None, None).
        """
        if not raw:
            return None, None
        text = str(raw).replace(',', '.')
        numbers = re.findall(r'\d+\.?\d*', text)
        numbers = [float(n) for n in numbers if n not in ('', '.')]
        if not numbers:
            return None, None
        value = sum(numbers[:2]) / 2 if len(numbers) >= 2 else numbers[0]

        text_lower = text.lower()
        if 'мкм' in text_lower or '\u00b5m' in text_lower or '\u03bcm' in text_lower:
            unit = 'um'   # микрометры, не метры
        elif 'см' in text_lower:
            unit = 'cm'
        elif 'мм' in text_lower or 'mm' in text_lower:
            unit = 'mm'
        elif re.search(r'(?<![a-zа-яё])[kк](?![a-zа-яё])', text_lower):
            # отдельная буква "K"/"к" (не часть другого слова) — кельвины.
            # Проверяем ДО общей проверки на "м", иначе слово "температура ... 2350 K"
            # никогда не дойдёт до этой ветки (там нет буквы "м" вообще, но на
            # всякий случай порядок важен для похожих формулировок).
            unit = 'k'
        elif '°c' in text_lower or '°с' in text_lower or 'град' in text_lower:
            unit = 'c'
        elif 'м' in text_lower:
            unit = 'm'
        else:
            unit = None
        return value, unit

    @classmethod
    def _find_normalized(cls, parameters, keys, to_mm=False, to_celsius=False):
        """Найти первый параметр, чьё название совпадает с одним из ключевых
        слов, и вернуть его числовое значение (для дистанции — в мм,
        для температуры, если to_celsius=True, — в °C с конвертацией K→°C)."""
        for param_name, raw in (parameters or {}).items():
            name_lower = param_name.lower()
            if cls._is_delta_parameter(param_name, raw):
                continue
            if any(k in name_lower for k in keys):
                value, unit = cls._parse_value_with_unit(raw)
                if value is None:
                    continue
                if to_mm:
                    if unit == 'cm':
                        value *= 10
                    elif unit == 'um':
                        value /= 1000
                    elif unit == 'm':
                        value *= 1000
                    # unit == 'mm' или None -> считаем, что уже в мм
                if to_celsius and unit == 'k':
                    value -= 273.15
                    # unit == 'c' или None -> считаем, что уже в °C
                return value
        return None

    def normalize_parameters(self, parameters: dict) -> dict:
        """
        Достать из свободного словаря parameters нормализованные поля
        distance_mm / temperature_c / feed_rate, если они там есть.
        parameters_json при этом никуда не девается — это дополнение,
        а не замена, нужен именно для регрессии в задаче 7.
        """
        from .units import normalize_parameters

        legacy = {
            'distance_mm': self._find_normalized(parameters, self.DISTANCE_KEYS, to_mm=True),
            'temperature_c': self._find_normalized(parameters, self.TEMPERATURE_KEYS, to_celsius=True),
            'feed_rate': self._find_normalized(parameters, self.FEED_RATE_KEYS),
        }
        return {**legacy, **primary_parameters(normalize_parameters(parameters)['params'])}

    # --- Проверка извлечённых значений по исходному тексту -----------------------
    # Маркеры в контексте, по которым значение получено расчётом/оптимизацией
    # по картам свойств, а не измерено в эксперименте.
    CALCULATED_MARKERS = ['изолин', 'по картам', 'по карте', 'точки пересечения',
                          'оптимизировать режим', 'оптимизируя', 'заданное значение',
                          'заданным значением', 'заданное значени']
    UPPER_BOUND_RE = r'(?:до|не более|не выше|менее|<|\u2264)\s*(?:около\s+|порядка\s+)?$'

    @staticmethod
    def _normalize_for_numbers(text):
        """Текст в удобный для поиска чисел вид: десятичная запятая -> точка, единые тире и пробелы."""
        t = str(text or '').replace('\xa0', ' ').replace('\u2212', '-').replace('\u2013', '-')
        return re.sub(r'(\d),(\d)', r'\1.\2', t)

    @staticmethod
    def _number_candidates(num):
        cands = {num}
        if '.' in num:
            cands.add(num.rstrip('0').rstrip('.'))
        return {c for c in cands if c}

    @classmethod
    def _numbers_in(cls, value):
        norm = cls._normalize_for_numbers(value)
        return re.findall(r'\d+(?:\.\d+)?', norm)

    @classmethod
    def _find_number(cls, num, norm_text):
        """Позиции числа в нормализованном тексте (как отдельного числа, не части другого)."""
        positions = []
        for cand in cls._number_candidates(num):
            for m in re.finditer(r'(?<![\d.])' + re.escape(cand) + r'(?![\d])', norm_text):
                positions.append(m.start())
        return positions

    @classmethod
    def _is_supported(cls, value, norm_text):
        """Значение подтверждено текстом: хотя бы одно из его чисел встречается в исходном
        фрагменте. Значение без чисел нечем проверять, оно считается допустимым."""
        numbers = cls._numbers_in(value)
        if not numbers:
            return True
        return any(cls._find_number(n, norm_text) for n in numbers)

    @classmethod
    def _only_upper_bound(cls, value, norm_text):
        """True, если число везде в тексте стоит после «до/не более/менее» (граница, а не значение)."""
        positions = []
        for n in cls._numbers_in(value):
            positions.extend(cls._find_number(n, norm_text))
        if not positions:
            return False
        return all(re.search(cls.UPPER_BOUND_RE, norm_text[max(0, p - 25):p].lower()) for p in positions)

    @classmethod
    def _is_calculated(cls, regime):
        if regime.get('is_calculated') is True:
            return True
        context = str(regime.get('context') or '').lower()
        return any(m in context for m in cls.CALCULATED_MARKERS)

    @classmethod
    def postprocess_regimes(cls, regimes, chunk_text):
        """Очистка ответа модели по исходному тексту фрагмента:
          - режимы, полученные расчётом/по картам свойств, отбрасываются (это не измерения);
          - параметры без числа или с числом, которого нет в тексте, удаляются;
          - пористость/твёрдость/прочность, которых нет в тексте (модель «досчитала»), обнуляются;
          - «пористость до N %» не записывается как точное значение, а уходит в other_properties.
        """
        norm = cls._normalize_for_numbers(chunk_text)
        result = []
        for r in regimes:
            if not isinstance(r, dict):
                continue
            if cls._is_calculated(r):
                continue
            notes = []

            params = {}
            for name, raw in (r.get('parameters') or {}).items():
                if raw in (None, ''):
                    continue
                if cls._is_supported(raw, norm):   # значения без чисел (тип газа и т.п.) оставляем
                    params[name] = raw
            r['parameters'] = params

            por = r.get('porosity_percent')
            if por not in (None, ''):
                try:
                    por_val = float(str(por).replace(',', '.'))
                except ValueError:
                    por_val = None
                if por_val is None or not cls._is_supported(str(por), norm):
                    r['porosity_percent'] = None
                elif r.get('is_upper_bound') is True or cls._only_upper_bound(str(por), norm):
                    r['porosity_percent'] = None
                    notes.append(f'пористость до {por_val:g} %')
                else:
                    token = re.escape(str(por).replace(',', '.')).replace(r'\.', '[.,]')
                    explicit_percent = re.search(rf'(?<![\d.,]){token}\s*%', norm)
                    percent_column = re.search(r'(?:пористость|porosity)\s*[,([]?\s*%', norm, re.I)
                    if 0 < por_val < 1 and not (explicit_percent or percent_column):
                        r['parameters']['Пористость'] = str(por)
                        r['porosity_percent'] = None
                    else:
                        r['porosity_percent'] = por_val
            else:
                r['porosity_percent'] = None

            for field in ('bond_strength', 'hardness'):
                val = r.get(field)
                if val not in (None, '') and not cls._is_supported(val, norm):
                    r[field] = None

            if notes:
                other = str(r.get('other_properties') or '').strip()
                r['other_properties'] = '; '.join(x for x in [other] + notes if x)

            r.pop('is_calculated', None)
            r.pop('is_upper_bound', None)
            # после проверки в записи ничего не осталось (модель выдумала все значения)
            if (not r['parameters'] and r.get('porosity_percent') is None
                    and not r.get('hardness') and not r.get('bond_strength')
                    and not str(r.get('other_properties') or '').strip()):
                continue
            result.append(r)
        return result

    def __init__(self, llm_client):
        """
        Args:
            llm_client: экземпляр GigaChatClient (уже инициализированный)
        """
        self.llm_client = llm_client

    def extract_regimes(self, page_texts: List[Tuple[int, str]], filename: str = "") -> List[Dict]:
        """
        Найти все описанные в тексте режимы напыления.

        Args:
            page_texts: список (номер_страницы, текст_страницы), в порядке
                документа. Для форматов без постраничной разбивки (TXT/DOCX/ODT)
                просто передавай [(1, весь_текст)] — работает как раньше.
            filename: имя файла, для контекста в промпте.

        Returns:
            список dict вида:
            {
                'method': str,
                'substrate_material': str,
                'coating_material': str,
                'parameters': dict,
                'porosity_percent': float | None,
                'bond_strength': str,
                'hardness': str,
                'other_properties': str,
                'context': str,
                'source_page': str,  # например "5" или "5-6", если чанк охватывал 2 страницы
            }
        """
        if not page_texts:
            return []

        full_text = "\n\n".join(t for _, t in page_texts)
        if not full_text.strip():
            return []

        if not self.llm_client:
            print("   RegimeExtractor: LLM недоступен, пропуск извлечения режимов")
            return []

        if not self._looks_like_has_regimes(full_text):
            return []

        chunks = self._split_into_chunks_by_page(page_texts, self.CHUNK_CHARS)
        all_regimes = []

        for chunk_text, page_range in chunks:
            regimes = self._extract_from_chunk(chunk_text, filename)
            for regime in regimes:
                regime['source_page'] = page_range
            all_regimes.extend(r for r in regimes if self.has_meaningful_content(r))

        return all_regimes

    def _looks_like_has_regimes(self, text: str) -> bool:
        """
        Дешёвая эвристика на уровне ВСЕГО документа (не куска!) —
        проверяем один раз, есть ли смысл вообще вызывать LLM.
        Проверка по кускам не делается намеренно: параметры и результаты
        часто разнесены по разным частям статьи (режимы в одном разделе,
        результаты в другом), и по отдельному куску легко ошибочно
        отсеять то, что в сумме по документу выглядит явным сигналом.
        """
        text_lower = text.lower()
        hits = sum(1 for m in self.HEURISTIC_MARKERS if m in text_lower)
        if self.DEBUG:
            print(f"      [режимы] маркеров найдено: {hits} (нужно >= {self.MIN_MARKER_HITS})")
        return hits >= self.MIN_MARKER_HITS

    def _split_into_chunks_by_page(
            self, page_texts: List[Tuple[int, str]], chunk_chars: int
    ) -> List[Tuple[str, str]]:
        """
        Собрать чанки из последовательных страниц, не превышая chunk_chars,
        и вернуть их вместе с диапазоном страниц, который покрывает каждый чанк.

        В отличие от старой версии (резала по абзацам без привязки к странице),
        здесь минимальная единица — целая страница: если одна страница сама
        больше chunk_chars, она всё равно идёт отдельным чанком целиком
        (не режем страницу пополам, чтобы не терять номер посередине).

        Returns:
            список (текст_чанка, диапазон_страниц), где диапазон_страниц —
            строка вида "5" (одна страница) или "5-7" (несколько подряд).
        """
        chunks = []
        current_pages = []
        current_texts = []
        current_len = 0

        def flush():
            if not current_texts:
                return
            text = '\n\n'.join(current_texts)
            if len(current_pages) == 1:
                page_range = str(current_pages[0])
            else:
                page_range = f"{current_pages[0]}-{current_pages[-1]}"
            chunks.append((text, page_range))

        for page_num, page_text in page_texts:
            if not page_text or not page_text.strip():
                continue
            if current_len + len(page_text) > chunk_chars and current_texts:
                flush()
                current_pages = []
                current_texts = []
                current_len = 0
            current_pages.append(page_num)
            current_texts.append(page_text)
            current_len += len(page_text)

        flush()
        return chunks

    def _extract_from_chunk(self, chunk: str, filename: str) -> List[Dict]:
        prompt = f"""Ты — эксперт по технологиям газотермического и детонационного напыления покрытий.

Найди в приведённом фрагменте текста ВСЕ КОНКРЕТНЫЕ технологические режимы
напыления — то есть случаи, где указаны реальные числовые параметры процесса
(ток, напряжение, расход газа, расстояние напыления, скорость и т.п.)
И/ИЛИ полученные в результате свойства покрытия (пористость, прочность
сцепления, твёрдость и т.д.). Если указаны только параметры без результата
или только результат без параметров — всё равно верни запись, заполнив то,
что есть, а остальное оставь пустым.

ТАБЛИЦЫ. Блоки «ТАБЛИЦА (стр. N)» — это таблицы статьи, колонки разделены знаком |.
Каждая колонка (или строка) с отдельным сочетанием условий — ОТДЕЛЬНЫЙ режим. Например,
если сверху заданы «H = 17 см | H = 20 см», «I = 100 А | I = 150 А», а ниже строки
скорости, температуры, твёрдости и пористости, то режимов столько, сколько колонок, и
в каждом режиме берутся значения из СВОЕЙ колонки (дистанция и ток этой колонки и её
скорость, твёрдость, пористость). Не склеивай колонки между собой.

ТОЧНОСТЬ ЧИСЕЛ: переписывай числа ровно как в тексте. Ничего не вычисляй, не округляй и
не выводи сам (например, «вдвое выше» — это не число). Если числа в тексте нет,
оставь поле пустым.
Если значение дано как граница («до 10 %», «не более 5 %»), ставь "is_upper_bound": true.
Если значение получено РАСЧЁТОМ, по карте свойств, пересечению изолиний или оптимизацией,
а не измерено на образце, ставь "is_calculated": true.

НЕ СЧИТАЙ режимом и не записывай:
- сравнения и приросты ("скорость выше на 30 м/с", "температура выросла на 25 K"),
  если нет самих значений параметров и результата;
- размеры и конструкцию оборудования (длина камеры, диаметр сопла);
- общие выводы и обзорные утверждения без конкретного режима;
- температуру плазмы или газа в целом, если это не параметр конкретного режима.

ВАЖНО: текст извлечён из PDF автоматически, поэтому числа и подписи могут
быть немного искажены (перепутан порядок, слиплись пробелы) — восстанавливай
по смыслу, не требуй идеальной читаемости.

Файл: {filename}

ТЕКСТ:
{chunk}

Для КАЖДОГО найденного режима верни:
- "method": метод напыления (например: "плазменное напыление", "детонационно-газовое напыление", "газопламенное напыление", "холодное напыление") или null, если не указан
- "substrate_material": материал подложки/основы, если упомянут, иначе null
- "coating_material": материал покрытия/порошка, если упомянут, иначе null
- "parameters": объект с параметрами процесса в свободной форме, ключ — название параметра на русском, значение — строка с числом и единицей измерения (например: {{"ток дуги": "180 А", "расстояние напыления": "120 мм"}}). Если параметров нет — пустой объект {{}}
- "porosity_percent": числовое значение пористости в процентах, если указано (только число, без знака %), иначе null
- "bond_strength": прочность сцепления покрытия с подложкой как строка с единицами (например "25 МПа"), если указана, иначе null
- "hardness": твёрдость покрытия как строка с единицами, если указана, иначе null
- "other_properties": любые другие упомянутые свойства покрытия одной строкой, иначе null
- "context": одна-две фразы вокруг для контекста
- "is_upper_bound": true, если пористость указана как граница («до N»), иначе false
- "is_calculated": true, если значения получены расчётом/оптимизацией/по карте, иначе false

Если в тексте нет ни одного режима с параметрами или результатами — верни пустой список [].

Верни ТОЛЬКО валидный JSON-массив, без пояснений и без markdown-обёрток:
[
  {{"method": "...", "substrate_material": "...", "coating_material": "...", "parameters": {{}}, "porosity_percent": null, "bond_strength": null, "hardness": null, "other_properties": null, "context": "...", "is_upper_bound": false, "is_calculated": false}}
]"""

        try:
            messages = [{"role": "user", "content": prompt}]
            content = self.llm_client.ask(messages, max_tokens=self.MAX_TOKENS, temperature=0.1)

            if not content:
                if self.DEBUG:
                    print("      [режимы] GigaChat вернул пустой ответ")
                return []

            parsed = self._parse_json_array(content)
            before = len(parsed)
            parsed = self.postprocess_regimes(parsed, chunk)
            if self.DEBUG:
                print(f"      [режимы] ответ {len(content)} симв., принято записей: {len(parsed)} из {before} (после проверки по тексту)")
                if not parsed:
                    print(f"      [режимы] начало ответа: {content[:200]!r}")
            return parsed

        except Exception as e:
            print(f"   Ошибка извлечения режимов: {e}")
            return []

    @staticmethod
    def _salvage_truncated(json_str: str):
        """Обрезанный ответ: оставить полностью закрытые объекты верхнего уровня."""
        depth, in_str, esc, last_end = 0, False, False, -1
        for i, ch in enumerate(json_str):
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    last_end = i
        if last_end < 0:
            return None
        try:
            return json.loads(json_str[:last_end + 1].rstrip().rstrip(',') + ']')
        except json.JSONDecodeError:
            return None

    def _parse_json_array(self, content: str) -> List[Dict]:
        content = re.sub(r'^```\s*json\s*', '', content.strip(), flags=re.IGNORECASE)
        content = re.sub(r'\s*```\s*$', '', content)

        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            json_str = match.group(0)
        else:
            # ответ мог оборваться до закрывающей «]»
            start = content.find('[')
            if start < 0:
                return []
            json_str = content[start:]

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError:
            fixed = re.sub(r',\s*]', ']', json_str)
            fixed = re.sub(r',\s*}', '}', fixed)
            try:
                data = json.loads(fixed)
            except json.JSONDecodeError:
                data = self._salvage_truncated(json_str)
                if data is None:
                    return []

        if not isinstance(data, list):
            return []

        result = []
        for item in data:
            if not isinstance(item, dict):
                continue

            has_params = bool(item.get('parameters'))

            has_numeric_result = any([
                item.get('porosity_percent') is not None,
                item.get('bond_strength'),
                item.get('hardness'),
            ])

            # Одного названия метода или текстового свойства недостаточно.
            # Сохраняем только если есть параметры процесса
            # ИЛИ числовой/измеряемый результат.
            if not (has_params or has_numeric_result):
                continue

            porosity = item.get('porosity_percent')
            try:
                porosity = float(porosity) if porosity is not None else None
            except (ValueError, TypeError):
                porosity = None

            parameters = item.get('parameters')
            if not isinstance(parameters, dict):
                parameters = {}

            result.append({
                'method': item.get('method') or '',
                'substrate_material': item.get('substrate_material') or '',
                'coating_material': item.get('coating_material') or '',
                'parameters': parameters,
                'porosity_percent': porosity,
                'bond_strength': str(item.get('bond_strength') or ''),
                'hardness': str(item.get('hardness') or ''),
                'other_properties': str(item.get('other_properties') or ''),
                'context': str(item.get('context') or ''),
            })

        return result