"""
Публичные маршруты для студентов.

Назначение модуля
-----------------
Содержит только общедоступную часть сервиса, не требующую входа:
- главная страница для студентов;
- страница выбора способа поиска;
- поиск пересдач по учебной группе;
- поиск пересдач по PDF-выписке о задолженностях с оценкой риска
  отчисления через Random Forest.

Управление данными (загрузка файлов, статистика, ввод несдавших,
синонимы, аналитика) вынесено в админ-панель ``/admin`` и рабочую панель
сотрудника ``/staff`` и здесь недоступно.
"""

from typing import Iterable

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.core.config import BASE_DIR, STATEMENT_DIR
from app.services.debt_extractor import DebtExtractor
from app.services.discipline_normalizer import DisciplineNormalizer
from app.services.discipline_risk import DisciplineRiskClassifier
from app.services.excel_parser import ExcelParser
from app.services.data_normalizer import DataNormalizer
from app.services.group_search import GroupSearch
from app.services.retake_matcher import RetakeMatcher
from app.services.statement_parser import StatementParser
from app.storage.retake_repository import RetakeRepository
from app.utils.db import db_session


router = APIRouter(prefix="/files", tags=["public"])
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


STAGE_TABS: list[dict] = [
    {"key": "main", "title": "Основная"},
    {"key": "secondary", "title": "Вторичная"},
    {"key": "commission", "title": "Комиссия"},
]


def _render(request: Request, template: str, **context) -> HTMLResponse:
    """Унифицированный рендер HTML-шаблонов."""
    return templates.TemplateResponse(request=request, name=template, context=context)


def _retake_to_dict(record) -> dict:
    """Преобразует ORM-объект записи в словарь для шаблонов."""
    stage = record.attempt_stage or "secondary"
    if stage == "primary":
        stage = "secondary"

    groups_normalized = record.groups_normalized or ""
    groups_list = [g.strip() for g in str(groups_normalized).split(",") if g.strip()]

    return {
        "id": record.id,
        "discipline": record.discipline,
        "teacher": record.teacher,
        "groups": record.groups_raw or "",
        "groups_normalized": groups_normalized,
        "groups_list": groups_list,
        "retake_type": record.retake_type or "",
        "attempt_stage": stage,
        "attempt_number": record.attempt_number,
        "date": record.date_raw or "",
        "event_date": record.event_date,
        "days_left": record.days_left,
        "time": record.time_raw or "",
        "room": record.room or "",
        "consultation_date": record.consultation_date_raw or "",
        "consultation_time": record.consultation_time_raw or "",
        "consultation_room": record.consultation_room or "",
        "risk_score": record.risk_score,
        "risk_level": record.risk_level or "",
        "discipline_difficulty": record.discipline_difficulty,
        "discipline_code": record.discipline_code,
        "discipline_credits": record.discipline_credits,
        "historical_failure_rate": record.historical_failure_rate,
        "failure_probability": record.failure_probability,
        "predicted_final_result": record.predicted_final_result,
        "source_file": record.source_file or "",
        "sheet_name": record.sheet_name or "",
    }


def _ensure_loaded(db) -> None:
    """Если БД пуста, но Excel-файлы есть, пересобирает данные."""
    if RetakeRepository.count(db) == 0 and ExcelParser().get_excel_files():
        from app.services.real_failure_rates import real_failure_rates

        rows = ExcelParser().parse_all_files()
        normalized = DataNormalizer.normalize_rows(rows, real_rates=real_failure_rates(db))
        RetakeRepository.clear_all(db)
        RetakeRepository.save_many(db, normalized)


def _has_consultation(records: Iterable[dict]) -> bool:
    """Проверяет, есть ли в выборке информация о консультациях."""
    return any(
        r.get("consultation_date") or r.get("consultation_time") or r.get("consultation_room")
        for r in records
    )


def _flatten_statement_results(statement_results: list[dict]) -> list[dict]:
    """Превращает результат поиска по выписке в плоский список строк."""
    rows: list[dict] = []
    for item in statement_results:
        if not item.get("matches"):
            rows.append(
                {
                    "attempt_stage": "secondary",
                    "retake_type": "",
                    "attempt_number": None,
                    "discipline": item.get("discipline", ""),
                    "debt_type": item.get("debt_type", ""),
                    "status": item.get("status", ""),
                    "teacher": "",
                    "groups": "",
                    "groups_normalized": "",
                    "groups_list": [],
                    "date": "",
                    "event_date": None,
                    "days_left": None,
                    "risk_level": "",
                    "risk_score": None,
                    "discipline_difficulty": None,
                    "discipline_code": None,
                    "discipline_credits": None,
                    "historical_failure_rate": None,
                    "failure_probability": None,
                    "predicted_final_result": None,
                    "time": "",
                    "room": "Информация о пересдаче пока не найдена",
                    "consultation_date": "",
                    "consultation_time": "",
                    "consultation_room": "",
                    "source_file": "",
                    "sheet_name": "",
                    "not_found": True,
                }
            )
            continue

        for match in item["matches"]:
            row = dict(match)
            row["discipline"] = item.get("discipline", match.get("discipline", ""))
            row["debt_type"] = item.get("debt_type", "")
            row["status"] = item.get("status", "")
            row["not_found"] = False
            rows.append(row)

    return RetakeMatcher.sort_records(rows)


@router.get("/", response_class=HTMLResponse)
def home_page(request: Request) -> HTMLResponse:
    """Главная страница для студентов."""
    return _render(request, "index.html", message="", message_type="info")


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request) -> HTMLResponse:
    """Страница выбора способа поиска."""
    return _render(request, "search.html")


@router.get("/search-by-group", response_class=HTMLResponse)
def search_by_group(request: Request, group: str) -> HTMLResponse:
    """Поиск пересдач по учебной группе."""
    with db_session() as db:
        _ensure_loaded(db)
        records = [_retake_to_dict(r) for r in RetakeRepository.get_all(db)]
        result = GroupSearch.find_by_group(records, group)
        grouped = RetakeMatcher.group_records_by_stage(result)

        return _render(
            request,
            "results.html",
            search_type="group",
            query=group,
            total_records=len(result),
            records=result,
            records_by_stage=grouped,
            stage_tabs=STAGE_TABS,
            disciplines=[],
            statement_group="",
            markers=[],
            show_consultation=_has_consultation(result),
            statement_results=[],
            discipline_risks=[],
        )


@router.post("/search-by-statement", response_class=HTMLResponse)
async def search_by_statement(request: Request, file: UploadFile = File(...)) -> HTMLResponse:
    """
    Поиск пересдач по PDF-выписке студента.

    Дополнительно — классификация риска отчисления по каждой дисциплине
    через обученный Random Forest. Названия дисциплин из выписки
    приводятся к каноническому виду через справочник синонимов, чтобы
    разные написания одной дисциплины не считались разными предметами.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="Файл не выбран")
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Поддерживается только PDF")

    save_path = STATEMENT_DIR / file.filename
    file_bytes = await file.read()
    save_path.write_bytes(file_bytes)

    statement_text = StatementParser.parse_statement(save_path)
    debts_data = DebtExtractor.extract_debts(statement_text)

    with db_session() as db:
        _ensure_loaded(db)

        normalizer = DisciplineNormalizer(db)
        for debt in debts_data["debts"]:
            if debt.get("discipline"):
                debt["discipline"] = normalizer.to_canonical(debt["discipline"])
        debts_data["disciplines"] = [
            normalizer.to_canonical(name) for name in debts_data.get("disciplines", [])
        ]

        records = [_retake_to_dict(r) for r in RetakeRepository.get_all(db)]

        statement_results = RetakeMatcher.build_statement_results(
            records=records,
            debts=debts_data["debts"],
            group=debts_data["group"],
        )

        from app.services.real_failure_rates import real_failure_rates

        real_rates = real_failure_rates(db)
        discipline_risks = [
            risk.to_dict()
            for risk in DisciplineRiskClassifier.classify_many(
                debts_data["debts"], real_rates=real_rates
            )
        ]

        flat_rows = _flatten_statement_results(statement_results)
        grouped = RetakeMatcher.group_records_by_stage(flat_rows)
        total_matches = sum(len(item["matches"]) for item in statement_results)

        show_consultation = any(
            match.get("consultation_date") or match.get("consultation_time") or match.get("consultation_room")
            for item in statement_results
            for match in item["matches"]
        )

        return _render(
            request,
            "results.html",
            search_type="statement",
            query="выписка о задолженностях",
            total_records=total_matches,
            records=flat_rows,
            records_by_stage=grouped,
            stage_tabs=STAGE_TABS,
            disciplines=debts_data["disciplines"],
            statement_group=debts_data["group"],
            markers=debts_data["markers"],
            show_consultation=show_consultation,
            statement_results=statement_results,
            discipline_risks=discipline_risks,
        )
