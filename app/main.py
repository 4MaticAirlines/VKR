"""
Точка входа веб-сервиса «Система мониторинга пересдач».

Назначение модуля
-----------------
Создаёт приложение FastAPI, инициализирует базу данных, регистрирует
все группы маршрутов (публичные, аутентификация, рабочая панель
сотрудника, админ-панель) и обслуживает статические файлы.

Разграничение доступа
---------------------
- Публичная часть («/») доступна студентам без входа: поиск пересдач по
  группе и по выписке.
- Рабочая панель сотрудника («/staff») и админ-панель («/admin») требуют
  входа. При отсутствии прав срабатывает обработчик исключения
  :class:`RedirectToLogin`, который перенаправляет на форму входа.

Запуск из командной строки
--------------------------
.. code-block:: bash

    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.dependencies import RedirectToLogin
from app.api.routes_admin import router as admin_router
from app.api.routes_auth import router as auth_router
from app.api.routes_files import router as files_router
from app.api.routes_staff import router as staff_router
from app.core.config import BASE_DIR
from app.storage.database import init_database


# Полная инициализация схемы БД и создание демо-администратора.
init_database()


app = FastAPI(
    title="Система мониторинга пересдач",
    description=(
        "Сервис мониторинга ликвидации академических задолженностей "
        "с оценкой риска отчисления на основе Random Forest."
    ),
    version="2.0.0",
)


@app.exception_handler(RedirectToLogin)
async def redirect_to_login_handler(request: Request, exc: RedirectToLogin) -> RedirectResponse:
    """Перенаправляет на форму входа при недостатке прав доступа."""
    return RedirectResponse(url=exc.target, status_code=303)


# Регистрация групп маршрутов.
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(staff_router)
app.include_router(files_router)

# Статические файлы (CSS, изображения).
app.mount(
    "/static",
    StaticFiles(directory=str(BASE_DIR / "app" / "static")),
    name="static",
)


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    """Корневой URL ведёт на публичную главную страницу для студентов."""
    return RedirectResponse(url="/files/")
