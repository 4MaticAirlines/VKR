"""
Сервис расчёта реальной доли провала дисциплины из введённых данных.

Назначение
----------
Берёт реальные числа несдавших (таблица ``failure_counts``), которые
кафедра вносит каждый семестр/год, и считает по ним фактическую долю
провала первой попытки по каждой дисциплине. Эта доля используется как
основа для цвета риска: как только кафедра вносит свежие данные (например,
что больше половины потока не сдали предмет), доля растёт и цвет риска
немедленно становится серьёзнее — без переобучения модели.

Логика
------
- Доля провала берётся по первой попытке (``attempt_number == 1``) как
  отношение не сдавших к общему числу студентов: это и есть «насколько
  тяжело дисциплина даётся потоку».
- Если задан учебный год, учитываются только записи этого года; иначе —
  все записи (вся накопленная история).
- Если по дисциплине реальных данных нет, функция возвращает ``None`` —
  значит, нужно использовать синтетическую историческую долю модели.

Результаты кэшируются в пределах одного запроса через простое чтение из
базы; вызывающий код сам решает, как часто обновлять.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.failure_count import FailureCount
from app.services.discipline_normalizer import normalize_key


def real_failure_rates(db: Session, academic_year: str | None = None) -> dict[str, float]:
    """
    Считает реальную долю провала первой попытки по каждой дисциплине.

    Аргументы:
        db: активная сессия базы данных.
        academic_year: учебный год (например, «2025/2026») для фильтра;
            если ``None`` — учитываются все накопленные данные.

    Возвращает:
        Словарь «нормализованный ключ дисциплины → доля провала (0..1)».
    """
    query = db.query(FailureCount).filter(FailureCount.attempt_number == 1)
    if academic_year:
        query = query.filter(FailureCount.period_label == academic_year)

    totals: dict[str, list[int]] = {}
    for row in query.all():
        key = normalize_key(row.discipline_canonical)
        bucket = totals.setdefault(key, [0, 0])
        bucket[0] += int(row.total_students)
        bucket[1] += int(row.failed_students)

    rates: dict[str, float] = {}
    for key, (total, failed) in totals.items():
        if total > 0:
            rates[key] = round(failed / total, 3)
    return rates


def latest_academic_year(db: Session) -> str | None:
    """Возвращает самый поздний учебный год среди введённых данных."""
    years = {
        row.period_label
        for row in db.query(FailureCount.period_label).distinct()
        if row.period_label
    }
    if not years:
        return None
    # Учебные годы вида «2024/2025» сортируются лексикографически верно.
    return sorted(years)[-1]
