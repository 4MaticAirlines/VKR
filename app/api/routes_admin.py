"""
Маршруты административной панели.

Назначение модуля
-----------------
Реализует панель администрирования, разбитую на разделы:

- ``/admin``           — главная: меню разделов;
- ``/admin/accounts``  — учётные записи: одобрение/отклонение;
- ``/admin/files``     — Excel-файлы: автозагрузка/ручная загрузка;
- ``/admin/records``   — сведения об академических задолженностях:
  внесение данных о провалах, загрузка ведомостей, эталонный перечень;
- ``/admin/analytics`` — динамика отчислений;
- ``/admin/model``     — переобучение прогнозной модели (полный цикл).

Все маршруты требуют роль администратора. Доступ проверяется
зависимостью :func:`require_admin`; при отсутствии прав пользователь
перенаправляется на страницу входа (обрабатывается в ``main``).
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.core.config import BASE_DIR, INPUT_DIR, OUTPUT_DIR
from app.models.failure_count import SOURCE_MANUAL, SOURCE_STATEMENT
from app.models.user import User
from app.services import analytics_service
from app.services.data_normalizer import DataNormalizer
from app.services.discipline_normalizer import DisciplineNormalizer
from app.services.excel_parser import ExcelParser
from app.services.statement_csv_parser import StatementCsvError, StatementCsvParser
from app.services.stats_manager import StatsValidationError, save_stats_template
from app.services.training_dataset_builder import build_training_dataset
from app.storage.extra_repositories import (
    FailureCountRepository,
    UserRepository,
)
from app.storage.file_repository import UploadedFileRepository
from app.storage.retake_repository import RetakeRepository
from app.utils.db import db_session


router = APIRouter(prefix="/admin", tags=["admin"])
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def _render(request: Request, template: str, user: User, **context) -> HTMLResponse:
    """Рендер шаблона админ-панели с передачей текущего пользователя."""
    context.setdefault("current_user", user)
    context.setdefault("active_section", "")
    return templates.TemplateResponse(request=request, name=template, context=context)


# ---------------------------------------------------------------------------
# Главная (меню разделов).
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Главная страница панели администрирования: меню разделов."""
    with db_session() as db:
        pending = len(UserRepository.list_pending(db))
    return _render(
        request,
        "admin/home.html",
        user,
        active_section="home",
        pending_count=pending,
    )


# ---------------------------------------------------------------------------
# Раздел «Учётные записи».
# ---------------------------------------------------------------------------

@router.get("/accounts", response_class=HTMLResponse)
def accounts(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Список учётных записей и заявок на одобрение."""
    with db_session() as db:
        users = UserRepository.list_all(db)
        for item in users:
            db.expunge(item)
    return _render(request, "admin/accounts.html", user, active_section="accounts", users=users)


@router.post("/accounts/{user_id}/approve")
def approve_account(user_id: int, user: User = Depends(require_admin)) -> RedirectResponse:
    """Одобряет учётную запись сотрудника."""
    from app.models.user import STATUS_APPROVED

    with db_session() as db:
        UserRepository.set_status(db, user_id, STATUS_APPROVED)
    return RedirectResponse(url="/admin/accounts", status_code=303)


@router.post("/accounts/{user_id}/reject")
def reject_account(user_id: int, user: User = Depends(require_admin)) -> RedirectResponse:
    """Отклоняет учётную запись сотрудника."""
    from app.models.user import STATUS_REJECTED

    with db_session() as db:
        UserRepository.set_status(db, user_id, STATUS_REJECTED)
    return RedirectResponse(url="/admin/accounts", status_code=303)


@router.post("/accounts/{user_id}/delete")
def delete_account(user_id: int, user: User = Depends(require_admin)) -> RedirectResponse:
    """Удаляет учётную запись (кроме самого себя)."""
    if user_id != user.id:
        with db_session() as db:
            UserRepository.delete(db, user_id)
    return RedirectResponse(url="/admin/accounts", status_code=303)


# ---------------------------------------------------------------------------
# Раздел «Файлы пересдач».
# ---------------------------------------------------------------------------

def _build_file_list(db: Session) -> list[dict]:
    """Формирует список загруженных Excel-файлов для таблицы."""
    from datetime import datetime

    meta_by_stored = {item.stored_name: item for item in UploadedFileRepository.list_all(db)}
    files: list[dict] = []
    for file_path in sorted(INPUT_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not file_path.is_file() or file_path.name.startswith("."):
            continue
        meta = meta_by_stored.get(file_path.name)
        files.append(
            {
                "stored_name": file_path.name,
                "display_name": meta.original_name if meta else file_path.name,
                "source": meta.source if meta else "unknown",
                "size_kb": round(file_path.stat().st_size / 1024, 2),
                "updated_at": datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%d.%m.%Y %H:%M"),
            }
        )
    return files


@router.get("/files", response_class=HTMLResponse)
def files_page(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Раздел управления Excel-файлами пересдач."""
    with db_session() as db:
        files = _build_file_list(db)
    return _render(
        request,
        "admin/files.html",
        user,
        active_section="files",
        files=files,
        message="",
        message_type="info",
    )


@router.post("/files/upload", response_class=HTMLResponse)
async def files_upload(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Ручная загрузка Excel-файла пересдач."""
    from app.utils.file_loader import (
        calculate_file_hash,
        find_existing_file_by_hash,
        save_binary_file,
    )

    with db_session() as db:
        message, message_type = "Файл загружен", "success"
        if not file.filename or not file.filename.lower().endswith((".xls", ".xlsx")):
            message, message_type = "Разрешены только файлы .xls/.xlsx", "error"
        else:
            file_bytes = await file.read()
            file_hash = calculate_file_hash(file_bytes)
            if UploadedFileRepository.find_by_hash(db, file_hash) or find_existing_file_by_hash(
                INPUT_DIR, file_hash
            ):
                message, message_type = "Такой файл уже загружен", "warning"
            else:
                stored_name, file_path = save_binary_file(INPUT_DIR, file.filename, file_bytes)
                UploadedFileRepository.create(
                    db,
                    original_name=file.filename,
                    stored_name=stored_name,
                    file_hash=file_hash,
                    source=SOURCE_MANUAL,
                    file_type="excel",
                    file_path=str(file_path),
                )
                rows, saved = _sync_retakes(db)
                message = f"Файл загружен. Строк: {rows}, записей: {saved}"

        files = _build_file_list(db)
        return _render(
            request, "admin/files.html", user,
            active_section="files", files=files,
            message=message, message_type=message_type,
        )


@router.post("/files/fetch-site", response_class=HTMLResponse)
def files_fetch_site(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Автозагрузка Excel-файлов пересдач с сайта университета."""
    from app.core.config import UNIVERSITY_RETAKES_URL, UNIVERSITY_SESSION_URL
    from app.services.site_file_collector import SiteFileCollector
    from app.utils.file_loader import (
        calculate_file_hash,
        find_existing_file_by_hash,
        save_binary_file,
    )

    with db_session() as db:
        saved_total = 0
        try:
            sources = []
            if UNIVERSITY_RETAKES_URL:
                sources.append((UNIVERSITY_RETAKES_URL, "site_retakes", SiteFileCollector.DEFAULT_TARGET_TAB_IDS))
            if UNIVERSITY_SESSION_URL:
                sources.append((UNIVERSITY_SESSION_URL, "site_session", None))

            for url, label, tabs in sources:
                collector = SiteFileCollector(url, target_tab_ids=tabs)
                for file_url in collector.collect_excel_links():
                    original_name, file_bytes = collector.download_file(file_url)
                    file_hash = calculate_file_hash(file_bytes)
                    if UploadedFileRepository.find_by_hash(db, file_hash) or find_existing_file_by_hash(
                        INPUT_DIR, file_hash
                    ):
                        continue
                    stored_name, file_path = save_binary_file(INPUT_DIR, original_name, file_bytes)
                    UploadedFileRepository.create(
                        db, original_name=original_name, stored_name=stored_name,
                        file_hash=file_hash, source=label, file_type="excel",
                        file_path=str(file_path),
                    )
                    saved_total += 1

            if saved_total:
                rows, saved = _sync_retakes(db)
                message = f"Автозагрузка завершена. Новых файлов: {saved_total}, записей: {saved}"
                message_type = "success"
            else:
                message, message_type = "Новых файлов не найдено", "warning"
        except Exception as error:  # noqa: BLE001
            message, message_type = f"Ошибка автозагрузки: {error}", "error"

        files = _build_file_list(db)
        return _render(
            request, "admin/files.html", user,
            active_section="files", files=files,
            message=message, message_type=message_type,
        )


@router.post("/files/delete", response_class=HTMLResponse)
def files_delete(
    request: Request,
    stored_name: str = Form(...),
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Удаляет один Excel-файл по имени и пересобирает данные."""
    with db_session() as db:
        removed = False

        # Удаляем файл с диска. Имя берём как есть; на случай рассинхрона
        # с базой пробуем также путь, записанный в метаданных.
        file_path = INPUT_DIR / stored_name
        if file_path.exists() and file_path.is_file():
            file_path.unlink()
            removed = True
        else:
            meta = UploadedFileRepository.get_by_stored_name(db, stored_name)
            if meta and meta.file_path:
                meta_path = Path(meta.file_path)
                if meta_path.exists() and meta_path.is_file():
                    meta_path.unlink()
                    removed = True

        UploadedFileRepository.delete_by_stored_name(db, stored_name)

        # Пересобираем данные пересдач из оставшихся файлов.
        if ExcelParser().get_excel_files():
            _sync_retakes(db)
        else:
            RetakeRepository.clear_all(db)

        files = _build_file_list(db)
        if removed:
            message, message_type = "Файл удалён", "success"
        else:
            message, message_type = (
                "Файл на диске не найден, запись в базе очищена",
                "warning",
            )
        return _render(
            request, "admin/files.html", user,
            active_section="files", files=files,
            message=message, message_type=message_type,
        )


@router.post("/files/delete-all", response_class=HTMLResponse)
def files_delete_all(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """
    Удаляет все Excel-файлы пересдач.

    Очищает каталог с файлами, метаданные загрузок и собранные записи
    пересдач. Используется, когда нужно полностью обновить набор файлов.
    """
    with db_session() as db:
        deleted = 0
        if INPUT_DIR.exists():
            for file_path in INPUT_DIR.iterdir():
                if file_path.is_file() and not file_path.name.startswith("."):
                    file_path.unlink()
                    deleted += 1

        UploadedFileRepository.clear_all(db)
        RetakeRepository.clear_all(db)

        files = _build_file_list(db)
        return _render(
            request, "admin/files.html", user,
            active_section="files", files=files,
            message=f"Удалено файлов: {deleted}. Данные пересдач очищены.",
            message_type="success",
        )


def _sync_retakes(db: Session) -> tuple[int, int]:
    """Пересобирает записи пересдач из всех Excel-файлов."""
    from app.services.real_failure_rates import real_failure_rates

    rows = ExcelParser().parse_all_files()
    normalized = DataNormalizer.normalize_rows(rows, real_rates=real_failure_rates(db))
    RetakeRepository.clear_all(db)
    return len(rows), RetakeRepository.save_many(db, normalized)


# ---------------------------------------------------------------------------
# Раздел «Сведения об академических задолженностях».
# Объединяет ввод данных о провалах, загрузку ведомостей и обновление
# эталонного перечня дисциплин в одном разделе.
# ---------------------------------------------------------------------------

def _records_context(db, *, show_all: bool, message: str = "", message_type: str = "info") -> dict:
    """Готовит контекст для страницы сведений о задолженностях."""
    all_records = FailureCountRepository.list_all(db)
    for item in all_records:
        db.expunge(item)
    canonical_names = sorted({item.discipline_canonical for item in all_records})
    total = len(all_records)
    records = all_records if show_all else all_records[:0]
    return {
        "records": records,
        "records_total": total,
        "show_all": show_all,
        "canonical_names": canonical_names,
        "message": message,
        "message_type": message_type,
    }


@router.get("/records", response_class=HTMLResponse)
def records_page(
    request: Request,
    show_all: int = 0,
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Раздел внесения и просмотра сведений об академических задолженностях."""
    with db_session() as db:
        ctx = _records_context(db, show_all=bool(show_all))
    return _render(request, "admin/records.html", user, active_section="records", **ctx)


@router.post("/records/add", response_class=HTMLResponse)
def records_add(
    request: Request,
    discipline: str = Form(...),
    attempt_number: int = Form(...),
    total_students: int = Form(...),
    failed_students: int = Form(...),
    term: int = Form(0),
    period_label: str = Form(""),
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Вносит сведения о результатах попытки по дисциплине вручную."""
    with db_session() as db:
        normalizer = DisciplineNormalizer(db)
        canonical = normalizer.to_canonical(discipline)
        message, message_type = "", "info"
        if failed_students > total_students:
            message, message_type = (
                "Число не сдавших не может превышать общее число студентов",
                "error",
            )
        else:
            FailureCountRepository.add(
                db,
                discipline_canonical=canonical,
                discipline_raw=discipline,
                attempt_number=attempt_number,
                total_students=total_students,
                failed_students=failed_students,
                term=term,
                source=SOURCE_MANUAL,
                period_label=period_label,
            )
            message = f"Сведения внесены: {canonical}, попытка {attempt_number}"
            message_type = "success"

        if RetakeRepository.count(db) > 0 and ExcelParser().get_excel_files():
            _sync_retakes(db)

        ctx = _records_context(db, show_all=True, message=message, message_type=message_type)
    return _render(request, "admin/records.html", user, active_section="records", **ctx)


@router.post("/records/upload", response_class=HTMLResponse)
async def records_upload(
    request: Request,
    file: UploadFile = File(...),
    default_discipline: str = Form(""),
    default_period: str = Form(""),
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Загружает CSV-ведомость и агрегирует её в сведения о задолженностях."""
    message, message_type = "", "info"
    with db_session() as db:
        if not file.filename or not file.filename.lower().endswith(".csv"):
            message, message_type = "Принимаются только файлы формата CSV", "error"
        else:
            try:
                normalizer = DisciplineNormalizer(db)
                parser = StatementCsvParser(normalizer)
                result = parser.parse(
                    await file.read(),
                    default_discipline=default_discipline,
                    default_period=default_period,
                )
                for row in result.rows:
                    FailureCountRepository.add(
                        db,
                        discipline_canonical=row.discipline_canonical,
                        discipline_raw=row.discipline_raw,
                        attempt_number=row.attempt_number,
                        total_students=row.total_students,
                        failed_students=row.failed_students,
                        term=row.term,
                        source=SOURCE_STATEMENT,
                        period_label=row.period_label,
                    )
                message = (
                    f"Ведомость обработана ({result.detected_format}). "
                    f"Строк в файле: {result.source_rows}, внесено записей: {len(result.rows)}"
                )
                message_type = "success"
            except StatementCsvError as error:
                message, message_type = f"Ошибка разбора ведомости: {error}", "error"
            except Exception as error:  # noqa: BLE001
                message, message_type = f"Ошибка: {error}", "error"

        if RetakeRepository.count(db) > 0 and ExcelParser().get_excel_files():
            _sync_retakes(db)

        ctx = _records_context(db, show_all=True, message=message, message_type=message_type)
    return _render(request, "admin/records.html", user, active_section="records", **ctx)


@router.post("/records/upload-template", response_class=HTMLResponse)
async def records_upload_template(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Обновляет эталонный перечень дисциплин (без переобучения модели)."""
    from pathlib import Path

    message, message_type = "", "info"
    if not file.filename:
        message, message_type = "Файл не выбран", "error"
    else:
        suffix = file.filename.lower().rsplit(".", 1)[-1] if "." in file.filename else ""
        if suffix not in ("csv", "xlsx", "xls"):
            message, message_type = "Принимаются файлы CSV, XLSX, XLS", "error"
        else:
            temp_dir = BASE_DIR / "data" / "input" / "stats_uploads"
            temp_dir.mkdir(parents=True, exist_ok=True)
            temp_path = temp_dir / f"upload.{suffix}"
            temp_path.write_bytes(await file.read())
            try:
                result = save_stats_template(temp_path)
                message = f"Перечень дисциплин обновлён: {result['discipline_count']} дисциплин"
                message_type = "success"
            except StatsValidationError as error:
                message, message_type = f"Ошибка валидации: {error}", "error"
            except Exception as error:  # noqa: BLE001
                message, message_type = f"Ошибка обработки: {error}", "error"
            finally:
                if temp_path.exists():
                    temp_path.unlink()

    with db_session() as db:
        ctx = _records_context(db, show_all=False, message=message, message_type=message_type)
    return _render(request, "admin/records.html", user, active_section="records", **ctx)


@router.post("/records/delete-all", response_class=HTMLResponse)
def records_delete_all(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Удаляет все внесённые сведения о задолженностях."""
    with db_session() as db:
        FailureCountRepository.clear_all(db)
        if RetakeRepository.count(db) > 0 and ExcelParser().get_excel_files():
            _sync_retakes(db)
        ctx = _records_context(
            db, show_all=False,
            message="Все сведения удалены", message_type="success",
        )
    return _render(request, "admin/records.html", user, active_section="records", **ctx)


@router.post("/records/{count_id}/delete")
def records_delete(count_id: int, user: User = Depends(require_admin)) -> RedirectResponse:
    """Удаляет одну запись сведений о задолженностях."""
    with db_session() as db:
        FailureCountRepository.delete(db, count_id)
    return RedirectResponse(url="/admin/records?show_all=1", status_code=303)


@router.get("/records/template/{kind}")
def records_template(kind: str, user: User = Depends(require_admin)) -> FileResponse:
    """Отдаёт CSV-шаблон ведомости."""
    file_name = (
        "vedomost_template_per_student.csv"
        if kind == "students"
        else "vedomost_template_aggregated.csv"
    )
    path = BASE_DIR / "data" / file_name
    return FileResponse(path, filename=file_name, media_type="text/csv")


# ---------------------------------------------------------------------------
# Раздел «Динамика отчислений».
# ---------------------------------------------------------------------------

@router.get("/analytics", response_class=HTMLResponse)
def analytics_page(
    request: Request,
    discipline: str = "",
    attempt_number: int = 2,
    user: User = Depends(require_admin),
) -> HTMLResponse:
    """Отчёт о динамике отчислений по дисциплине и попытке."""
    with db_session() as db:
        stats = analytics_service.collect_discipline_stats(db)
        disciplines = [s.discipline for s in stats]
        periods: list[dict] = []
        png_name = None
        if discipline:
            periods = analytics_service.dynamics_by_period(db, discipline, attempt_number)
            png_name = analytics_service.render_dynamics_png(discipline, periods, attempt_number)

    return _render(
        request, "admin/analytics.html", user,
        active_section="analytics", stats=stats, disciplines=disciplines,
        selected_discipline=discipline, selected_attempt=attempt_number,
        periods=periods, png_name=png_name,
        attempt_labels=analytics_service.ATTEMPT_LABELS,
    )


@router.get("/analytics/chart/{file_name}")
def analytics_chart(file_name: str, user: User = Depends(require_admin)) -> FileResponse:
    """Отдаёт сгенерированный PNG-график динамики отчислений."""
    return FileResponse(OUTPUT_DIR / file_name, media_type="image/png")


# ---------------------------------------------------------------------------
# Раздел «Переобучение модели».
# ---------------------------------------------------------------------------

@router.get("/model", response_class=HTMLResponse)
def model_page(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """Раздел переобучения прогнозной модели."""
    return _render(
        request, "admin/model.html", user,
        active_section="model", summary=None, metrics=None,
        message="", message_type="info",
    )


@router.post("/model/retrain", response_class=HTMLResponse)
def model_retrain(request: Request, user: User = Depends(require_admin)) -> HTMLResponse:
    """
    Полный цикл переобучения модели.

    Формирует обучающий датасет из всех накопленных сведений и эталонного
    перечня дисциплин, затем переобучает модель и обновляет действующий
    экземпляр классификатора. Старые данные при этом не теряются — датасет
    собирается по всей накопленной истории.
    """
    message, message_type, summary, metrics = "", "info", None, None
    with db_session() as db:
        try:
            summary = build_training_dataset(db)
        except FileNotFoundError as error:
            message, message_type = str(error), "error"
        except Exception as error:  # noqa: BLE001
            message, message_type = f"Ошибка формирования датасета: {error}", "error"

    if summary is not None:
        try:
            from app.services import risk_classifier as rc_module

            new_clf = rc_module.RiskClassifier()
            rc_module.risk_classifier = new_clf
            m = new_clf.metrics
            metrics = {
                "accuracy": m.accuracy, "precision": m.precision,
                "recall": m.recall, "f1": m.f1, "roc_auc": m.roc_auc,
                "n_train": m.n_train, "n_test": m.n_test,
            }
            message = (
                f"Модель переобучена. Размер датасета: {summary['dataset_rows']} строк, "
                f"дисциплин с реальными данными: {summary['real_data_count']}. "
                f"Точность: {m.accuracy}, F1: {m.f1}, AUC: {m.roc_auc}."
            )
            message_type = "success"
        except Exception as error:  # noqa: BLE001
            message, message_type = f"Датасет собран, но переобучение не удалось: {error}", "error"

    return _render(
        request, "admin/model.html", user,
        active_section="model", summary=summary, metrics=metrics,
        message=message, message_type=message_type,
    )
