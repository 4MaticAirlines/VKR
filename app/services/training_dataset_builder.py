"""
Сервис формирования обучающего датасета Random Forest (гибридный режим).

Назначение модуля
-----------------
Готовит данные для обучения модели, объединяя два источника:

1. Реальная статистика несдавших из таблицы ``failure_counts`` — числа,
   которые кафедра ввела вручную или загрузила ведомостью. Из них для
   каждой дисциплины считаются фактические доли провала по каждой
   попытке (p1, p2, p3) с учётом номера попытки.

2. Шаблон дисциплин ``disciplines_template.xlsx`` — экспертные оценки
   сложности и плановые вероятности провала, а также число студентов.
   Используется как «добивка» там, где реальных данных по дисциплине
   ещё нет или их слишком мало.

Гибридная логика
----------------
Для каждой дисциплины:
- если по ней есть достаточная реальная статистика — берутся
  фактические доли провала по попыткам;
- если данных мало или нет — берутся плановые значения из шаблона.
Поле «провал k-й попытки» для каждой дисциплины пересчитывается в
безусловные доли (доля от исходного числа студентов), а затем
:mod:`scripts.generate_history` превращает их в строки ``history.csv``,
по одной на каждую попытку. Так модель видит признак ``AttemptNumber`` и
опирается не только на общее число отчисленных, но и на номер попытки.

Важно: модуль НЕ переобучает модель. Он только формирует обучающий
датасет (``history.csv``) и обновлённый шаблон. Переобучение Random
Forest выполняется отдельно (вручную запуском ``scripts/train_model``
или иным способом), как и предусмотрено регламентом проекта.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from sqlalchemy.orm import Session

from app.core.config import BASE_DIR
from app.models.failure_count import FailureCount


TEMPLATE_PATH = BASE_DIR / "data" / "disciplines_template.xlsx"
MERGED_TEMPLATE_PATH = BASE_DIR / "data" / "disciplines_effective.xlsx"
HISTORY_PATH = BASE_DIR / "data" / "history.csv"
GENERATOR_PATH = BASE_DIR / "scripts" / "generate_history.py"

# Минимальное число студентов на попытке, чтобы доверять реальной доле.
_MIN_REAL_STUDENTS = 10


@dataclass
class DisciplineProbabilities:
    """Доли провала по трём попыткам для одной дисциплины."""

    p1: float
    p2: float
    p3: float
    students: int
    source: str  # «реальные данные» / «шаблон» / «гибрид»


def _aggregate_real_counts(db: Session) -> dict[str, dict[int, tuple[int, int]]]:
    """
    Суммирует реальные счётчики несдавших по дисциплине и попытке.

    Возвращает структуру вида::

        {каноническое_название: {попытка: (всего, не_сдали)}}
    """
    aggregated: dict[str, dict[int, tuple[int, int]]] = {}
    for row in db.query(FailureCount).all():
        discipline = row.discipline_canonical
        attempt = int(row.attempt_number)
        bucket = aggregated.setdefault(discipline, {})
        total_prev, failed_prev = bucket.get(attempt, (0, 0))
        bucket[attempt] = (
            total_prev + int(row.total_students),
            failed_prev + int(row.failed_students),
        )
    return aggregated


def _real_probabilities(attempts: dict[int, tuple[int, int]]) -> DisciplineProbabilities | None:
    """
    Считает безусловные доли провала p1, p2, p3 из реальных счётчиков.

    Условные доли (доля несдавших среди пришедших на попытку)
    пересчитываются в безусловные (доля от исходного потока), чтобы
    сохранить требование монотонности p1 ≥ p2 ≥ p3.
    """
    total_1, failed_1 = attempts.get(1, (0, 0))
    if total_1 < _MIN_REAL_STUDENTS:
        return None

    # Условные вероятности по фактическим данным.
    cond_p1 = failed_1 / total_1 if total_1 else 0.0

    total_2, failed_2 = attempts.get(2, (0, 0))
    cond_p2 = (failed_2 / total_2) if total_2 else cond_p1 * 0.7

    total_3, failed_3 = attempts.get(3, (0, 0))
    cond_p3 = (failed_3 / total_3) if total_3 else cond_p2 * 0.6

    # Безусловные доли: p_k = доля исходного потока, дошедшая до провала k.
    p1 = cond_p1
    p2 = p1 * cond_p2
    p3 = p2 * cond_p3

    # Гарантируем монотонность и ненулевые значения.
    p1 = max(0.01, min(0.95, p1))
    p2 = max(0.005, min(p1, p2))
    p3 = max(0.001, min(p2, p3))

    return DisciplineProbabilities(
        p1=round(p1, 3),
        p2=round(p2, 3),
        p3=round(p3, 3),
        students=max(total_1, _MIN_REAL_STUDENTS),
        source="реальные данные",
    )


def build_effective_template(db: Session) -> pd.DataFrame:
    """
    Строит «эффективный» шаблон дисциплин для генератора датасета.

    Берёт базовый шаблон и для каждой дисциплины, по которой есть
    достаточная реальная статистика, заменяет плановые вероятности на
    фактические. Результат сохраняется в
    ``data/disciplines_effective.xlsx`` и возвращается как DataFrame.
    """
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(
            "Не найден шаблон дисциплин disciplines_template.xlsx. "
            "Загрузите его в разделе «Статистика дисциплин»."
        )

    template = pd.read_excel(TEMPLATE_PATH, sheet_name="Дисциплины")
    real_counts = _aggregate_real_counts(db)

    # Сопоставление по нормализованному названию дисциплины.
    from app.services.discipline_normalizer import normalize_key

    real_by_key = {normalize_key(name): attempts for name, attempts in real_counts.items()}

    sources: list[str] = []
    for index, row in template.iterrows():
        name = str(row["Название дисциплины"])
        attempts = real_by_key.get(normalize_key(name))
        probabilities = _real_probabilities(attempts) if attempts else None

        if probabilities is not None:
            template.at[index, "Провал 1-й попытки"] = probabilities.p1
            template.at[index, "Провал 2-й попытки"] = probabilities.p2
            template.at[index, "Провал 3-й попытки (отчисление)"] = probabilities.p3
            template.at[index, "Кол-во студентов"] = max(
                int(row["Кол-во студентов"]), probabilities.students
            )
            sources.append("реальные данные")
        else:
            sources.append("шаблон")

    template["Источник вероятностей"] = sources

    with pd.ExcelWriter(MERGED_TEMPLATE_PATH, engine="openpyxl") as writer:
        template.to_excel(writer, sheet_name="Дисциплины", index=False)

    return template


def build_training_dataset(db: Session) -> dict:
    """
    Формирует обучающий датасет history.csv в гибридном режиме.

    Шаги:
    1. Строит эффективный шаблон (реальные данные + добивка из шаблона).
    2. Запускает симулятор поверх эффективного шаблона, который
       разворачивает доли провала по попыткам в строки history.csv.

    Возвращает словарь со сводкой: число дисциплин, число дисциплин с
    реальными данными и итоговый размер датасета. Модель при этом НЕ
    переобучается — это делается отдельно.
    """
    effective = build_effective_template(db)
    real_count = int((effective["Источник вероятностей"] == "реальные данные").sum())

    # Симулятор читает эффективный шаблон через переменную окружения.
    result = subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--template", str(MERGED_TEMPLATE_PATH)],
        capture_output=True,
        text=True,
        cwd=str(BASE_DIR),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Ошибка генерации history.csv: {result.stderr[-500:] or result.stdout[-500:]}"
        )

    dataset_rows = 0
    if HISTORY_PATH.exists():
        dataset_rows = sum(1 for _ in HISTORY_PATH.open("r", encoding="utf-8")) - 1

    return {
        "discipline_count": len(effective),
        "real_data_count": real_count,
        "template_count": len(effective) - real_count,
        "dataset_rows": max(0, dataset_rows),
    }
