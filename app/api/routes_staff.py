"""
Маршруты рабочей панели сотрудника кафедры.

Назначение модуля
-----------------
Сотруднику доступны те же виды поиска, что и студенту (по группе и по
выписке), а также отчёт о динамике выбытия по конкретной дисциплине и
попытке с графиками. Полное управление данными (загрузка файлов, ввод
несдавших, синонимы, формирование датасета) вынесено в админ-панель.

Все маршруты требуют роль сотрудника или администратора.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.api.dependencies import require_staff
from app.core.config import BASE_DIR
from app.models.user import User
from app.services import analytics_service
from app.utils.db import db_session


router = APIRouter(prefix="/staff", tags=["staff"])
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def _render(request: Request, template: str, user: User, **context) -> HTMLResponse:
    """Рендер шаблона рабочей панели."""
    context.setdefault("current_user", user)
    return templates.TemplateResponse(request=request, name=template, context=context)


@router.get("", response_class=HTMLResponse)
def staff_home(request: Request, user: User = Depends(require_staff)) -> HTMLResponse:
    """Главная страница рабочей панели сотрудника."""
    with db_session() as db:
        stats = analytics_service.collect_discipline_stats(db)
        metrics = analytics_service.summary_metrics(stats)
        chart = analytics_service.chart_payload(stats)
    return _render(
        request, "staff/home.html", user,
        metrics=metrics, chart=chart,
    )


@router.get("/analytics", response_class=HTMLResponse)
def staff_analytics(
    request: Request,
    discipline: str = "",
    attempt_number: int = 2,
    user: User = Depends(require_staff),
) -> HTMLResponse:
    """Отчёт о динамике выбытия по дисциплине и попытке для сотрудника."""
    with db_session() as db:
        stats = analytics_service.collect_discipline_stats(db)
        disciplines = [s.discipline for s in stats]
        periods: list[dict] = []
        png_name = None
        if discipline:
            periods = analytics_service.dynamics_by_period(db, discipline, attempt_number)
            png_name = analytics_service.render_dynamics_png(discipline, periods, attempt_number)
    return _render(
        request, "staff/analytics.html", user,
        stats=stats, disciplines=disciplines,
        selected_discipline=discipline, selected_attempt=attempt_number,
        periods=periods, png_name=png_name,
        attempt_labels=analytics_service.ATTEMPT_LABELS,
    )


@router.get("/analytics/chart/{file_name}")
def staff_chart(file_name: str, user: User = Depends(require_staff)):
    """Отдаёт PNG-график динамики выбытия для сотрудника."""
    from fastapi.responses import FileResponse

    from app.core.config import OUTPUT_DIR

    return FileResponse(OUTPUT_DIR / file_name, media_type="image/png")
