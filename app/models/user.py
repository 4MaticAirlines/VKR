"""
ORM-модель учётной записи пользователя системы.

Назначение модуля
-----------------
Описывает таблицу ``users``, в которой хранятся учётные записи трёх
ролей: студент, сотрудник кафедры и администратор. Модель используется
сервисом аутентификации и разделом «Учётные записи» в админ-панели.

Роли (поле ``role``)
--------------------
- ``student`` — обычный пользователь, доступен только публичный поиск;
- ``staff`` — сотрудник кафедры, доступна рабочая панель;
- ``admin`` — администратор, доступна полная админ-панель.

Статус одобрения (поле ``status``)
----------------------------------
- ``pending`` — заявка сотрудника ожидает одобрения администратором;
- ``approved`` — учётная запись активна, вход разрешён;
- ``rejected`` — заявка отклонена, вход запрещён.

Пароль хранится только в виде соли и хэша (поля ``password_salt`` и
``password_hash``). Открытый пароль в базе данных не сохраняется.
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.storage.database import Base


# Допустимые роли пользователей.
ROLE_STUDENT = "student"
ROLE_STAFF = "staff"
ROLE_ADMIN = "admin"

# Допустимые статусы одобрения учётной записи.
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"


class User(Base):
    """
    ORM-модель учётной записи.

    Одна запись описывает одного пользователя системы с его ролью,
    статусом одобрения и параметрами аутентификации. Связь с другими
    таблицами не используется — учётные записи самодостаточны.
    """

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    # Логин для входа. Уникален в пределах системы.
    username = Column(String, nullable=False, unique=True, index=True)

    # Отображаемое полное имя (ФИО) сотрудника или студента.
    full_name = Column(String, nullable=True)

    # Соль и хэш пароля. Открытый пароль не хранится.
    password_salt = Column(String, nullable=False)
    password_hash = Column(String, nullable=False)

    # Роль: student / staff / admin.
    role = Column(String, nullable=False, default=ROLE_STAFF, index=True)

    # Статус одобрения: pending / approved / rejected.
    status = Column(String, nullable=False, default=STATUS_PENDING, index=True)

    # Момент создания и последнего входа.
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_login_at = Column(DateTime, nullable=True)
