"""
Классификация риска отчисления для дисциплин из выписки студента.

Двухуровневая модель:

1. Random Forest даёт P(не закроет текущую попытку) — обучен на data/history.csv.

2. Регламентное произведение:
   По уставу вуза студент отчисляется ТОЛЬКО после провала комиссии (попытки 3).
   Значит риск отчисления = произведение P(провала) по всем оставшимся попыткам:

       P(отчисление | попытка = a) = ∏ P(провала_k) для k = a..3

   Это значит:
   - На попытке 1 (сессия): P_отч = p1 × p2 × p3 (надо провалить все 3)
   - На попытке 2 (пересдача): P_отч = p2 × p3 (надо провалить ещё 2)
   - На попытке 3 (комиссия): P_отч = p3 (один провал = отчисление)
"""

from dataclasses import dataclass

from app.services.risk_classifier import risk_classifier


# Маппинг статуса задолженности из выписки в номер попытки.
# По регламенту: «неявка» и «неудовлетворительно/не зачтено» = студент уже
# использовал ≥ 1 попытку. На момент выписки он ИДЁТ на следующую попытку.
# Минимальная следующая попытка — вторая (первичная пересдача).
_STATUS_TO_ATTEMPT: dict[str, int] = {
    "неявка": 2,
    "неудовлетворительно": 2,
    "не зачтено": 2,
}


# Пороги вероятности отчисления — три уровня.
# Категории определяются по итоговому P(отчисления):
#   Пороги подобраны по фактическому распределению вероятности
#   провала первой попытки (P1) среди дисциплин:
#   низкий   — < 0.15
#   средний  — 0.15..0.27
#   высокий  — >= 0.27
_RISK_THRESHOLDS: tuple[tuple[float, str], ...] = (
    (0.27, "высокий"),
    (0.15, "средний"),
    (0.00, "низкий"),
)


def _risk_category(expulsion_probability: float) -> str:
    """
    Risk category.

    Аргументы:
        expulsion_probability: параметр функции.

    Возвращает:
        Результат работы функции.
    """
    for threshold, category in _RISK_THRESHOLDS:
        if expulsion_probability >= threshold:
            return category
    return "низкий"


@dataclass(frozen=True)
class DisciplineRisk:
    """Результат классификации одной задолженности студента."""

    discipline: str
    debt_type: str
    status: str
    attempt_number: int
    # Вероятность провалить ТЕКУЩУЮ попытку (от Random Forest).
    failure_probability: float
    # Вероятность дойти до отчисления (произведение по оставшимся попыткам).
    expulsion_probability: float
    risk_category: str
    historical_failure_rate: float
    discipline_code: int
    discipline_credits: int
    predicted_final_result: int

    def to_dict(self) -> dict:
        """
        To dict.

        Возвращает:
            Результат работы функции.
        """
        return {
            "discipline": self.discipline,
            "debt_type": self.debt_type,
            "status": self.status,
            "attempt_number": self.attempt_number,
            "failure_probability": self.failure_probability,
            "expulsion_probability": self.expulsion_probability,
            "risk_category": self.risk_category,
            "historical_failure_rate": self.historical_failure_rate,
            "discipline_code": self.discipline_code,
            "discipline_credits": self.discipline_credits,
            "predicted_final_result": self.predicted_final_result,
        }


_CATEGORY_RANK: dict[str, int] = {
    "высокий": 0,
    "средний": 1,
    "низкий": 2,
}


class DisciplineRiskClassifier:
    """Классификатор риска отчисления для дисциплин из выписки."""

    @staticmethod
    def _compute_expulsion_probability(
        discipline: str,
        term: int,
        current_attempt: int,
    ) -> tuple[float, float]:
        """
        Считает (P(провала текущей попытки), P(отчисления)).

        P(провала текущей попытки) берётся из модели для конкретной
        попытки. P(отчисления) — это безусловная историческая доля
        студентов данной дисциплины, не закрывших задолженность ни на
        одной из попыток (то есть доля, дошедшая до отчисления). Она
        опирается на HistoricalFailureRate дисциплины и убывает с ростом
        номера уже пройденной попытки: чем дальше студент продвинулся без
        провала, тем ниже его остаточный риск.
        """
        prediction = risk_classifier.predict(
            discipline=discipline,
            term=term,
            attempt_number=current_attempt,
        )
        current_failure = prediction.failure_probability

        # Историческая доля провала первой попытки — база риска дисциплины.
        base_rate = prediction.historical_failure_rate or current_failure

        # Доля, доходящая до отчисления, — это база, «прореженная» по
        # оставшимся попыткам. Каждая последующая попытка отсеивает часть,
        # поэтому остаточная вероятность отчисления уменьшается с номером
        # текущей попытки.
        remaining = max(0, 3 - current_attempt) + 1
        expulsion = base_rate * (0.70 ** (3 - remaining))

        expulsion = max(0.0, min(1.0, expulsion))
        return current_failure, expulsion

    @staticmethod
    def classify(debt: dict, term: int = 2, real_rates: dict | None = None) -> DisciplineRisk:
        """
        Классифицирует риск по одной задолженности.

        Аргументы:
            debt: словарь с полями discipline / debt_type / status.
            term: семестр для признаков модели.
            real_rates: необязательный словарь «нормализованное название
                дисциплины → реальная доля провала», полученный из
                введённых кафедрой данных. Если по дисциплине есть
                реальная доля, она используется как основа цвета риска
                вместо синтетической исторической доли модели. Благодаря
                этому свежие данные сразу меняют цвет.

        Возвращает:
            Результат классификации :class:`DisciplineRisk`.
        """
        discipline = str(debt.get("discipline", ""))
        debt_type = str(debt.get("debt_type", ""))
        status_raw = str(debt.get("status", ""))
        status = status_raw.lower().strip()

        attempt_number = _STATUS_TO_ATTEMPT.get(status, 2)

        # Берём базовые признаки для текущей попытки (нужны для других полей).
        base = risk_classifier.predict(
            discipline=discipline,
            term=term,
            attempt_number=attempt_number,
        )

        # Считаем P(провала текущей попытки) и P(отчисления).
        failure_probability, expulsion_probability = (
            DisciplineRiskClassifier._compute_expulsion_probability(
                discipline=discipline,
                term=term,
                current_attempt=attempt_number,
            )
        )

        # Основа для цвета риска: реальная доля провала, если кафедра
        # ввела данные по этой дисциплине, иначе — синтетическая.
        effective_rate = base.historical_failure_rate
        if real_rates:
            from app.services.discipline_normalizer import normalize_key

            real = real_rates.get(normalize_key(discipline))
            if real is not None:
                effective_rate = real

        return DisciplineRisk(
            discipline=discipline,
            debt_type=debt_type,
            status=status_raw,
            attempt_number=attempt_number,
            failure_probability=round(failure_probability, 3),
            expulsion_probability=round(expulsion_probability, 3),
            risk_category=_risk_category(effective_rate),
            historical_failure_rate=effective_rate,
            discipline_code=base.discipline_code,
            discipline_credits=base.discipline_credits,
            predicted_final_result=base.predicted_final_result,
        )

    @classmethod
    def classify_many(
        cls, debts: list[dict], term: int = 2, real_rates: dict | None = None
    ) -> list[DisciplineRisk]:
        """Классифицирует все задолженности и сортирует от опасных к безопасным."""
        classified = [cls.classify(debt, term=term, real_rates=real_rates) for debt in debts]
        return sorted(
            classified,
            key=lambda item: (
                _CATEGORY_RANK.get(item.risk_category, 99),
                -item.expulsion_probability,
                item.discipline,
            ),
        )
