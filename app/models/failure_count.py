"""
ORM-модель статистики несдавших по дисциплине и номеру попытки.

Назначение модуля
-----------------
Описывает таблицу ``failure_counts`` — основной источник реальных
данных для обучения модели Random Forest. Каждая запись фиксирует, что
по конкретной дисциплине на конкретной попытке (сессия / пересдача /
комиссия) из некоторого числа допущенных студентов часть не сдала.

Эти числа кафедра вводит двумя способами (оба пишут в эту таблицу):

1. Вручную через форму «дисциплина + попытка + всего + не сдали».
2. Загрузкой CSV-ведомости (попытка, ФИО, группа, дисциплина), которую
   система агрегирует в количества по дисциплине и попытке.

Связь с моделью риска
---------------------
На основе агрегированных по дисциплине счётчиков считаются доли провала
по каждой попытке (p1, p2, p3). Эти доли — реальная замена ручным
вероятностям в шаблоне дисциплин и попадают в обучающий датасет
``history.csv``, благодаря чему Random Forest опирается не только на
общее количество отчисленных, но и на номер попытки.

Поля
----
- ``discipline_canonical`` — каноническое название дисциплины (после
  нормализации через справочник алиасов);
- ``attempt_number`` — номер попытки: 1 (сессия), 2 (пересдача),
  3 (комиссия);
- ``total_students`` — сколько студентов пришло на эту попытку;
- ``failed_students`` — сколько из них не сдало;
- ``term`` — семестр (если известен, иначе 0);
- ``source`` — источник записи: ``manual`` (форма) или ``statement``
  (ведомость);
- ``period_label`` — необязательная метка периода (например,
  «Осень 2025»), нужна для отчётов о динамике.
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.storage.database import Base


# Источники появления записи.
SOURCE_MANUAL = "manual"
SOURCE_STATEMENT = "statement"


class FailureCount(Base):
    """
    ORM-модель счётчика несдавших по дисциплине и попытке.

    Одна запись агрегирует результаты одной попытки по одной дисциплине
    в рамках одного периода (если период указан).
    """

    __tablename__ = "failure_counts"

    id = Column(Integer, primary_key=True, index=True)

    # Каноническое название дисциплины (после нормализации).
    discipline_canonical = Column(String, nullable=False, index=True)

    # Исходное название, как его ввела/загрузила кафедра (для аудита).
    discipline_raw = Column(String, nullable=True)

    # Номер попытки: 1 — сессия, 2 — пересдача, 3 — комиссия.
    attempt_number = Column(Integer, nullable=False, index=True)

    # Семестр (1..8). 0 — если не указан.
    term = Column(Integer, nullable=False, default=0)

    # Сколько студентов пришло на попытку и сколько из них не сдало.
    total_students = Column(Integer, nullable=False, default=0)
    failed_students = Column(Integer, nullable=False, default=0)

    # Источник записи: manual / statement.
    source = Column(String, nullable=False, default=SOURCE_MANUAL, index=True)

    # Метка периода для отчётов о динамике (например, «Осень 2025»).
    period_label = Column(String, nullable=True, index=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
