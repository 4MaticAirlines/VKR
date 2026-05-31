"""
Маршруты аутентификации.

Назначение модуля
-----------------
Обрабатывает вход сотрудников и администраторов, регистрацию заявок
сотрудников (с последующим одобрением администратором) и выход из
системы. Все страницы рендерятся сервером через Jinja2.

Маршруты
--------
- ``GET  /auth/login``    — форма входа;
- ``POST /auth/login``    — проверка логина и пароля, выдача cookie;
- ``GET  /auth/register`` — форма регистрации сотрудника;
- ``POST /auth/register`` — создание заявки со статусом «ожидает»;
- ``GET  /auth/logout``   — выход и удаление cookie.
"""
from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.config import BASE_DIR
from app.models.user import ROLE_ADMIN, ROLE_STAFF, STATUS_PENDING
from app.services.auth_service import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    AuthError,
    authenticate,
    create_session_token,
    create_user,
)
from app.utils.db import db_session


router = APIRouter(prefix="/auth", tags=["auth"])
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def _render(request: Request, template: str, **context) -> HTMLResponse:
    """Унифицированный рендер шаблона аутентификации."""
    return templates.TemplateResponse(request=request, name=template, context=context)


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request) -> HTMLResponse:
    """Показывает форму входа для сотрудников и администраторов."""
    return _render(request, "auth/login.html", message="", message_type="info")


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> HTMLResponse:
    """Проверяет учётные данные и при успехе выдаёт cookie-сессию."""
    with db_session() as db:
        try:
            user = authenticate(db, username, password)
        except AuthError as error:
            return _render(request, "auth/login.html", message=str(error), message_type="error")

        token = create_session_token(user)
        target = "/admin" if user.role == ROLE_ADMIN else "/staff"
        response = RedirectResponse(url=target, status_code=303)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
        )
        return response


@router.get("/register", response_class=HTMLResponse)
def register_form(request: Request) -> HTMLResponse:
    """Показывает форму регистрации сотрудника."""
    return _render(request, "auth/register.html", message="", message_type="info")


@router.post("/register", response_class=HTMLResponse)
def register_submit(
    request: Request,
    username: str = Form(...),
    full_name: str = Form(""),
    password: str = Form(...),
    password_repeat: str = Form(...),
) -> HTMLResponse:
    """Создаёт заявку сотрудника со статусом «ожидает одобрения»."""
    if password != password_repeat:
        return _render(
            request,
            "auth/register.html",
            message="Пароли не совпадают",
            message_type="error",
        )

    with db_session() as db:
        try:
            create_user(
                db,
                username=username,
                password=password,
                full_name=full_name,
                role=ROLE_STAFF,
                status=STATUS_PENDING,
            )
        except AuthError as error:
            return _render(
                request,
                "auth/register.html",
                message=str(error),
                message_type="error",
            )

    return _render(
        request,
        "auth/login.html",
        message="Заявка отправлена. Вход станет доступен после одобрения администратором.",
        message_type="success",
    )


@router.get("/logout")
def logout() -> RedirectResponse:
    """Выходит из системы, удаляя cookie-сессию."""
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response
