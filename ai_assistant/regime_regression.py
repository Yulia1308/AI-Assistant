#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_regression.py

Построение регрессионных моделей "параметр процесса напыления -> свойство покрытия"
(в первую очередь — пористость) по данным, собранным в таблице spray_regimes.

Подход:
1. Из всех записей с известным результатом (например, porosity_percent) и
   непустыми параметрами извлекаются числовые значения параметров (парсинг
   строк вида "30 В", "280-300 A", "0,25÷0,9 м" -> число или среднее диапазона).
2. Записи группируются по названию параметра (например, "напряжение дуги").
3. Для каждой группы с >= 2 точками строится полиномиальная регрессия
   (линейная при 2 точках, квадратичная при 3+, но не выше 2 степени —
   чтобы модель оставалась интерпретируемой и не переобучалась на малых данных).
4. Считается коэффициент детерминации R^2.

ВАЖНО: при количестве точек, равном числу коэффициентов модели (например,
3 точки и квадратичная регрессия), R^2 будет равен 1.0 — это математическая
неизбежность точной подгонки, а не показатель качества модели. Такие случаи
явно помечаются как "точная подгонка, недостаточно данных для проверки".
"""

import re
import json
from typing import Dict, List, Optional, Tuple

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False


class RegimeRegression:
    """
    Строит регрессионные модели "параметр процесса -> результат" по данным
    из таблицы spray_regimes (через DatabaseManager.get_all_regimes()).
    """

    # Какие поля результата поддерживаются для регрессии.
    # Ключ — имя поля в записи, значение — человекочитаемое название.
    RESULT_FIELDS = {
        'porosity_percent': 'пористость (%)',
        'hardness': 'твёрдость',
        'bond_strength': 'прочность сцепления',
    }

    def __init__(self, db_manager):
        """
        Args:
            db_manager: экземпляр DatabaseManager (для доступа к get_all_regimes())
        """
        self.db = db_manager
        self.models: Dict[str, Dict] = {}  # ключ "метод|материал|параметр|результат" -> модель
        self.multivariate_models: Dict[
            str, Dict] = {}  # ключ "метод|материал->результат" -> модель (distance+temperature)

    # =========================================================
    #  Парсинг числовых значений из текстовых параметров
    # =========================================================

    @staticmethod
    def _parse_numeric(value: str) -> Optional[float]:
        """
        Извлечь числовое значение из строки параметра.

        Примеры:
            "30 В"            -> 30.0
            "280-300 A"       -> 290.0 (среднее диапазона)
            "0,25÷0,9 м"      -> 575.0 (среднее, переведено в мм — см. ниже)
            "1,64"            -> 1.64
            "22,1 см"         -> 221.0 (переведено в мм, а не 22.1 как есть)

        ВАЖНО: строки с единицами длины (см/м) приводятся к миллиметрам —
        та же логика, что в RegimeExtractor._parse_value_with_unit, продублированная
        здесь намеренно (см. её докстринг про независимость экстракторов). Без этого
        значения в сантиметрах молча искажаются в 10 раз (баг, найденный на реальных
        данных: "22,1 см" читалось как 22.1, хотя это 221 мм).
        """
        if value is None:
            return None

        text = str(value).replace(',', '.')
        # степень в единице ("м3/мин", "см3/мин", "мм2") — не число значения
        text = re.sub(r'(?<=[мМ])[23](?=/|\b)', '', text)
        text_lower = text.lower()

        numbers = re.findall(r'\d+\.?\d*', text)
        if not numbers:
            return None

        numbers = [float(n) for n in numbers if n not in ('', '-', '.')]
        if not numbers:
            return None

        result = sum(numbers[:2]) / 2 if len(numbers) >= 2 else numbers[0]

        # Приведение единиц длины к мм (только если это явно единица длины,
        # не спутать с "мин" в "80 мин" или "мА" в "10 мА" — поэтому проверяем
        # "см"/одиночную "м" после цифры, как в regime_extractor.py)
        # Единицы скорости и расхода (м/с, м3/мин, см3/мин) длиной не считаются:
        # после "м"/"см" не должно идти слово, косая черта или степень.
        if re.search(r'\d\s*см(?![\w/\u00b2\u00b3])', text_lower):
            result *= 10
        elif re.search(r'\d\s*м(?![\w/\u00b2\u00b3])', text_lower):
            result *= 1000

        return result

    # =========================================================
    #  Сбор данных для регрессии
    # =========================================================

    # Методы, не относящиеся к газотермическому напылению: в регрессию не берутся.
    EXCLUDED_METHOD_MARKERS = (
        'испарен', 'вакуумное осажд', 'гальванич', 'анодн', 'магнетрон',
        'электронно-лучев', 'ионно-плазм', 'ионно-лучев', 'cvd', 'pvd', 'eb-pvd',
        'оксидир', 'электролит', 'химическое осажд', 'xrd', 'анализ',
    )

    @classmethod
    def is_regression_regime(cls, regime: dict) -> bool:
        """Режим пригоден для регрессии: указан метод и он относится к напылению."""
        method = (regime.get('method') or '').strip().lower()
        if not method or method == 'не указан':
            return False
        return not any(m in method for m in cls.EXCLUDED_METHOD_MARKERS)

    def build_datasets(self) -> Dict[str, List[Tuple[float, float]]]:
        """
        Собрать все возможные наборы данных (X, Y) для регрессии из базы.

        Группировка идёт по ключу "метод|материал_покрытия|параметр|поле_результата" —
        так объединяются только сопоставимые между собой измерения (один и тот же
        метод напыления, один и тот же материал, один и тот же варьируемый параметр).

        Returns:
            dict: ключ группы -> список точек [(x1, y1), (x2, y2), ...]
        """
        regimes = self.db.get_all_regimes()
        datasets: Dict[str, List[Tuple[float, float]]] = {}

        for regime in regimes:
            if not self.is_regression_regime(regime):
                continue
            method = regime.get('method') or 'не указан'
            material = regime.get('coating_material') or 'не указан'
            parameters = regime.get('parameters') or {}

            for result_field, result_label in self.RESULT_FIELDS.items():
                y_raw = regime.get(result_field)
                if y_raw is None or y_raw == '':
                    continue
                y_value = y_raw if result_field == 'porosity_percent' else self._parse_numeric(y_raw)
                if y_value is None:
                    continue

                for param_name, param_raw in parameters.items():
                    x_value = self._parse_numeric(param_raw)
                    if x_value is None:
                        continue

                    key = f"{method} | {material} | {param_name} -> {result_label}"
                    datasets.setdefault(key, []).append((x_value, float(y_value)))

        return datasets

    # =========================================================
    #  Построение регрессии
    # =========================================================

    def _fit_polynomial(self, points: List[Tuple[float, float]]) -> Optional[Dict]:
        """
        Подобрать полиномиальную регрессию (степень 1 или 2, не выше числа точек - 1)
        и посчитать R^2.
        """
        if not NUMPY_AVAILABLE:
            print("numpy не установлен — регрессия недоступна (pip install numpy)")
            return None

        if len(points) < 2:
            return None

        xs = np.array([p[0] for p in points], dtype=float)
        ys = np.array([p[1] for p in points], dtype=float)

        # Убрать дубликаты полностью совпадающих точек (X и Y одинаковы) —
        # они не добавляют информации, только искусственно "утяжеляют" точку
        unique = list({(round(x, 6), round(y, 6)) for x, y in zip(xs, ys)})
        xs = np.array([u[0] for u in unique])
        ys = np.array([u[1] for u in unique])

        n = len(xs)
        if n < 2:
            return None

        x_min, x_max = float(xs.min()), float(xs.max())
        if abs(x_max - x_min) < 1e-9:
            # Все точки на одном и том же значении параметра — регрессию строить
            # не на чем (параметр в этих экспериментах не варьировали).
            return None

        degree = min(n - 1, 2)  # не выше квадратичной, чтобы не переобучаться

        coeffs = np.polyfit(xs, ys, degree)
        y_pred = np.polyval(coeffs, xs)

        ss_res = float(np.sum((ys - y_pred) ** 2))
        ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0

        is_exact_fit = (degree == n - 1)

        return {
            'coeffs': coeffs.tolist(),
            'degree': degree,
            'r2': round(r2, 4),
            'n_points': n,
            'x_range': (float(xs.min()), float(xs.max())),
            'is_exact_fit': is_exact_fit,
        }

    def fit_all(self, min_points: int = 2) -> Dict[str, Dict]:
        """
        Построить регрессионные модели для всех групп данных, где точек
        достаточно (по умолчанию — хотя бы 2, для содержательной модели
        рекомендуется 3+).

        Returns:
            dict: ключ группы -> результат fit (или None, если точек мало)
        """
        datasets = self.build_datasets()
        self.models = {}

        for key, points in datasets.items():
            if len(points) < min_points:
                continue
            model = self._fit_polynomial(points)
            if model:
                self.models[key] = model

        return self.models

    def predict(self, key: str, x: float) -> Optional[float]:
        """Предсказать результат по значению параметра для конкретной модели."""
        model = self.models.get(key)
        if not model:
            return None

        coeffs = model['coeffs']
        return float(sum(c * x ** (len(coeffs) - 1 - i) for i, c in enumerate(coeffs)))

    def format_equation(self, key: str) -> str:
        """Красиво отформатировать уравнение регрессии."""
        model = self.models.get(key)
        if not model:
            return "модель не построена"

        coeffs = model['coeffs']
        degree = model['degree']

        terms = []
        for i, c in enumerate(coeffs):
            power = degree - i
            c_rounded = round(c, 5)
            if power == 0:
                terms.append(f"{c_rounded}")
            elif power == 1:
                terms.append(f"{c_rounded}*x")
            else:
                terms.append(f"{c_rounded}*x^{power}")

        return "y = " + " + ".join(terms)

    def print_report(self):
        """Вывести отчёт по всем построенным моделям."""
        if not self.models:
            print("Нет ни одной модели — недостаточно данных с числовыми параметрами и результатами.")
            return

        print(f"\n{'=' * 80}")
        print(f"ОТЧЁТ ПО РЕГРЕССИОННЫМ МОДЕЛЯМ ({len(self.models)} шт.)")
        print(f"{'=' * 80}\n")

        for key, model in self.models.items():
            print(f"{key}")
            print(f"   Уравнение: {self.format_equation(key)}")
            print(f"   R^2 = {model['r2']}  (точек: {model['n_points']}, диапазон X: {model['x_range']})")
            if model['is_exact_fit']:
                print(f"    Точная подгонка (число коэффициентов = числу точек) — "
                      f"R^2=1.0 не означает высокое качество модели, нужно больше данных для проверки")
            print()


    # =========================================================
    #  Двумерная регрессия: дистанция + температура -> результат
    #  (то, что ТЗ буквально называет predict(distance, temperature))
    # =========================================================

    def build_datasets_multivariate(self) -> Dict[str, List[Tuple[float, float, float]]]:
        """
        Собрать наборы (distance_mm, temperature_c, y) для регрессии.
        Группировка — по методу и материалу покрытия целиком, без
        разбивки по одному параметру, как в build_datasets.
        """
        regimes = self.db.get_all_regimes()
        datasets: Dict[str, List[Tuple[float, float, float]]] = {}

        for regime in regimes:
            if not self.is_regression_regime(regime):
                continue
            distance = regime.get('distance_mm')
            temperature = regime.get('temperature_c')
            if distance is None or temperature is None:
                continue

            method = regime.get('method') or 'не указан'
            material = regime.get('coating_material') or 'не указан'

            for result_field, result_label in self.RESULT_FIELDS.items():
                y_raw = regime.get(result_field)
                if y_raw is None or y_raw == '':
                    continue
                y_value = y_raw if result_field == 'porosity_percent' else self._parse_numeric(y_raw)
                if y_value is None:
                    continue

                key = f"{method} | {material} -> {result_label}"
                datasets.setdefault(key, []).append((float(distance), float(temperature), float(y_value)))

        return datasets

    def _fit_multilinear(self, points: List[Tuple[float, float, float]]) -> Optional[Dict]:
        """
        y = a*distance + b*temperature + c, метод наименьших квадратов.
        Квадратичную модель по двум переменным сознательно не делаем —
        на типично малом числе точек из литературы она почти гарантированно
        переобучится и станет неинтерпретируемой.
        """
        if not NUMPY_AVAILABLE:
            print("numpy не установлен — регрессия недоступна (pip install numpy)")
            return None

        unique = list({p for p in points})
        if len(unique) < 3:
            return None

        distances = np.array([p[0] for p in unique])
        temperatures = np.array([p[1] for p in unique])
        ys = np.array([p[2] for p in unique])

        if (distances.max() - distances.min() < 1e-9) or (temperatures.max() - temperatures.min() < 1e-9):
            return None

        A = np.column_stack([distances, temperatures, np.ones(len(unique))])
        coeffs, _, _, _ = np.linalg.lstsq(A, ys, rcond=None)
        y_pred = A @ coeffs

        ss_res = float(np.sum((ys - y_pred) ** 2))
        ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0

        return {
            'coeffs': coeffs.tolist(),
            'r2': round(r2, 4),
            'n_points': len(unique),
            'distance_range': (float(distances.min()), float(distances.max())),
            'temperature_range': (float(temperatures.min()), float(temperatures.max())),
            'is_exact_fit': len(unique) == 3,
        }

    def fit_all_multivariate(self, min_points: int = 3) -> Dict[str, Dict]:
        """Построить двумерные модели для всех групп, где точек достаточно."""
        datasets = self.build_datasets_multivariate()
        self.multivariate_models = {}

        for key, points in datasets.items():
            if len(points) < min_points:
                continue
            model = self._fit_multilinear(points)
            if model:
                self.multivariate_models[key] = model

        return self.multivariate_models

    def predict_multivariate(self, key: str, distance: float, temperature: float) -> Optional[float]:
        """Предсказать результат по дистанции и температуре."""
        model = self.multivariate_models.get(key)
        if not model:
            return None
        a, b, c = model['coeffs']
        return float(a * distance + b * temperature + c)

    def print_report_multivariate(self):
        """Отчёт по двумерным моделям."""
        if not self.multivariate_models:
            print("Нет ни одной двумерной модели — недостаточно записей, где известны и дистанция, и температура, и результат.")
            return

        print(f"\n{'=' * 80}")
        print(f"ДВУМЕРНЫЕ МОДЕЛИ (дистанция + температура) — {len(self.multivariate_models)} шт.")
        print(f"{'=' * 80}\n")

        for key, model in self.multivariate_models.items():
            a, b, c = model['coeffs']
            print(f"{key}")
            print(f"   y = {round(a, 5)}*distance + {round(b, 5)}*temperature + {round(c, 5)}")
            print(f"   R^2 = {model['r2']}  (точек: {model['n_points']})")
            print(f"   диапазон дистанции: {model['distance_range']}, температуры: {model['temperature_range']}")
            if model['is_exact_fit']:
                print(f"    Точная подгонка (3 точки на 3 коэффициента) — R^2=1.0 не означает надёжность")
            print()


    # =========================================================
    #  Квадратичная двумерная регрессия (для немонотонных зависимостей,
    #  например пористость от дистанции/температуры). ОСТОРОЖНО: на малых
    #  выборках (меньше ~15-20 точек) риск переобучения высокий — модель
    #  всегда возвращает явный флаг 'overfitting_risk' вместе с R^2.
    # =========================================================

    def _fit_quadratic_multilinear(self, points: List[Tuple[float, float, float]]) -> Optional[Dict]:
        """
        y = a*d^2 + b*t^2 + c*d*t + e*d + f*t + g, метод наименьших квадратов.
        6 коэффициентов -> нужно минимум 7 точек, чтобы вообще посчитать
        R^2 не на "точной подгонке", но по-хорошему нужно заметно больше.
        """
        if not NUMPY_AVAILABLE:
            print("numpy не установлен — регрессия недоступна (pip install numpy)")
            return None

        unique = list({p for p in points})
        n = len(unique)
        if n < 7:
            return None  # меньше точек, чем коэффициентов + 1 -> даже не пробуем

        distances = np.array([p[0] for p in unique])
        temperatures = np.array([p[1] for p in unique])
        ys = np.array([p[2] for p in unique])

        if (distances.max() - distances.min() < 1e-9) or (temperatures.max() - temperatures.min() < 1e-9):
            return None

        A = np.column_stack([
            distances ** 2,
            temperatures ** 2,
            distances * temperatures,
            distances,
            temperatures,
            np.ones(n),
        ])
        coeffs, _, _, _ = np.linalg.lstsq(A, ys, rcond=None)
        y_pred = A @ coeffs

        ss_res = float(np.sum((ys - y_pred) ** 2))
        ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0

        degrees_of_freedom = n - 6  # 6 коэффициентов модели
        # Риск переобучения считаем высоким, если степеней свободы меньше 5 —
        # т.е. точек едва хватает, чтобы модель вообще что-то "не подогнала под 0 ошибку"
        overfitting_risk = degrees_of_freedom < 5

        return {
            'coeffs': coeffs.tolist(),  # [a, b, c, e, f, g] для d^2, t^2, d*t, d, t, const
            'r2': round(r2, 4),
            'n_points': n,
            'degrees_of_freedom': degrees_of_freedom,
            'distance_range': (float(distances.min()), float(distances.max())),
            'temperature_range': (float(temperatures.min()), float(temperatures.max())),
            'is_exact_fit': n == 6,
            'overfitting_risk': overfitting_risk,
        }

    def fit_all_quadratic_multivariate(self, min_points: int = 7) -> Dict[str, Dict]:
        """Построить квадратичные двумерные модели для всех групп, где точек достаточно."""
        datasets = self.build_datasets_multivariate()
        self.quadratic_models: Dict[str, Dict] = {}

        for key, points in datasets.items():
            if len(points) < min_points:
                continue
            model = self._fit_quadratic_multilinear(points)
            if model:
                self.quadratic_models[key] = model

        return self.quadratic_models

    def print_report_quadratic(self):
        """Отчёт по квадратичным моделям — с явным предупреждением о риске переобучения."""
        if not getattr(self, 'quadratic_models', None):
            print("Нет ни одной квадратичной модели — недостаточно точек (нужно минимум 7 на группу).")
            return

        print(f"\n{'=' * 80}")
        print(f"КВАДРАТИЧНЫЕ ДВУМЕРНЫЕ МОДЕЛИ — {len(self.quadratic_models)} шт.")
        print(f"{'=' * 80}\n")

        for key, model in self.quadratic_models.items():
            a, b, c, e, f, g = model['coeffs']
            print(f"{key}")
            print(f"   y = {round(a,6)}*d^2 + {round(b,6)}*t^2 + {round(c,6)}*d*t + {round(e,4)}*d + {round(f,4)}*t + {round(g,3)}")
            print(f"   R^2 = {model['r2']}  (точек: {model['n_points']}, степеней свободы: {model['degrees_of_freedom']})")
            if model['overfitting_risk']:
                print(f"    ВЫСОКИЙ РИСК ПЕРЕОБУЧЕНИЯ: точек едва хватает на 6 коэффициентов модели. "
                      f"Высокий R^2 здесь не означает, что модель поймала реальную закономерность — "
                      f"проверить можно только на дополнительных данных, которых пока нет.")
            print()