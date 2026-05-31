"""
Сервис аутентификации и управления сессиями.

Назначение модуля
-----------------
Инкапсулирует всю работу с учётными записями: безопасное хранение
паролей, проверку входа, выдачу и проверку cookie-сессий, а также
разграничение доступа по ролям (студент / сотрудник / администратор).

Хранение паролей
----------------
Пароль никогда не хранится в открытом виде. Для каждой учётной записи
генерируется случайная соль, а в базе сохраняется PBKDF2-HMAC-SHA256
хэш от пары «пароль + соль». Реализация использует только стандартную
библиотеку Python (модули ``hashlib``, ``secrets``, ``hmac``), внешние
зависимости не требуются.

Сессии
------
После успешного входа подписанный токен записывается в cookie. Токен
содержит идентификатор пользователя и срок жизни и защищён HMAC-подписью
на серверном секрете, поэтому подделать его на стороне клиента нельзя.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.user import (
    ROLE_ADMIN,
    ROLE_STAFF,
    ROLE_STUDENT,
    STATUS_APPROVED,
    STATUS_PENDING,
    User,
)


# Имя cookie, в котором хранится сессия пользователя.
SESSION_COOKIE_NAME = "rsid"

# Срок жизни сессии в секундах (12 часов).
SESSION_TTL_SECONDS = 12 * 60 * 60

# Число итераций PBKDF2. Чем больше, тем дороже перебор пароля.
_PBKDF2_ITERATIONS = 200_000


def _server_secret() -> bytes:
    """
    Возвращает серверный секрет для подписи сессий.

    Секрет читается из переменной окружения ``SESSION_SECRET``. Если она
    не задана, используется значение по умолчанию — пригодно для
    локальной разработки, но в продакшене секрет обязательно нужно
    задать в файле ``.env``.
    """
    secret = os.getenv("SESSION_SECRET", "").strip()
    if not secret:
        secret = "insecure-dev-secret-change-me"
    return secret.encode("utf-8")


# ---------------------------------------------------------------------------
# Работа с паролями.
# ---------------------------------------------------------------------------

def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """
    Считает соль и хэш пароля.

    Аргументы:
        password: пароль в открытом виде.
        salt: необязательная готовая соль (нужна при проверке пароля).

    Возвращает:
        Кортеж ``(соль, хэш)`` в hex-представлении.
    """
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        _PBKDF2_ITERATIONS,
    )
    return salt, digest.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """
    Проверяет, соответствует ли пароль сохранённому хэшу.

    Сравнение выполняется в постоянном времени, чтобы исключить атаки по
    времени отклика.
    """
    _, computed = hash_password(password, salt)
    return hmac.compare_digest(computed, expected_hash)


# ---------------------------------------------------------------------------
# Создание и поиск учётных записей.
# ---------------------------------------------------------------------------

class AuthError(Exception):
    """Ошибка аутентификации или регистрации."""


def get_user_by_username(db: Session, username: str) -> User | None:
    """Возвращает пользователя по логину или ``None``."""
    normalized = (username or "").strip().lower()
    if not normalized:
        return None
    return db.query(User).filter(User.username == normalized).first()


def create_user(
    db: Session,
    *,
    username: str,
    password: str,
    full_name: str = "",
    role: str = ROLE_STAFF,
    status: str = STATUS_PENDING,
) -> User:
    """
    Создаёт новую учётную запись.

    Логин приводится к нижнему регистру. Если такой логин уже занят,
    выбрасывается :class:`AuthError`.
    """
    normalized = (username or "").strip().lower()
    if not normalized:
        raise AuthError("Логин не может быть пустым")
    if len(password) < 6:
        raise AuthError("Пароль должен быть не короче 6 символов")
    if get_user_by_username(db, normalized) is not None:
        raise AuthError("Пользователь с таким логином уже существует")

    salt, password_hash = hash_password(password)
    user = User(
        username=normalized,
        full_name=(full_name or "").strip(),
        password_salt=salt,
        password_hash=password_hash,
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def authenticate(db: Session, username: str, password: str) -> User:
    """
    Проверяет логин и пароль.

    Возвращает пользователя при успехе. При неверных данных, неодобренной
    или отклонённой учётной записи выбрасывает :class:`AuthError`.
    """
    user = get_user_by_username(db, username)
    if user is None or not verify_password(password, user.password_salt, user.password_hash):
        raise AuthError("Неверный логин или пароль")

    if user.status == STATUS_PENDING:
        raise AuthError("Учётная запись ожидает одобрения администратором")
    if user.status != STATUS_APPROVED:
        raise AuthError("Учётная запись отклонена. Обратитесь к администратору")

    user.last_login_at = datetime.utcnow()
    db.commit()
    return user


def ensure_default_admin(db: Session) -> None:
    """
    Создаёт демонстрационную учётную запись администратора, если в
    системе ещё нет ни одного администратора.

    Логин и пароль по умолчанию читаются из переменных окружения
    ``DEFAULT_ADMIN_LOGIN`` и ``DEFAULT_ADMIN_PASSWORD``. Значения по
    умолчанию — ``admin`` / ``admin12345`` — предназначены только для
    первого входа и должны быть изменены.
    """
    has_admin = db.query(User).filter(User.role == ROLE_ADMIN).first()
    if has_admin is not None:
        return

    login = os.getenv("DEFAULT_ADMIN_LOGIN", "admin").strip().lower()
    password = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin12345")
    create_user(
        db,
        username=login,
        password=password,
        full_name="Администратор системы",
        role=ROLE_ADMIN,
        status=STATUS_APPROVED,
    )


# ---------------------------------------------------------------------------
# Подпись и проверка cookie-сессий.
# ---------------------------------------------------------------------------

def _sign(payload: bytes) -> str:
    """Возвращает HMAC-подпись полезной нагрузки в base64url."""
    signature = hmac.new(_server_secret(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")


def create_session_token(user: User) -> str:
    """
    Формирует подписанный токен сессии для записи в cookie.

    Токен имеет вид ``<payload>.<signature>``, где ``payload`` — base64url
    от JSON с идентификатором пользователя и временем истечения.
    """
    data = {"uid": user.id, "exp": int(time.time()) + SESSION_TTL_SECONDS}
    payload = base64.urlsafe_b64encode(
        json.dumps(data, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{payload}.{_sign(payload.encode('ascii'))}"


def _decode_token(token: str) -> dict | None:
    """Проверяет подпись токена и возвращает его полезную нагрузку."""
    if not token or "." not in token:
        return None
    payload, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload.encode("ascii")), signature):
        return None
    try:
        padding = "=" * (-len(payload) % 4)
        raw = base64.urlsafe_b64decode(payload + padding)
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def get_user_from_token(db: Session, token: str | None) -> User | None:
    """Возвращает пользователя по токену сессии или ``None``."""
    if not token:
        return None
    data = _decode_token(token)
    if data is None:
        return None
    user = db.query(User).filter(User.id == int(data.get("uid", 0))).first()
    if user is None or user.status != STATUS_APPROVED:
        return None
    return user
