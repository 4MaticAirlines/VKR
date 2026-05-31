"""
Репозитории для новых таблиц системы.

Назначение модуля
-----------------
Содержит классы доступа к данным для трёх таблиц, добавленных при
расширении системы: учётные записи (``users``), справочник алиасов
дисциплин (``discipline_aliases``) и статистика несдавших
(``failure_counts``). Каждый класс инкапсулирует SQL-операции и
предоставляет статические методы, принимающие активную сессию.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.discipline_alias import DisciplineAlias
from app.models.failure_count import FailureCount
from app.models.user import STATUS_APPROVED, STATUS_PENDING, STATUS_REJECTED, User
from app.services.discipline_normalizer import normalize_key


class UserRepository:
    """Репозиторий учётных записей пользователей."""

    @staticmethod
    def list_all(db: Session) -> list[User]:
        """Возвращает все учётные записи, новые сверху."""
        return db.query(User).order_by(User.created_at.desc()).all()

    @staticmethod
    def list_pending(db: Session) -> list[User]:
        """Возвращает заявки, ожидающие одобрения."""
        return (
            db.query(User)
            .filter(User.status == STATUS_PENDING)
            .order_by(User.created_at.asc())
            .all()
        )

    @staticmethod
    def get_by_id(db: Session, user_id: int) -> User | None:
        """Возвращает учётную запись по идентификатору."""
        return db.query(User).filter(User.id == user_id).first()

    @staticmethod
    def set_status(db: Session, user_id: int, status: str) -> bool:
        """Устанавливает статус одобрения. Возвращает успех операции."""
        if status not in (STATUS_APPROVED, STATUS_PENDING, STATUS_REJECTED):
            return False
        user = UserRepository.get_by_id(db, user_id)
        if user is None:
            return False
        user.status = status
        db.commit()
        return True

    @staticmethod
    def delete(db: Session, user_id: int) -> bool:
        """Удаляет учётную запись по идентификатору."""
        user = UserRepository.get_by_id(db, user_id)
        if user is None:
            return False
        db.delete(user)
        db.commit()
        return True


class DisciplineAliasRepository:
    """Репозиторий справочника алиасов дисциплин."""

    @staticmethod
    def list_all(db: Session) -> list[DisciplineAlias]:
        """Возвращает все записи справочника, сгруппированные по названию."""
        return (
            db.query(DisciplineAlias)
            .order_by(DisciplineAlias.canonical_name.asc(), DisciplineAlias.alias.asc())
            .all()
        )

    @staticmethod
    def add(db: Session, canonical_name: str, alias: str) -> DisciplineAlias:
        """
        Добавляет соответствие «алиас → каноническое название».

        Если такой нормализованный алиас уже есть, его каноническое
        название обновляется.
        """
        canonical_name = (canonical_name or "").strip()
        alias = (alias or "").strip()
        if not canonical_name or not alias:
            raise ValueError("Каноническое название и алиас обязательны")

        normalized = normalize_key(alias)
        existing = (
            db.query(DisciplineAlias)
            .filter(DisciplineAlias.normalized_alias == normalized)
            .first()
        )
        if existing is not None:
            existing.canonical_name = canonical_name
            existing.alias = alias
            db.commit()
            db.refresh(existing)
            return existing

        item = DisciplineAlias(
            canonical_name=canonical_name,
            alias=alias,
            normalized_alias=normalized,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item

    @staticmethod
    def delete(db: Session, alias_id: int) -> bool:
        """Удаляет запись справочника по идентификатору."""
        item = db.query(DisciplineAlias).filter(DisciplineAlias.id == alias_id).first()
        if item is None:
            return False
        db.delete(item)
        db.commit()
        return True


class FailureCountRepository:
    """Репозиторий статистики несдавших по дисциплине и попытке."""

    @staticmethod
    def list_all(db: Session) -> list[FailureCount]:
        """Возвращает все записи статистики, новые сверху."""
        return (
            db.query(FailureCount)
            .order_by(FailureCount.created_at.desc())
            .all()
        )

    @staticmethod
    def add(
        db: Session,
        *,
        discipline_canonical: str,
        discipline_raw: str,
        attempt_number: int,
        total_students: int,
        failed_students: int,
        term: int = 0,
        source: str = "manual",
        period_label: str | None = None,
    ) -> FailureCount:
        """Добавляет одну запись статистики несдавших."""
        item = FailureCount(
            discipline_canonical=discipline_canonical,
            discipline_raw=discipline_raw,
            attempt_number=int(attempt_number),
            total_students=int(total_students),
            failed_students=int(failed_students),
            term=int(term),
            source=source,
            period_label=(period_label or None),
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item

    @staticmethod
    def delete(db: Session, count_id: int) -> bool:
        """Удаляет запись статистики по идентификатору."""
        item = db.query(FailureCount).filter(FailureCount.id == count_id).first()
        if item is None:
            return False
        db.delete(item)
        db.commit()
        return True

    @staticmethod
    def clear_all(db: Session) -> None:
        """Полностью очищает таблицу статистики несдавших."""
        db.query(FailureCount).delete()
        db.commit()
