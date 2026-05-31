"""
Сервис аналитики выбытия студентов.

Назначение модуля
-----------------
Считает сводную статистику по реальным данным несдавших (таблица
``failure_counts``) и готовит её в двух формах:

1. Структурированные данные для интерактивных графиков на стороне
   браузера (Chart.js) и для таблиц в интерфейсе.
2. Статические PNG-графики (matplotlib) для включения в отчёты и для
   соответствия требованию ГОСТ к печатным материалам.

Основной отчёт — динамика выбытия по конкретной дисциплине и попытке:
показывает, какая доля студентов не закрывает задолженность на каждой
попытке, и как это меняется по периодам.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core.config import OUTPUT_DIR
from app.models.failure_count import FailureCount


# Человекочитаемые подписи попыток.
ATTEMPT_LABELS: dict[int, str] = {
    1: "Сессия (1-я попытка)",
    2: "Пересдача (2-я попытка)",
    3: "Комиссия (3-я попытка)",
}


@dataclass
class AttemptStat:
    """Сводка по одной попытке для одной дисциплины."""

    attempt_number: int
    total_students: int
    failed_students: int

    @property
    def failure_rate(self) -> float:
        """Доля несдавших на попытке (0..1)."""
        if self.total_students <= 0:
            return 0.0
        return round(self.failed_students / self.total_students, 3)


@dataclass
class DisciplineStat:
    """Сводка по дисциплине с разбивкой по попыткам."""

    discipline: str
    attempts: list[AttemptStat] = field(default_factory=list)

    @property
    def total_failed(self) -> int:
        """Суммарное число несдавших по всем попыткам."""
        return sum(a.failed_students for a in self.attempts)


def collect_discipline_stats(
    db: Session,
    discipline: str | None = None,
    academic_year: str | None = None,
) -> list[DisciplineStat]:
    """
    Собирает сводную статистику по дисциплинам и попыткам.

    Аргументы:
        db: активная сессия базы данных.
        discipline: если задано — оставить только эту дисциплину.
        academic_year: если задано — учитывать только этот учебный год
            (значение поля ``period_label``).

    Возвращает список :class:`DisciplineStat`, отсортированный по убыванию
    суммарного числа несдавших.
    """
    query = db.query(FailureCount)
    if discipline:
        query = query.filter(FailureCount.discipline_canonical == discipline)
    if academic_year:
        query = query.filter(FailureCount.period_label == academic_year)

    # Агрегируем по (дисциплина, попытка).
    aggregated: dict[str, dict[int, AttemptStat]] = {}
    for row in query.all():
        discipline_name = row.discipline_canonical
        attempt = int(row.attempt_number)
        bucket = aggregated.setdefault(discipline_name, {})
        if attempt not in bucket:
            bucket[attempt] = AttemptStat(attempt, 0, 0)
        bucket[attempt].total_students += int(row.total_students)
        bucket[attempt].failed_students += int(row.failed_students)

    stats: list[DisciplineStat] = []
    for discipline_name, attempts in aggregated.items():
        stat = DisciplineStat(
            discipline=discipline_name,
            attempts=[attempts[a] for a in sorted(attempts)],
        )
        stats.append(stat)

    stats.sort(key=lambda s: s.total_failed, reverse=True)
    return stats


def available_filters(db: Session) -> dict:
    """Возвращает списки дисциплин и учебных годов для фильтров дашборда."""
    disciplines = sorted(
        {
            row.discipline_canonical
            for row in db.query(FailureCount.discipline_canonical).distinct()
            if row.discipline_canonical
        }
    )
    years = sorted(
        {
            row.period_label
            for row in db.query(FailureCount.period_label).distinct()
            if row.period_label
        }
    )
    return {"disciplines": disciplines, "years": years}


def summary_metrics(stats: list[DisciplineStat]) -> dict:
    """Считает общие показатели для карточек на дашборде."""
    total_failed = sum(s.total_failed for s in stats)
    disciplines = len(stats)
    commission_failed = sum(
        a.failed_students
        for s in stats
        for a in s.attempts
        if a.attempt_number == 3
    )
    return {
        "disciplines": disciplines,
        "total_failed": total_failed,
        "commission_failed": commission_failed,
    }


def dynamics_by_period(db: Session, discipline: str, attempt_number: int) -> list[dict]:
    """
    Возвращает динамику выбытия по дисциплине и попытке в разрезе периодов.

    Каждый элемент — словарь с меткой периода, числом студентов, числом
    несдавших и долей провала. Записи без метки периода объединяются в
    группу «Без периода».
    """
    rows = (
        db.query(FailureCount)
        .filter(
            FailureCount.discipline_canonical == discipline,
            FailureCount.attempt_number == int(attempt_number),
        )
        .all()
    )

    by_period: dict[str, list[int]] = {}
    for row in rows:
        period = (row.period_label or "Без периода").strip() or "Без периода"
        totals = by_period.setdefault(period, [0, 0])
        totals[0] += int(row.total_students)
        totals[1] += int(row.failed_students)

    result: list[dict] = []
    for period in sorted(by_period):
        total, failed = by_period[period]
        result.append(
            {
                "period": period,
                "total": total,
                "failed": failed,
                "failure_rate": round(failed / total, 3) if total else 0.0,
            }
        )
    return result


def chart_payload(stats: list[DisciplineStat], top: int = 10) -> dict:
    """
    Готовит данные для столбчатой диаграммы Chart.js.

    Берёт ``top`` дисциплин с наибольшим числом несдавших и формирует три
    набора данных — по одному на каждую попытку.
    """
    top_stats = stats[:top]
    labels = [s.discipline for s in top_stats]

    def failed_for(stat: DisciplineStat, attempt: int) -> int:
        for a in stat.attempts:
            if a.attempt_number == attempt:
                return a.failed_students
        return 0

    return {
        "labels": labels,
        "datasets": [
            {"attempt": 1, "label": ATTEMPT_LABELS[1], "data": [failed_for(s, 1) for s in top_stats]},
            {"attempt": 2, "label": ATTEMPT_LABELS[2], "data": [failed_for(s, 2) for s in top_stats]},
            {"attempt": 3, "label": ATTEMPT_LABELS[3], "data": [failed_for(s, 3) for s in top_stats]},
        ],
    }


def render_dynamics_png(discipline: str, periods: list[dict], attempt_number: int) -> str | None:
    """
    Строит PNG-график динамики выбытия и сохраняет его в OUTPUT_DIR.

    Возвращает имя файла графика или ``None``, если данных нет либо
    matplotlib недоступен.
    """
    if not periods:
        return None

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return None

    labels = [p["period"] for p in periods]
    rates = [round(p["failure_rate"] * 100, 1) for p in periods]

    figure, axis = plt.subplots(figsize=(8, 4.5))
    axis.bar(labels, rates, color="#1f5fae")
    axis.set_ylabel("Доля несдавших, %")
    axis.set_title(
        f"Динамика выбытия: {discipline}\n{ATTEMPT_LABELS.get(attempt_number, '')}"
    )
    axis.set_ylim(0, max(100, max(rates) + 10))
    for index, value in enumerate(rates):
        axis.text(index, value + 1, f"{value}%", ha="center", fontsize=9)
    figure.tight_layout()

    safe_name = "".join(c if c.isalnum() else "_" for c in discipline)[:40]
    file_name = f"dynamics_{safe_name}_a{attempt_number}.png"
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    figure.savefig(OUTPUT_DIR / file_name, dpi=120)
    plt.close(figure)
    return file_name
