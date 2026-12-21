import re
from calendar import monthrange
from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from pydantic_core import PydanticCustomError
from sqlalchemy import Select, func, select

from app.models.transaction import Transaction, TransactionType

MONTH_PATTERN = re.compile(r"^\d{4}-\d{2}$")


def validate_month_shape(value: str) -> str:
    """Keep FastAPI's query validation message in Rioplatense Spanish."""
    if not MONTH_PATTERN.fullmatch(value):
        raise PydanticCustomError("month_format", "El mes debe tener formato YYYY-MM")
    return value


def parse_month_bounds(month: str) -> tuple[date, date]:
    try:
        parsed = datetime.strptime(month, "%Y-%m")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="El mes debe tener formato YYYY-MM",
        ) from exc

    month_start = date(parsed.year, parsed.month, 1)
    month_end = date(parsed.year, parsed.month, monthrange(parsed.year, parsed.month)[1])
    return month_start, month_end


def build_expense_summary_query(*, user_id: UUID) -> Select:
    """Base aggregation: one row per currency/type, before the shared list filters."""
    return (
        select(
            Transaction.currency,
            Transaction.type,
            func.coalesce(func.sum(Transaction.amount), 0).label("total"),
        )
        .select_from(Transaction)
        .where(
            Transaction.user_id == user_id,
            Transaction.affects_balance.is_(True),
            Transaction.type.in_([TransactionType.income, TransactionType.expense]),
        )
        .group_by(Transaction.currency, Transaction.type)
    )


def pivot_expense_summary(rows: list[Any]) -> dict[str, dict[str, float]]:
    totals: dict[str, dict[str, float]] = {}
    for currency, transaction_type, total in rows:
        entry = totals.setdefault(currency, {"income": 0.0, "expenses": 0.0, "balance": 0.0})
        amount = float(total or 0)
        if transaction_type == TransactionType.income:
            entry["income"] += amount
        elif transaction_type == TransactionType.expense:
            entry["expenses"] += amount

    for entry in totals.values():
        entry["income"] = round(entry["income"], 2)
        entry["expenses"] = round(entry["expenses"], 2)
        entry["balance"] = round(entry["income"] - entry["expenses"], 2)
        if entry["balance"] == 0:
            entry["balance"] = 0.0

    return {currency: totals[currency] for currency in sorted(totals)}
