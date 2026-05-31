"""
Сервис разбора CSV-ведомостей кафедры.

Назначение модуля
-----------------
Принимает CSV-файл от кафедры и превращает его в записи статистики
несдавших (таблица ``failure_counts``). Поддерживаются два формата,
оба удобны для кафедры:

Формат 1 — «ведомость по студентам»:
    Каждая строка — один студент на одной попытке.
    Колонки: ``Попытка``, ``ФИО``, ``Группа``, ``Дисциплина``,
    необязательно ``Результат`` (сдал/не сдал) и ``Период``.
    Если колонки «Результат» нет, считается, что в ведомость попали
    только несдавшие (типичный случай для ведомости пересдачи).
    Система сама агрегирует строки в количества по дисциплине и попытке.

Формат 2 — «свод по количеству»:
    Каждая строка — уже агрегированные числа по дисциплине и попытке.
    Колонки: ``Дисциплина``, ``Попытка``, ``Всего``, ``Не сдали``,
    необязательно ``Семестр`` и ``Период``.

Формат определяется автоматически по набору колонок. Названия колонок
сопоставляются регистронезависимо и с учётом распространённых синонимов.
Все названия дисциплин приводятся к каноническому виду через
:class:`DisciplineNormalizer`, чтобы «Мат анализ» и «Математический
анализ» считались одной дисциплиной.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

import pandas as pd

from app.services.discipline_normalizer import DisciplineNormalizer


# Синонимы названий колонок (нормализованные ключи → логическое поле).
_COLUMN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "attempt": ("попытка", "номер попытки", "attempt", "№ попытки", "no попытки"),
    "name": ("фио", "инициалы", "студент", "фамилия имя отчество", "name"),
    "group": ("группа", "группы", "group"),
    "discipline": ("дисциплина", "предмет", "наименование дисциплины", "discipline"),
    "result": ("результат", "оценка", "статус", "итог", "result"),
    "total": ("всего", "кол-во студентов", "количество", "всего студентов", "total"),
    "failed": ("не сдали", "несдавшие", "кол-во несдавших", "провалили", "failed"),
    "term": ("семестр", "term"),
    "period": ("период", "период обучения", "семестр период", "period"),
}

# Значения колонки «Результат», означающие «не сдал».
_FAIL_RESULT_MARKERS: tuple[str, ...] = (
    "не сдал",
    "не сдала",
    "не сдано",
    "не зачтено",
    "незачет",
    "незачёт",
    "неудовлетворительно",
    "неуд",
    "неявка",
    "не явился",
    "не явилась",
    "0",
    "2",
)


class StatementCsvError(ValueError):
    """Ошибка разбора CSV-ведомости."""


@dataclass
class AggregatedRow:
    """Агрегированный результат по одной дисциплине и попытке."""

    discipline_canonical: str
    discipline_raw: str
    attempt_number: int
    total_students: int
    failed_students: int
    term: int = 0
    period_label: str | None = None


@dataclass
class StatementParseResult:
    """Итог разбора одной ведомости."""

    rows: list[AggregatedRow] = field(default_factory=list)
    detected_format: str = ""
    source_rows: int = 0


def _normalize_header(name: str) -> str:
    """Нормализует имя колонки для сопоставления с синонимами."""
    text = str(name or "").strip().lower().replace("ё", "е")
    return re.sub(r"\s+", " ", text)


def _build_column_map(columns: list[str]) -> dict[str, str]:
    """
    Сопоставляет реальные колонки файла с логическими полями.

    Возвращает словарь «логическое поле → реальное имя колонки».
    """
    mapping: dict[str, str] = {}
    normalized = {_normalize_header(col): col for col in columns}
    for field_name, synonyms in _COLUMN_SYNONYMS.items():
        for synonym in synonyms:
            if synonym in normalized:
                mapping[field_name] = normalized[synonym]
                break
    return mapping


def _parse_attempt(value: object) -> int:
    """Извлекает номер попытки (1..3) из значения ячейки."""
    text = str(value or "").strip().lower()
    digits = re.findall(r"\d+", text)
    if digits:
        number = int(digits[0])
        return number if number in (1, 2, 3) else max(1, min(3, number))
    if "комис" in text:
        return 3
    if "перес" in text or "вторич" in text:
        return 2
    if "сесс" in text or "основ" in text:
        return 1
    return 1


def _is_failure(result_value: object) -> bool:
    """Определяет, означает ли значение результата «не сдал»."""
    text = str(result_value or "").strip().lower().replace("ё", "е")
    return any(marker in text for marker in _FAIL_RESULT_MARKERS)


def _read_csv(file_bytes: bytes) -> pd.DataFrame:
    """Читает CSV из байтов, пробуя несколько кодировок и разделителей."""
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return pd.read_csv(
                io.BytesIO(file_bytes),
                encoding=encoding,
                sep=None,
                engine="python",
            )
        except Exception as error:  # noqa: BLE001
            last_error = error
    raise StatementCsvError(f"Не удалось прочитать CSV-файл: {last_error}")


class StatementCsvParser:
    """Парсер CSV-ведомостей кафедры в записи статистики несдавших."""

    def __init__(self, normalizer: DisciplineNormalizer) -> None:
        """
        Аргументы:
            normalizer: нормализатор названий дисциплин.
        """
        self._normalizer = normalizer

    def parse(
        self,
        file_bytes: bytes,
        *,
        default_discipline: str = "",
        default_period: str = "",
    ) -> StatementParseResult:
        """
        Разбирает ведомость и возвращает агрегированные записи.

        Аргументы:
            file_bytes: содержимое CSV-файла.
            default_discipline: дисциплина по умолчанию, если в файле нет
                колонки дисциплины (ведомость по одному предмету).
            default_period: метка периода по умолчанию.

        Возвращает:
            :class:`StatementParseResult` со списком агрегированных строк.
        """
        df = _read_csv(file_bytes)
        if df.empty:
            raise StatementCsvError("Файл не содержит строк")

        columns = list(df.columns)
        column_map = _build_column_map(columns)

        if "attempt" not in column_map:
            raise StatementCsvError(
                "В файле нет колонки «Попытка». Это обязательная колонка для обоих форматов."
            )

        # Формат 2 («свод по количеству») определяется наличием колонок
        # «Всего» и «Не сдали».
        if "total" in column_map and "failed" in column_map:
            return self._parse_aggregated(df, column_map, default_discipline, default_period)

        # Иначе считаем, что это формат 1 («ведомость по студентам»).
        return self._parse_per_student(df, column_map, default_discipline, default_period)

    def _resolve_discipline(self, raw: str, default_discipline: str) -> tuple[str, str]:
        """Возвращает (исходное, каноническое) название дисциплины."""
        discipline_raw = (str(raw or "").strip() or default_discipline).strip()
        if not discipline_raw:
            raise StatementCsvError(
                "Не удалось определить дисциплину: в файле нет колонки «Дисциплина», "
                "и дисциплина по умолчанию не выбрана."
            )
        return discipline_raw, self._normalizer.to_canonical(discipline_raw)

    def _parse_aggregated(
        self,
        df: pd.DataFrame,
        column_map: dict[str, str],
        default_discipline: str,
        default_period: str,
    ) -> StatementParseResult:
        """Разбирает формат 2 — уже агрегированные количества."""
        result = StatementParseResult(detected_format="свод по количеству", source_rows=len(df))
        bucket: dict[tuple[str, int], AggregatedRow] = {}

        for _, row in df.iterrows():
            discipline_value = row.get(column_map["discipline"]) if "discipline" in column_map else ""
            discipline_raw, canonical = self._resolve_discipline(discipline_value, default_discipline)
            attempt = _parse_attempt(row.get(column_map["attempt"]))

            try:
                total = int(float(row.get(column_map["total"], 0) or 0))
                failed = int(float(row.get(column_map["failed"], 0) or 0))
            except (TypeError, ValueError):
                continue

            term = 0
            if "term" in column_map:
                term_digits = re.findall(r"\d+", str(row.get(column_map["term"], "")))
                term = int(term_digits[0]) if term_digits else 0

            period = default_period
            if "period" in column_map:
                period = str(row.get(column_map["period"], "") or default_period).strip()

            key = (canonical, attempt)
            if key not in bucket:
                bucket[key] = AggregatedRow(
                    discipline_canonical=canonical,
                    discipline_raw=discipline_raw,
                    attempt_number=attempt,
                    total_students=0,
                    failed_students=0,
                    term=term,
                    period_label=period or None,
                )
            bucket[key].total_students += max(0, total)
            bucket[key].failed_students += max(0, failed)

        result.rows = list(bucket.values())
        return result

    def _parse_per_student(
        self,
        df: pd.DataFrame,
        column_map: dict[str, str],
        default_discipline: str,
        default_period: str,
    ) -> StatementParseResult:
        """Разбирает формат 1 — построчная ведомость по студентам."""
        result = StatementParseResult(detected_format="ведомость по студентам", source_rows=len(df))
        bucket: dict[tuple[str, int], AggregatedRow] = {}
        has_result_column = "result" in column_map

        for _, row in df.iterrows():
            discipline_value = row.get(column_map["discipline"]) if "discipline" in column_map else ""
            discipline_raw, canonical = self._resolve_discipline(discipline_value, default_discipline)
            attempt = _parse_attempt(row.get(column_map["attempt"]))

            period = default_period
            if "period" in column_map:
                period = str(row.get(column_map["period"], "") or default_period).strip()

            # Без колонки результата считаем, что все строки — несдавшие.
            if has_result_column:
                failed = 1 if _is_failure(row.get(column_map["result"])) else 0
            else:
                failed = 1

            key = (canonical, attempt)
            if key not in bucket:
                bucket[key] = AggregatedRow(
                    discipline_canonical=canonical,
                    discipline_raw=discipline_raw,
                    attempt_number=attempt,
                    total_students=0,
                    failed_students=0,
                    term=0,
                    period_label=period or None,
                )
            bucket[key].total_students += 1
            bucket[key].failed_students += failed

        result.rows = list(bucket.values())
        return result
