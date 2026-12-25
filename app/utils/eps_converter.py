import os
import logging
from pathlib import Path
from PIL import Image
import glob
import re
import shutil


logger = logging.getLogger(__name__)


def natural_key(path: str):
    """
    Естественная сортировка файлов.

    Например:
    temp_1.eps
    temp_2.eps
    temp_10.eps

    вместо:
    temp_1.eps
    temp_10.eps
    temp_2.eps
    """

    name = os.path.basename(path)
    base = name.rsplit('.', 1)[0]

    nums = re.findall(r'\d+', base)
    prefix = re.sub(r'\d+', '', base)

    return (
        prefix,
        int(nums[-1]) if nums else -1
    )


class EPSConverter:
    """Конвертер EPS файлов в PNG с кэшированием"""

    def __init__(self, sim_dir: str):

        self.sim_dir = Path(sim_dir)

        # Папка с EPS
        self.plots_dir = self.sim_dir / "plots"

        # Папка с PNG
        self.png_dir = self.sim_dir / "plots_png"

        # Создаём папку для PNG
        self.png_dir.mkdir(
            exist_ok=True
        )


    def get_available_plots(self) -> list:
        """
        Возвращает список всех найденных EPS файлов.

        Ищет EPS:
        1. непосредственно в папке симуляции
        2. в папке plots
        """

        eps_files = []

        # EPS непосредственно в папке симуляции
        eps_files.extend(
            glob.glob(
                str(self.sim_dir / "*.eps")
            )
        )

        # EPS в папке plots
        if self.plots_dir.exists():

            eps_files.extend(
                glob.glob(
                    str(self.plots_dir / "*.eps")
                )
            )

        # Убираем дубликаты
        eps_files = sorted(
            set(eps_files),
            key=natural_key
        )

        logger.info(
            f"Найдено EPS файлов: {len(eps_files)}"
        )

        for f in eps_files:
            logger.info(
                f"  - {os.path.basename(f)}"
            )

        return eps_files


    def get_conversion_status(self) -> dict:
        """
        Возвращает статус конвертации.

        PNG считается готовым только если:
        - он существует
        - он не старее EPS
        """

        eps_files = self.get_available_plots()

        if not eps_files:

            logger.info(
                "get_conversion_status: нет EPS файлов"
            )

            return {
                "total": 0,
                "converted": 0,
                "pending": 0,
                "percent": 0
            }

        converted_count = 0

        for eps_path in eps_files:

            eps_filename = os.path.basename(
                eps_path
            )

            png_filename = eps_filename.replace(
                ".eps",
                ".png"
            )

            png_path = self.png_dir / png_filename

            # PNG отсутствует
            if not png_path.exists():

                logger.debug(
                    f"PNG отсутствует: {png_path}"
                )

                continue

            # Время изменения EPS
            eps_mtime = os.path.getmtime(
                eps_path
            )

            # Время изменения PNG
            png_mtime = os.path.getmtime(
                png_path
            )

            # PNG актуальный
            if png_mtime >= eps_mtime:

                converted_count += 1

                logger.debug(
                    f"PNG актуален: {png_path.name}"
                )

            else:

                logger.debug(
                    f"PNG устарел: {png_path.name}"
                )

        result = {
            "total": len(eps_files),
            "converted": converted_count,
            "pending": len(eps_files) - converted_count,
            "percent": (
                int(
                    (converted_count / len(eps_files)) * 100
                )
                if eps_files
                else 0
            )
        }

        logger.info(
            f"Статус конвертации: {result}"
        )

        return result


    def convert_eps_to_png(
        self,
        eps_path: str,
        force: bool = False
    ) -> str | None:
        """
        Конвертирует EPS в PNG.

        Если PNG уже существует и новее EPS,
        повторная конвертация не выполняется.

        force=True принудительно переконвертирует файл.
        """

        eps_filename = os.path.basename(
            eps_path
        )

        png_filename = eps_filename.replace(
            ".eps",
            ".png"
        )

        png_path = self.png_dir / png_filename

        try:

            # -------------------------------------------------
            # Проверяем существующий PNG
            # -------------------------------------------------

            if not force and png_path.exists():

                eps_mtime = os.path.getmtime(
                    eps_path
                )

                png_mtime = os.path.getmtime(
                    png_path
                )

                # PNG актуален
                if png_mtime >= eps_mtime:

                    logger.debug(
                        f"PNG актуален: {png_path.name}"
                    )

                    return str(png_path)

                # EPS новее PNG
                logger.info(
                    f"EPS новее PNG, "
                    f"переконвертируем: {eps_filename}"
                )


            # -------------------------------------------------
            # Начинаем конвертацию
            # -------------------------------------------------

            logger.info(
                f"Конвертация: {eps_filename}"
            )


            # Открываем EPS через Pillow
            img = Image.open(
                eps_path
            )

            # Полностью загружаем изображение
            img.load()


            # -------------------------------------------------
            # Удаляем старый PNG
            # -------------------------------------------------

            if png_path.exists():

                try:

                    png_path.unlink()

                except Exception as e:

                    logger.warning(
                        f"Не удалось удалить "
                        f"старый PNG {png_path}: {e}"
                    )


            # -------------------------------------------------
            # Сохраняем PNG
            # -------------------------------------------------

            img.save(
                str(png_path),
                "PNG",
                dpi=(100, 100)
            )


            logger.info(
                f"  -> сохранён: {png_path}"
            )

            return str(png_path)


        except Exception as e:

            logger.error(
                f"Ошибка конвертации "
                f"{eps_path}: {e}",
                exc_info=True
            )

            return None


    def convert_all_plots(
        self,
        force: bool = False,
        progress_callback=None
    ) -> dict:
        """
        Конвертирует все найденные EPS файлы.

        Возвращает словарь с результатами.
        """

        eps_files = self.get_available_plots()

        # Нет EPS
        if not eps_files:

            return {
                "success": False,
                "message": "EPS файлы не найдены",
                "plots": [],
                "failed": [],
                "progress": {
                    "total": 0,
                    "converted": 0,
                    "percent": 100
                }
            }


        converted = []
        failed = []

        total = len(eps_files)


        # -------------------------------------------------
        # Обрабатываем каждый EPS
        # -------------------------------------------------

        for i, eps_path in enumerate(
            eps_files,
            1
        ):

            png_path = self.convert_eps_to_png(
                eps_path,
                force
            )


            # Конвертация успешна
            if png_path:

                converted.append(
                    {
                        "eps": eps_path,
                        "png": png_path,
                        "name": self._get_plot_name(
                            eps_path
                        )
                    }
                )

            # Ошибка
            else:

                failed.append(
                    eps_path
                )


            # Callback прогресса
            if progress_callback:

                progress_callback(
                    i,
                    total,
                    len(converted),
                    len(failed)
                )


        logger.info(
            f"Конвертировано "
            f"{len(converted)} из "
            f"{len(eps_files)} графиков"
        )


        return {
            "success": len(converted) > 0,

            "message": (
                f"Конвертировано "
                f"{len(converted)} из "
                f"{len(eps_files)} графиков"
            ),

            "plots": converted,

            "failed": failed,

            "progress": {
                "total": total,
                "converted": len(converted),
                "percent": (
                    int(
                        (len(converted) / total) * 100
                    )
                    if total > 0
                    else 100
                )
            }
        }


    def _get_plot_name(
        self,
        filepath: str
    ) -> str:
        """
        Извлекает человеко-читаемое имя
        из имени EPS файла.
        """

        basename = (
            os.path.basename(filepath)
            .replace(".eps", "")
        )


        name_map = {
            "01_Сетка":                "Сетка",
            "02_Функция_тока":         "Функция ψ",
            "03_Поле_скорости":        "Поле скорости",
            "04_Давление_заливка":     "Давление (p)",
            "05_Давление_изолинии":    "Давление (изолинии)",
            "06_Температура_заливка":  "Температура",
            "07_Температура_контур":   "Температура (контур)",
            }


        # Есть готовое название
        if basename in name_map:

            return name_map[
                basename
            ]


        # plot_1, plot_2...
        if basename.startswith("plot_"):

            num = basename.replace(
                "plot_",
                ""
            )

            if num.isdigit():

                return f"График {num}"

            return (
                basename
                .replace("_", " ")
                .title()
            )


        # temp_0, temp_1...
        if basename.startswith("temp_"):

            num = basename.replace(
                "temp_",
                ""
            )

            if num.isdigit():

                return (
                    f"Температурное поле "
                    f"(кадр {num})"
                )

            return (
                basename
                .replace("_", " ")
                .title()
            )


        # sig...
        if basename.startswith("sig"):

            return (
                f"Напряжения - {basename}"
            )


        # Обычный файл
        return (
            basename
            .replace("_", " ")
            .title()
        )


    def cleanup_png(self):
        """
        Полностью удаляет папку
        с созданными PNG и создаёт её заново.
        """

        if self.png_dir.exists():

            shutil.rmtree(
                self.png_dir
            )

        self.png_dir.mkdir(
            exist_ok=True
        )

        logger.info(
            "Папка plots_png очищена"
        )