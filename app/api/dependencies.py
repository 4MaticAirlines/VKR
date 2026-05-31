"""
Зависимости разграничения доступа для HTTP-маршрутов.

Назначение модуля
-----------------
Предоставляет функции-зависимости FastAPI, которые определяют текущего
пользователя по cookie-сессии и ограничивают доступ к маршрутам по роли.
Используются в маршрутах админ-панели и рабочей панели сотрудника.

Поведение при отсутствии прав
-----------------------------
Если пользователь не аутентифицирован или его роль не подходит, вместо
ошибки API выполняется перенаправление на страницу входа. Это удобно для
серверного рендеринга HTML: пользователь сразу видит форму входа.
"""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import RedirectResponse

from app.models.user import ROLE_ADMIN, ROLE_STAFF, User
from app.services.auth_service import SESSION_COOKIE_NAME, get_user_from_token
from app.utils.db import db_session


class RedirectToLogin(Exception):
    """Сигнал о необходимости перенаправить на страницу входа."""

    def __init__(self, target: str = "/auth/login") -> None:
        self.target = target
        super().__init__(target)


def current_user(request: Request) -> User | None:
    """Возвращает текущего пользователя по cookie-сессии или ``None``."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    with db_session() as db:
        user = get_user_from_token(db, token)
        if user is not None:
            # Отсоединяем объект, чтобы использовать вне сессии.
            db.expunge(user)
        return user


def require_staff(request: Request) -> User:
    """
    Требует роль сотрудника или администратора.

    Возвращает пользователя или выбрасывает :class:`RedirectToLogin`.
    """
    user = current_user(request)
    if user is None or user.role not in (ROLE_STAFF, ROLE_ADMIN):
        raise RedirectToLogin()
    return user


def require_admin(request: Request) -> User:
    """
    Требует роль администратора.

    Возвращает пользователя или выбрасывает :class:`RedirectToLogin`.
    """
    user = current_user(request)
    if user is None or user.role != ROLE_ADMIN:
        raise RedirectToLogin()
    return user
