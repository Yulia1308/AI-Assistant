#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
regime_optimizer.py

Подбор рекомендованного технологического режима на основе регрессионных
моделей из regime_regression.py — аналог агента оптимизации параметров
процесса в ПИА, но для одномерной задачи (один варьируемый параметр,
квадратичная или линейная модель).

Поддерживает два сценария:
1. Найти оптимальное значение параметра, минимизирующее (или
   максимизирующее) результат — например, минимальную пористость.
2. Найти диапазон значений параметра, при котором результат укладывается
   в заданное инженером ограничение (например, "пористость не выше 2%").
"""

from typing import Dict, Optional


class RegimeOptimizer:
    """
    Обёртка над построенными моделями RegimeRegression: находит
    оптимальное значение параметра или диапазон, удовлетворяющий
    ограничению инженера.
    """

    def __init__(self, regression):
        """
        Args:
            regression: экземпляр RegimeRegression с уже построенными
                        моделями (после вызова fit_all())
        """
        self.regression = regression

    def find_optimal(self, key: str, minimize: bool = True) -> Optional[Dict]:
        """
        Найти значение параметра, дающее наилучший (минимальный или
        максимальный) результат по модели.

        Args:
            key: ключ модели (как в RegimeRegression.models)
            minimize: True — искать минимум результата (например, минимальную
                       пористость), False — искать максимум

        Returns:
            dict с оптимальным X, предсказанным Y, и флагом "в пределах
            наблюдавшегося диапазона данных" или None, если модели нет
        """
        model = self.regression.models.get(key)
        if not model:
            return None

        coeffs = model['coeffs']
        degree = model['degree']
        x_min_obs, x_max_obs = model['x_range']

        if degree == 2:
            a, b, c = coeffs
            if abs(a) < 1e-12:
                return None

            x_vertex = -b / (2 * a)
            y_vertex = self.regression.predict(key, x_vertex)

            # a > 0 -> парабола ветвями вверх -> вершина = минимум
            # a < 0 -> парабола ветвями вниз -> вершина = максимум
            vertex_is_min = a > 0

            if minimize == vertex_is_min:
                x_opt, y_opt = x_vertex, y_vertex
            else:
                # Нужный экстремум — не в вершине, а на границе наблюдавшегося диапазона
                y_at_min = self.regression.predict(key, x_min_obs)
                y_at_max = self.regression.predict(key, x_max_obs)
                if minimize:
                    x_opt, y_opt = (x_min_obs, y_at_min) if y_at_min < y_at_max else (x_max_obs, y_at_max)
                else:
                    x_opt, y_opt = (x_min_obs, y_at_min) if y_at_min > y_at_max else (x_max_obs, y_at_max)

        elif degree == 1:
            a, _ = coeffs
            y_at_min = self.regression.predict(key, x_min_obs)
            y_at_max = self.regression.predict(key, x_max_obs)
            if minimize:
                x_opt, y_opt = (x_min_obs, y_at_min) if y_at_min < y_at_max else (x_max_obs, y_at_max)
            else:
                x_opt, y_opt = (x_min_obs, y_at_min) if y_at_min > y_at_max else (x_max_obs, y_at_max)
        else:
            return None

        in_range = x_min_obs <= x_opt <= x_max_obs

        return {
            'x_opt': round(x_opt, 3),
            'y_opt': round(y_opt, 3),
            'in_observed_range': in_range,
            'observed_range': (x_min_obs, x_max_obs),
        }

    def recommend_for_constraint(self, key: str, max_result: float) -> Optional[Dict]:
        """
        Найти диапазон значений параметра, при котором результат модели
        не превышает max_result (актуально для показателей, где "меньше
        значит лучше", например пористость).

        Args:
            key: ключ модели
            max_result: максимально допустимое значение результата

        Returns:
            dict с диапазоном допустимых X, или флагом невыполнимости
        """
        model = self.regression.models.get(key)
        if not model:
            return None

        coeffs = model['coeffs']
        degree = model['degree']
        x_min_obs, x_max_obs = model['x_range']

        if degree == 2:
            a, b, c = coeffs
            c_shifted = c - max_result
            discriminant = b ** 2 - 4 * a * c_shifted

            if a <= 0:
                # Парабола ветвями вниз: допустимая область состоит из двух краёв
                # (по обе стороны от максимума). Ищем её в пределах наблюдавшихся
                # данных: самый широкий непрерывный участок, где прогноз не выше ограничения.
                return self._constraint_on_observed_range(key, max_result, x_min_obs, x_max_obs)

            if discriminant < 0:
                # Уравнение не имеет корней — парабола либо всегда выше, либо
                # всегда ниже ограничения на всей числовой прямой
                x_vertex = -b / (2 * a)
                y_vertex = self.regression.predict(key, x_vertex)
                if y_vertex > max_result:
                    return {
                        'feasible': False,
                        'reason': f'Даже при оптимальном значении параметра ({x_vertex:.2f}) '
                                  f'результат ({y_vertex:.2f}) превышает ограничение ({max_result}). '
                                  f'Ограничение недостижимо в рамках этой модели.'
                    }
                else:
                    return {
                        'feasible': True,
                        'x_range': (x_min_obs, x_max_obs),
                        'note': 'Ограничение выполняется на всём наблюдавшемся диапазоне параметра'
                    }

            sqrt_d = discriminant ** 0.5
            root1 = (-b - sqrt_d) / (2 * a)
            root2 = (-b + sqrt_d) / (2 * a)
            lo, hi = min(root1, root2), max(root1, root2)

            in_observed_range = not (hi < x_min_obs or lo > x_max_obs)

            return {
                'feasible': True,
                'x_range': (round(lo, 3), round(hi, 3)),
                'observed_range': (x_min_obs, x_max_obs),
                'fully_in_observed_range': (lo >= x_min_obs and hi <= x_max_obs),
                'overlaps_observed_range': in_observed_range,
            }

        elif degree == 1:
            a, b = coeffs
            if abs(a) < 1e-12:
                return {'feasible': None, 'note': 'Параметр не влияет на результат в этой модели'}

            # a*x + b <= max_result  =>  x <= (max_result - b)/a  (если a>0)
            x_bound = (max_result - b) / a
            if a > 0:
                lo, hi = x_min_obs, x_bound
            else:
                lo, hi = x_bound, x_max_obs

            return {
                'feasible': True,
                'x_range': (round(lo, 3), round(hi, 3)),
                'observed_range': (x_min_obs, x_max_obs),
                'fully_in_observed_range': (lo >= x_min_obs and hi <= x_max_obs),
            }

        return None

    def _constraint_on_observed_range(self, key: str, max_result: float,
                                      x_min: float, x_max: float, steps: int = 2000) -> Dict:
        """Участок наблюдавшегося диапазона, где прогноз <= max_result (самый широкий)."""
        xs = [x_min + (x_max - x_min) * i / steps for i in range(steps + 1)]
        ok = [self.regression.predict(key, x) <= max_result for x in xs]
        best, start = None, None
        for i, flag in enumerate(ok + [False]):
            if flag and start is None:
                start = i
            elif not flag and start is not None:
                if best is None or (i - 1 - start) > (best[1] - best[0]):
                    best = (start, i - 1)
                start = None
        if best is None:
            y_best = min(self.regression.predict(key, x) for x in xs)
            return {
                'feasible': False,
                'reason': (f'В наблюдавшемся диапазоне параметра [{x_min}, {x_max}] минимум прогноза '
                           f'({y_best:.2f}) превышает ограничение ({max_result}). '
                           f'Ограничение недостижимо в пределах имеющихся данных.'),
            }
        lo, hi = xs[best[0]], xs[best[1]]
        result = {
            'feasible': True,
            'x_range': (round(lo, 2), round(hi, 2)),
            'observed_range': (x_min, x_max),
            'fully_in_observed_range': True,
        }
        if not (lo <= x_min and hi >= x_max):
            result['note'] = ('Модель имеет максимум внутри диапазона данных, поэтому подходящий '
                              'участок найден у края наблюдавшегося диапазона')
        return result

    def print_recommendation(self, key: str, max_result: float, result_label: str = "результат", unit: str = ""):
        """Вывести рекомендацию инженеру в читаемом виде."""
        optimal = self.find_optimal(key, minimize=True)
        constraint = self.recommend_for_constraint(key, max_result)

        print(f"\n{'=' * 80}")
        print(f"РЕКОМЕНДАЦИЯ ПО РЕЖИМУ")
        print(f"Модель: {key}")
        print(f"Требование инженера: {result_label} не более {max_result}{unit}")
        print(f"{'=' * 80}\n")

        if optimal:
            flag = "" if optimal['in_observed_range'] else "  ЭКСТРАПОЛЯЦИЯ (за пределами наблюдавшихся данных)"
            print(f"Оптимальное значение параметра (минимум {result_label}):")
            print(f"   X = {optimal['x_opt']}  ->  {result_label} = {optimal['y_opt']}{unit}{flag}")
            print(f"   Наблюдавшийся диапазон данных: {optimal['observed_range']}\n")

        if constraint and constraint.get('feasible') is True and 'x_range' in constraint:
            lo, hi = constraint['x_range']
            extra_flag = "" if constraint.get('fully_in_observed_range') else "  частично или полностью за пределами наблюдавшихся данных"
            print(f"Допустимый диапазон параметра для выполнения требования:")
            print(f"   [{lo}, {hi}]{extra_flag}")
        elif constraint and constraint.get('feasible') is False:
            print(f"Требование недостижимо: {constraint['reason']}")
        elif constraint:
            print(f"{constraint.get('note', 'Не удалось построить рекомендацию')}")

        print()


    # =========================================================
    #  Двумерный подбор: дистанция + температура (задача 8 по ТЗ)
    # =========================================================

    def _build_grid(self, model, grid_points=25):
        """Сетка (distance, temperature) в пределах наблюдавшихся данных."""
        d_min, d_max = model['distance_range']
        t_min, t_max = model['temperature_range']

        import numpy as np
        distances = np.linspace(d_min, d_max, grid_points)
        temperatures = np.linspace(t_min, t_max, grid_points)

        a, b, c = model['coeffs']
        grid = []
        for d in distances:
            for t in temperatures:
                y = a * d + b * t + c
                grid.append((float(d), float(t), float(y)))
        return grid

    def find_optimal_multivariate(self, key: str, minimize: bool = True, grid_points: int = 25) -> Optional[Dict]:
        """
        Найти комбинацию (дистанция, температура), дающую наилучший
        (минимальный или максимальный) прогноз результата — двумерный
        аналог find_optimal, перебором по сетке.
        """
        model = self.regression.multivariate_models.get(key)
        if not model:
            return None

        grid = self._build_grid(model, grid_points)
        best = min(grid, key=lambda p: p[2]) if minimize else max(grid, key=lambda p: p[2])

        return {
            'distance': round(best[0], 2),
            'temperature': round(best[1], 2),
            'y_opt': round(best[2], 3),
            'distance_range': model['distance_range'],
            'temperature_range': model['temperature_range'],
        }

    def recommend_for_constraint_multivariate(self, key: str, max_result: float, grid_points: int = 40) -> Optional[Dict]:
        """
        Найти комбинацию (дистанция, температура), при которой прогноз
        результата не превышает max_result и максимально близок к нему.
        """
        model = self.regression.multivariate_models.get(key)
        if not model:
            return None

        grid = self._build_grid(model, grid_points)
        feasible = [p for p in grid if p[2] <= max_result]

        if not feasible:
            y_best = min(grid, key=lambda p: p[2])
            return {
                'feasible': False,
                'reason': (
                    f'Даже при наилучшей комбинации из наблюдавшегося диапазона '
                    f'(дистанция {y_best[0]:.1f}, температура {y_best[1]:.1f}) '
                    f'прогноз ({y_best[2]:.2f}) превышает ограничение ({max_result}). '
                    f'Ограничение недостижимо в пределах имеющихся данных.'
                ),
            }

        best = max(feasible, key=lambda p: p[2])

        return {
            'feasible': True,
            'distance': round(best[0], 2),
            'temperature': round(best[1], 2),
            'y_opt': round(best[2], 3),
            'distance_range': model['distance_range'],
            'temperature_range': model['temperature_range'],
        }

    def find_similar_real_regime(self, method: str, material: str, distance: float, temperature: float) -> Optional[Dict]:
        """Найти в базе реальный режим того же метода/материала с ближайшими дистанцией и температурой."""
        regimes = self.regression.db.get_all_regimes()
        candidates = [
            r for r in regimes
            if (r.get('method') or '') == method
            and (r.get('coating_material') or '') == material
            and r.get('distance_mm') is not None
            and r.get('temperature_c') is not None
        ]
        if not candidates:
            return None

        def dist(r):
            return (r['distance_mm'] - distance) ** 2 + (r['temperature_c'] - temperature) ** 2

        return min(candidates, key=dist)

    def print_recommendation_multivariate(self, key: str, max_result: float, result_label: str = "результат", unit: str = ""):
        """Вывести двумерную рекомендацию инженеру в читаемом виде, с похожим реальным режимом."""
        method, material = key.split(' | ')[0], key.split(' | ')[1].split(' -> ')[0]

        print(f"\n{'=' * 80}")
        print(f"РЕКОМЕНДАЦИЯ ПО РЕЖИМУ (дистанция + температура)")
        print(f"Модель: {key}")
        print(f"Требование инженера: {result_label} не более {max_result}{unit}")
        print(f"{'=' * 80}\n")

        constraint = self.recommend_for_constraint_multivariate(key, max_result)
        if not constraint:
            print("Модель не построена — недостаточно данных.")
            return

        if not constraint['feasible']:
            print(f"Требование недостижимо: {constraint['reason']}")
            return

        print(f"Рекомендованный режим:")
        print(f"   дистанция = {constraint['distance']} мм, температура = {constraint['temperature']} °C")
        print(f"   прогноз модели: {result_label} = {constraint['y_opt']}{unit}")
        print(f"   наблюдавшийся диапазон: дистанция {constraint['distance_range']}, температура {constraint['temperature_range']}")

        similar = self.find_similar_real_regime(method, material, constraint['distance'], constraint['temperature'])
        if similar:
            print(f"\nПохожий реальный режим из статьи (для сравнения, не предсказание):")
            print(f"   дистанция = {similar['distance_mm']} мм, температура = {similar['temperature_c']} °C")
            print(f"   реальная {result_label} = {similar.get('porosity_percent') if 'пористость' in result_label else similar.get('hardness')}{unit}")
        print()