"""
Сервис нормализации названий дисциплин.

Назначение модуля
-----------------
Приводит произвольное написание дисциплины к каноническому названию,
опираясь на справочник алиасов (таблица ``discipline_aliases``). Это
устраняет путаницу, когда одна и та же дисциплина записана по-разному
в Excel-файле кафедры, в выписке студента и в загружаемой ведомости
(например, «Математический анализ» и «Мат анализ»).

Алгоритм сопоставления
----------------------
1. Входное название нормализуется: обрезаются пробелы, регистр
   приводится к нижнему, буква «ё» заменяется на «е».
2. Сначала ищется точное совпадение нормализованной формы среди алиасов.
3. Затем — среди канонических названий.
4. Если точного совпадения нет, выполняется подстрочное сопоставление
   (одно название содержится в другом) — это покрывает сокращения.
5. Если ничего не найдено, возвращается исходное название как есть
   (с сохранением читаемого вида).

Справочник кэшируется в памяти и перечитывается при изменении.
"""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.models.discipline_alias import DisciplineAlias


def normalize_key(name: str) -> str:
    """
    Приводит название дисциплины к ключу для сопоставления.

    Аргументы:
        name: исходное название в любом виде.

    Возвращает:
        Нормализованную строку: нижний регистр, без повторных пробелов,
        с заменой «ё» на «е».
    """
    text = str(name or "").strip().lower().replace("ё", "е")
    return re.sub(r"\s+", " ", text)


class DisciplineNormalizer:
    """
    Нормализатор названий дисциплин на основе справочника алиасов.

    Экземпляр загружает справочник из базы и предоставляет метод
    :meth:`to_canonical`. Для актуальности данных создавайте новый
    экземпляр после изменения справочника или вызывайте :meth:`reload`.
    """

    def __init__(self, db: Session) -> None:
        """
        Создаёт нормализатор и загружает справочник из базы.

        Аргументы:
            db: активная сессия SQLAlchemy.
        """
        self._db = db
        self._alias_to_canonical: dict[str, str] = {}
        self._canonical_keys: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        """Перечитывает справочник алиасов из базы данных."""
        self._alias_to_canonical.clear()
        self._canonical_keys.clear()
        for item in self._db.query(DisciplineAlias).all():
            self._alias_to_canonical[item.normalized_alias] = item.canonical_name
            canonical_key = normalize_key(item.canonical_name)
            self._canonical_keys[canonical_key] = item.canonical_name

    def to_canonical(self, name: str) -> str:
        """
        Возвращает каноническое название дисциплины.

        Если соответствие в справочнике не найдено, возвращается исходное
        название без изменений.
        """
        raw = str(name or "").strip()
        if not raw:
            return raw

        key = normalize_key(raw)

        # 1. Точное совпадение с алиасом.
        if key in self._alias_to_canonical:
            return self._alias_to_canonical[key]

        # 2. Точное совпадение с каноническим названием.
        if key in self._canonical_keys:
            return self._canonical_keys[key]

        # 3. Подстрочное сопоставление (для сокращений).
        for alias_key, canonical in self._alias_to_canonical.items():
            if key == alias_key:
                continue
            if key in alias_key or alias_key in key:
                return canonical
        for canonical_key, canonical in self._canonical_keys.items():
            if key in canonical_key or canonical_key in key:
                return canonical

        # 4. Совпадений нет — возвращаем исходное название.
        return raw
