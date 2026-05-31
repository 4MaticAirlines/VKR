"""
Дообучающие данные за последний учебный год поверх синтетики.

Назначение
----------
Берёт реальные числа несдавших за последний учебный год из таблицы
``failure_counts`` и дописывает их в обучающий датасет ``history.csv``
как дополнительные строки (по одному «студенту» на исход попытки). Так
синтетическая основа дополняется реальными наблюдениями: модель при
следующем переобучении учитывает свежий год, а данные остаются видны в
дашборде (через таблицу failure_counts).

Это и есть «бонусные данные дообучения за последний год»: они не
заменяют синтетику, а добавляются к ней. Random Forest не дообучается
инкрементально, поэтому «дообучение» здесь означает расширение датасета
с последующим переобучением (кнопкой или вручную).

Запуск:
    python -m scripts.augment_history_with_real
"""
from __future__ import annotations

import csv

import pandas as pd

from app.core.config import BASE_DIR
from app.models.failure_count import FailureCount
from app.services.real_failure_rates import latest_academic_year
from app.services.risk_classifier import risk_classifier
from app.utils.db import db_session

HISTORY_PATH = BASE_DIR / "data" / "history.csv"
TEMPLATE_PATH = BASE_DIR / "data" / "disciplines_template.xlsx"


def main() -> None:
    """Дописывает реальные данные последнего года в history.csv."""
    template = pd.read_excel(TEMPLATE_PATH, sheet_name="Дисциплины")

    # Справочники код/кредиты/частота по нормализованному названию.
    from app.services.discipline_normalizer import normalize_key

    code_by_key, credits_by_key, rate_by_key = {}, {}, {}
    for _, r in template.iterrows():
        key = normalize_key(str(r["Название дисциплины"]))
        code_by_key[key] = int(r["Код"])
        credits_by_key[key] = int(r["Кредиты"])
        rate_by_key[key] = float(r["Провал 1-й попытки"])

    with db_session() as db:
        year = latest_academic_year(db)
        if not year:
            print("Нет данных в failure_counts — нечего дописывать.")
            return

        rows = (
            db.query(FailureCount)
            .filter(FailureCount.period_label == year)
            .all()
        )
        print(f"Последний учебный год: {year}, записей: {len(rows)}")

        new_rows = []
        student_id = 900000  # отдельный диапазон ID для реальных данных
        for fc in rows:
            key = normalize_key(fc.discipline_canonical)
            code = code_by_key.get(key, risk_classifier.discipline_code(fc.discipline_canonical))
            credits = credits_by_key.get(key, 4)
            rate = rate_by_key.get(key, 0.15)
            term = fc.term or 2

            # failed несдавших (FinalResult=0) и (total-failed) сдавших (=1).
            passed = max(0, fc.total_students - fc.failed_students)
            for _ in range(fc.failed_students):
                new_rows.append([student_id, code, term, fc.attempt_number, credits, round(rate, 3), 0])
                student_id += 1
            for _ in range(passed):
                new_rows.append([student_id, code, term, fc.attempt_number, credits, round(rate, 3), 1])
                student_id += 1

    # Дописываем в history.csv (с сохранением заголовка).
    existing = 0
    if HISTORY_PATH.exists():
        existing = sum(1 for _ in HISTORY_PATH.open("r", encoding="utf-8")) - 1

    with HISTORY_PATH.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerows(new_rows)

    print(f"Дописано строк реальных данных: {len(new_rows)}")
    print(f"Было строк: {existing}, стало: {existing + len(new_rows)}")


if __name__ == "__main__":
    main()
