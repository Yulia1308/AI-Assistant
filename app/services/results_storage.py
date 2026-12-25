"""
Сохранение результатов расчёта в базу данных.

Задача 2 (тепловое поле): температура по контуру лопатки (TFout.csv) и координаты
профиля лопатки (Profout.csv) переносятся из CSV-файлов папки расчёта в таблицы
contour_temperature и profile_points. Повторный вызов для того же расчёта заменяет
ранее сохранённые строки, поэтому дублей не возникает.
"""
import logging
import os

import numpy as np
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..models.base import Base
from ..models.simulation import ContourTemperature, ProfilePoint

logger = logging.getLogger(__name__)


def _load_csv(path: str, min_columns: int):
    """Читает числовой CSV (разделитель - пробел). Возвращает массив строк или None."""
    if not os.path.exists(path):
        return None
    data = np.loadtxt(path, ndmin=2)
    if data.size == 0 or data.shape[1] < min_columns:
        return None
    return data


def save_task2_results(session: Session, sim_id: int, sim_dir: str) -> dict:
    """
    Записывает в БД результаты задачи 2 из папки расчёта sim_dir.

    TFout.csv: x, температура на спинке, температура на корытце.
    Profout.csv: x, y спинки, y корытца (исходный профиль) и те же три величины
    для смещённого контура.
    Возвращает число сохранённых строк: {"contour": n, "profile": m}.
    """
    contour = _load_csv(os.path.join(sim_dir, "TFout.csv"), 3)
    profile = _load_csv(os.path.join(sim_dir, "Profout.csv"), 6)
    if contour is None and profile is None:
        return {"contour": 0, "profile": 0}

    # в уже существующих базах новых таблиц ещё нет: создаём при первом сохранении
    Base.metadata.create_all(
        session.connection(),
        tables=[ContourTemperature.__table__, ProfilePoint.__table__],
    )

    if contour is not None:
        session.execute(delete(ContourTemperature).where(ContourTemperature.simulation_id == sim_id))
        session.add_all([
            ContourTemperature(
                simulation_id=sim_id, point_index=i,
                x=float(row[0]), t_spinka=float(row[1]), t_korytse=float(row[2]),
            )
            for i, row in enumerate(contour)
        ])

    if profile is not None:
        session.execute(delete(ProfilePoint).where(ProfilePoint.simulation_id == sim_id))
        session.add_all([
            ProfilePoint(
                simulation_id=sim_id, point_index=i,
                x=float(row[0]), y_spinka=float(row[1]), y_korytse=float(row[2]),
                x_shifted=float(row[3]), y_spinka_shifted=float(row[4]), y_korytse_shifted=float(row[5]),
            )
            for i, row in enumerate(profile)
        ])

    session.commit()
    saved = {
        "contour": 0 if contour is None else len(contour),
        "profile": 0 if profile is None else len(profile),
    }
    logger.info(f"Результаты задачи 2 сохранены в БД (расчёт {sim_id}): {saved}")
    return saved
