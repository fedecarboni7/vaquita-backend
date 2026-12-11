from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, String, and_, func, literal, select

from app.agent.schemas import QuerySpec
from app.models.account import Account
from app.models.category import Category
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction, TransactionType

_GROUPED_VALUES = {"category", "subcategory", "account", "day_of_week"}

_MONTH_NAMES = {
    1: "enero",
    2: "febrero",
    3: "marzo",
    4: "abril",
    5: "mayo",
    6: "junio",
    7: "julio",
    8: "agosto",
    9: "septiembre",
    10: "octubre",
    11: "noviembre",
    12: "diciembre",
}

_WEEKDAY_NAMES = {
    1: "lunes",
    2: "martes",
    3: "miércoles",
    4: "jueves",
    5: "viernes",
    6: "sábado",
    7: "domingo",
}


def resolve_period(
    period: str | None,
    date_from: str | None,
    date_to: str | None,
    today: date,
) -> tuple[date | None, date | None, str]:
    """Resolve a period enum to inclusive start/end dates and a Spanish label.

    ``all_time`` returns no bounds, meaning the query is not restricted by date.
    """
    if period is None or period == "this_month":
        return today.replace(day=1), today, "este mes"

    if period == "last_month":
        last_day_previous_month = today.replace(day=1) - timedelta(days=1)
        return last_day_previous_month.replace(day=1), last_day_previous_month, "el mes pasado"

    if period == "last_30_days":
        return today - timedelta(days=29), today, "los últimos 30 días"

    if period == "this_year":
        return date(today.year, 1, 1), today, "este año"

    if period == "all_time":
        return None, None, "en todo el historial"

    if period == "custom":
        if not date_from or not date_to:
            raise ValueError("custom period requires date_from and date_to")
        try:
            start = date.fromisoformat(date_from)
            end = date.fromisoformat(date_to)
        except ValueError as exc:
            raise ValueError("custom period requires valid ISO dates") from exc
        if start > end:
            raise ValueError("date_from must be before date_to")
        return start, end, f"del {_format_date(start)} al {_format_date(end)}"

    raise ValueError(f"unknown period: {period}")


def build_query_statement(
    spec: QuerySpec,
    user_id: UUID,
    start: date | None,
    end: date | None,
    resolved_filters: Mapping[str, UUID] | None = None,
) -> Select:
    """Build a user-scoped aggregation statement. The LLM never writes SQL."""
    resolved_filters = resolved_filters or {}
    if spec.group_by == "category" and spec.category_scope == "unused":
        return _build_unused_categories_statement(spec, user_id, start, end, resolved_filters)
    return _build_transaction_statement(spec, user_id, start, end, resolved_filters)


def _transaction_conditions(
    spec: QuerySpec,
    user_id: UUID,
    start: date | None,
    end: date | None,
) -> list[Any]:
    conditions = [
        Transaction.user_id == user_id,
        Transaction.type == TransactionType(spec.tx_type),
        Transaction.affects_balance.is_(True),
    ]
    if start is not None:
        conditions.append(Transaction.expense_date >= start)
    if end is not None:
        conditions.append(Transaction.expense_date <= end)
    if spec.currency is not None:
        conditions.append(Transaction.currency == spec.currency)
    return conditions


def _build_transaction_statement(
    spec: QuerySpec,
    user_id: UUID,
    start: date | None,
    end: date | None,
    resolved_filters: Mapping[str, UUID],
) -> Select:
    value_expression = _metric_expression(spec)
    value = value_expression.label("value")
    label_expression = _label_expression(spec)
    label = label_expression.label("label")

    group_by_currency = spec.metric in {"sum", "avg"} or (spec.metric == "count" and spec.currency is not None)
    if group_by_currency:
        currency_expression = Transaction.currency
        currency = currency_expression.label("currency")
    else:
        currency_expression = None
        currency = literal(None, type_=String).label("currency")

    statement = select(label, currency, value).select_from(Transaction)

    if spec.group_by == "category":
        statement = statement.outerjoin(Category, Category.id == Transaction.category_id)
    elif spec.group_by == "subcategory":
        statement = statement.outerjoin(Subcategory, Subcategory.id == Transaction.subcategory_id)
    elif spec.group_by == "account":
        statement = statement.outerjoin(Account, Account.id == Transaction.account_id)

    statement = statement.where(*_transaction_conditions(spec, user_id, start, end))

    filter_columns = {
        "category_id": Transaction.category_id,
        "subcategory_id": Transaction.subcategory_id,
        "account_id": Transaction.account_id,
    }
    for filter_name, column in filter_columns.items():
        filter_value = resolved_filters.get(filter_name)
        if filter_value is not None:
            statement = statement.where(column == filter_value)

    group_columns = []
    if spec.group_by != "none":
        group_columns.append(label_expression)
    if currency_expression is not None:
        group_columns.append(currency_expression)
    if group_columns:
        statement = statement.group_by(*group_columns)

    if spec.group_by == "month":
        order_columns = [label.asc()]
        if currency_expression is not None:
            order_columns.append(currency.asc())
        statement = statement.order_by(*order_columns)
    elif spec.group_by in _GROUPED_VALUES:
        ordering = value.asc() if spec.order == "asc" else value.desc()
        statement = statement.order_by(ordering, label.asc()).limit(spec.limit)
    elif currency_expression is not None:
        statement = statement.order_by(currency.asc())

    return statement


def _build_unused_categories_statement(
    spec: QuerySpec,
    user_id: UUID,
    start: date | None,
    end: date | None,
    resolved_filters: Mapping[str, UUID],
) -> Select:
    """Select the user's categories that have no matching transactions.

    The query starts from ``categories`` and joins the filtered transactions, so
    categories without movements are included instead of disappearing.
    """
    join_conditions = _transaction_conditions(spec, user_id, start, end)
    filter_columns = {
        "subcategory_id": Transaction.subcategory_id,
        "account_id": Transaction.account_id,
    }
    for filter_name, column in filter_columns.items():
        filter_value = resolved_filters.get(filter_name)
        if filter_value is not None:
            join_conditions.append(column == filter_value)

    label = Category.name.label("label")
    currency = literal(None, type_=String).label("currency")
    value = literal(0).label("value")

    statement = (
        select(label, currency, value)
        .select_from(Category)
        .outerjoin(Transaction, and_(Transaction.category_id == Category.id, *join_conditions))
        .where(
            Category.user_id == user_id,
            Category.type == spec.tx_type,
            Transaction.id.is_(None),
        )
    )

    category_id = resolved_filters.get("category_id")
    if category_id is not None:
        statement = statement.where(Category.id == category_id)

    return statement.order_by(Category.name.asc()).limit(spec.limit)


def format_query_result(spec: QuerySpec, rows: Sequence[Any], period_label: str) -> str:
    """Turn aggregation rows into a short Rioplatense Spanish answer."""
    if spec.group_by == "category" and spec.category_scope == "unused":
        return _format_unused_categories(spec, rows, period_label)

    if not rows:
        return f"No encontré movimientos de {_movement_noun(spec)} {period_label}."

    if spec.group_by == "none":
        return _format_single_value(spec, rows, period_label)
    if spec.group_by == "month":
        return _format_monthly(spec, rows, period_label)
    return _format_grouped(spec, rows, period_label)


def _metric_expression(spec: QuerySpec):
    if spec.metric == "count":
        return func.count(Transaction.id)
    if spec.metric == "avg":
        return func.avg(Transaction.amount)
    return func.sum(Transaction.amount)


def _label_expression(spec: QuerySpec):
    if spec.group_by == "category":
        return func.coalesce(Category.name, literal("Sin categoría"))
    if spec.group_by == "subcategory":
        return func.coalesce(Subcategory.name, literal("Sin subcategoría"))
    if spec.group_by == "account":
        return func.coalesce(Account.name, literal("Sin cuenta"))
    if spec.group_by == "month":
        return func.date_trunc(literal("month"), Transaction.expense_date)
    if spec.group_by == "day_of_week":
        return func.extract("isodow", Transaction.expense_date)
    return literal(None, type_=String)


def _format_date(value: date) -> str:
    return f"{value.day:02d}/{value.month:02d}/{value.year}"


def _format_money(value: Any, currency: str | None) -> str:
    prefix = "US$" if currency == "USD" else "$"
    amount = float(value or 0)
    formatted = f"{amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if formatted.endswith(",00"):
        formatted = formatted[:-3]
    return f"{prefix}{formatted}"


def _format_count(value: Any) -> str:
    count = int(value or 0)
    return f"{count} movimiento" if count == 1 else f"{count} movimientos"


def _movement_noun(spec: QuerySpec, plural: bool = True) -> str:
    if spec.tx_type == "income":
        return "ingresos" if plural else "ingreso"
    return "gastos" if plural else "gasto"


def _format_unused_categories(spec: QuerySpec, rows: Sequence[Any], period_label: str) -> str:
    noun = _movement_noun(spec)
    all_time = period_label == "en todo el historial"

    if not rows:
        if all_time:
            return f"No hay categorías de {noun} sin movimientos en todo el historial."
        return f"No hay categorías de {noun} sin movimientos {period_label}."

    labels = [str(_row_value(row, "label")) for row in rows]

    if len(labels) == 1:
        if all_time:
            return f"Todavía no usaste la categoría de {noun} {labels[0]}."
        return f"No usaste la categoría de {noun} {labels[0]} {period_label}."

    if all_time:
        intro = f"Todavía no usaste estas categorías de {noun}:"
    else:
        intro = f"No usaste estas categorías de {noun} {period_label}:"

    lines = [f"• {label}" for label in labels]
    return intro + "\n" + "\n".join(lines)


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:]


def _row_value(row: Any, key: str) -> Any:
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return mapping[key]
    return row[key]


def _value_text(spec: QuerySpec, value: Any, currency: str | None, *, show_currency: bool) -> str:
    if spec.metric == "count":
        return _format_count(value)
    formatted = _format_money(value, currency)
    if show_currency and currency:
        return f"{formatted} ({currency})"
    return formatted


def _measurement_prefix(spec: QuerySpec) -> str:
    if spec.metric == "count":
        return "Por cantidad de movimientos, "
    if spec.metric == "sum":
        return "Por monto, "
    return ""


def _single_value_phrase(spec: QuerySpec) -> str:
    if spec.metric == "avg":
        return f"tu {_movement_noun(spec, plural=False)} promedio por movimiento fue"
    if spec.tx_type == "income":
        return "recibiste"
    return "gastaste"


def _format_single_value(spec: QuerySpec, rows: Sequence[Any], period_label: str) -> str:
    prefix = _measurement_prefix(spec)
    period = _capitalize(period_label)
    if spec.metric == "count":
        count = int(_row_value(rows[0], "value") or 0)
        noun = _movement_noun(spec, plural=count != 1)
        return f"{prefix}{period.lower()} registraste {count} {noun}."

    values = [(_row_value(row, "currency"), _row_value(row, "value")) for row in rows]
    phrase = _single_value_phrase(spec)
    period_text = period.lower() if prefix else period
    if len(values) == 1:
        currency, value = values[0]
        return f"{prefix}{period_text} {phrase} {_format_money(value, currency)}."

    lines = [f"• {_format_money(value, currency)} ({currency})" for currency, value in values]
    return f"{prefix}{period_text} {phrase}:\n" + "\n".join(lines)


def _label_text(spec: QuerySpec, label: Any) -> str:
    if spec.group_by == "day_of_week":
        return _WEEKDAY_NAMES.get(int(label), str(label))
    return str(label)


def _single_group_sentence(
    spec: QuerySpec,
    label: str,
    value: str,
    period_label: str,
    *,
    descending: bool,
) -> str:
    direction = "más" if descending else "menos"
    adjective = "mayor" if descending else "menor"

    if spec.group_by == "category":
        if spec.metric == "count":
            return f"La categoría que {direction} usaste {period_label} fue {label}, con {value}."
        if spec.metric == "avg":
            noun = _movement_noun(spec, plural=False)
            return (
                f"La categoría con {adjective} {noun} promedio por movimiento {period_label} fue {label}, con {value}."
            )
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"La categoría en la que {direction} {verb} {period_label} fue {label}, con {value}."

    if spec.group_by == "subcategory":
        if spec.metric == "count":
            return f"La subcategoría que {direction} usaste {period_label} fue {label}, con {value}."
        if spec.metric == "avg":
            noun = _movement_noun(spec, plural=False)
            return (
                f"La subcategoría con {adjective} {noun} promedio por movimiento "
                f"{period_label} fue {label}, con {value}."
            )
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"La subcategoría en la que {direction} {verb} {period_label} fue {label}, con {value}."

    if spec.group_by == "account":
        if spec.metric == "count":
            return f"La cuenta que {direction} usaste {period_label} fue {label}, con {value}."
        if spec.metric == "avg":
            noun = _movement_noun(spec, plural=False)
            return f"La cuenta con {adjective} {noun} promedio por movimiento {period_label} fue {label}, con {value}."
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"La cuenta en la que {direction} {verb} {period_label} fue {label}, con {value}."

    if spec.group_by == "day_of_week":
        if spec.metric == "count":
            return f"El día en el que {direction} movimientos registraste {period_label} fue el {label}, con {value}."
        if spec.metric == "avg":
            noun = _movement_noun(spec, plural=False)
            return f"El día con {adjective} {noun} promedio {period_label} fue el {label}, con {value}."
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"El día en el que {direction} {verb} {period_label} fue el {label}, con {value}."

    return f"{_capitalize(period_label)}: {label}, {value}."


def _group_intro(spec: QuerySpec, period_label: str, *, descending: bool) -> str:
    direction = "más" if descending else "menos"
    adjective = "mayor" if descending else "menor"
    noun = _movement_noun(spec, plural=False)

    if spec.group_by == "category":
        if spec.metric == "count":
            return f"Las categorías que {direction} usaste {period_label}:"
        if spec.metric == "avg":
            return f"Las categorías con {adjective} {noun} promedio por movimiento {period_label}:"
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"Las categorías en las que {direction} {verb} {period_label}:"

    if spec.group_by == "subcategory":
        if spec.metric == "count":
            return f"Las subcategorías que {direction} usaste {period_label}:"
        if spec.metric == "avg":
            return f"Las subcategorías con {adjective} {noun} promedio por movimiento {period_label}:"
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"Las subcategorías en las que {direction} {verb} {period_label}:"

    if spec.group_by == "account":
        if spec.metric == "count":
            return f"Las cuentas que {direction} usaste {period_label}:"
        if spec.metric == "avg":
            return f"Las cuentas con {adjective} {noun} promedio por movimiento {period_label}:"
        verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
        return f"Las cuentas en las que {direction} {verb} {period_label}:"

    if spec.metric == "count":
        return f"Los días en los que {direction} movimientos registraste {period_label}:"
    if spec.metric == "avg":
        return f"Los días con {adjective} {noun} promedio {period_label}:"
    verb = "ingresaste" if spec.tx_type == "income" else "gastaste"
    return f"Los días en los que {direction} {verb} {period_label}:"


def _format_grouped(spec: QuerySpec, rows: Sequence[Any], period_label: str) -> str:
    currencies = {_row_value(row, "currency") for row in rows}
    show_currency = spec.metric in {"sum", "avg"} and len(currencies) > 1
    descending = spec.order == "desc"

    prepared = [
        (
            _label_text(spec, _row_value(row, "label")),
            _value_text(
                spec,
                _row_value(row, "value"),
                _row_value(row, "currency"),
                show_currency=show_currency,
            ),
        )
        for row in rows
    ]

    prefix = _measurement_prefix(spec)
    if len(prepared) == 1:
        label, value = prepared[0]
        sentence = _single_group_sentence(spec, label, value, period_label, descending=descending)
        if prefix:
            sentence = sentence[:1].lower() + sentence[1:]
        return f"{prefix}{sentence}"

    intro = _group_intro(spec, period_label, descending=descending)
    if prefix:
        intro = intro[:1].lower() + intro[1:]
    lines = [f"• {label}: {value}" for label, value in prepared]
    return f"{prefix}{intro}" + "\n" + "\n".join(lines)


def _format_monthly(spec: QuerySpec, rows: Sequence[Any], period_label: str) -> str:
    currencies = {_row_value(row, "currency") for row in rows}
    show_currency = spec.metric in {"sum", "avg"} and len(currencies) > 1

    if spec.metric == "count":
        title = f"Por cantidad de movimientos, tus {_movement_noun(spec)} por mes {period_label}:"
    elif spec.metric == "avg":
        title = f"En promedio por movimiento, tus {_movement_noun(spec)} por mes {period_label}:"
    else:
        title = f"Por monto, tus {_movement_noun(spec)} por mes {period_label}:"

    lines = []
    for row in rows:
        label = _row_value(row, "label")
        month_number = label.month if hasattr(label, "month") else int(label)
        month_name = _MONTH_NAMES.get(month_number, str(month_number))
        value = _value_text(
            spec,
            _row_value(row, "value"),
            _row_value(row, "currency"),
            show_currency=show_currency,
        )
        lines.append(f"• {month_name}: {value}")

    return title + "\n" + "\n".join(lines)
