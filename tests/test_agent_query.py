from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest

from app.agent.graph import _route_after_parse
from app.agent.nodes import run_query
from app.agent.schemas import ParseOutput, QuerySpec
from app.database import async_session_factory, engine
from app.models.account import Account
from app.models.category import Category
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction, TransactionType
from app.models.user import User
from app.routers.chat import AgentContext
from app.services.query_aggregations import build_query_statement, format_query_result, resolve_period
from app.services.reminder_recurrence import get_argentina_today


def _spec(**overrides) -> QuerySpec:
    values = {
        "metric": "sum",
        "tx_type": "expense",
        "group_by": "none",
        "period": "this_month",
    }
    values.update(overrides)
    return QuerySpec(**values)


def _rows(*rows: dict) -> list[dict]:
    return list(rows)


def test_resolve_period_this_month() -> None:
    start, end, label = resolve_period("this_month", None, None, date(2026, 12, 11))

    assert start == date(2026, 12, 1)
    assert end == date(2026, 12, 11)
    assert label == "este mes"


def test_resolve_period_last_month_crosses_year_boundary() -> None:
    start, end, label = resolve_period("last_month", None, None, date(2026, 1, 15))

    assert start == date(2025, 12, 1)
    assert end == date(2025, 12, 31)
    assert label == "el mes pasado"


def test_resolve_period_last_30_days_is_inclusive() -> None:
    start, end, label = resolve_period("last_30_days", None, None, date(2026, 12, 11))

    assert start == date(2026, 11, 12)
    assert end == date(2026, 12, 11)
    assert label == "los últimos 30 días"


def test_resolve_period_this_year() -> None:
    start, end, label = resolve_period("this_year", None, None, date(2026, 12, 11))

    assert start == date(2026, 1, 1)
    assert end == date(2026, 12, 11)
    assert label == "este año"


def test_resolve_period_custom_uses_iso_dates() -> None:
    start, end, label = resolve_period("custom", "2026-10-01", "2026-10-31", date(2026, 12, 11))

    assert start == date(2026, 10, 1)
    assert end == date(2026, 10, 31)
    assert label == "del 01/10/2026 al 31/10/2026"


def test_resolve_period_custom_rejects_missing_or_inverted_dates() -> None:
    with pytest.raises(ValueError):
        resolve_period("custom", None, "2026-10-31", date(2026, 12, 11))
    with pytest.raises(ValueError):
        resolve_period("custom", "2026-10-31", "2026-10-01", date(2026, 12, 11))


def test_resolve_period_all_time_has_no_bounds() -> None:
    start, end, label = resolve_period("all_time", None, None, date(2026, 12, 11))

    assert start is None
    assert end is None
    assert label == "en todo el historial"


def test_build_query_statement_always_scopes_to_user_period_type_and_balance() -> None:
    query = build_query_statement(_spec(), uuid4(), date(2026, 12, 1), date(2026, 12, 11))
    compiled = str(query)

    assert "transactions.user_id" in compiled
    assert "transactions.expense_date >=" in compiled
    assert "transactions.expense_date <=" in compiled
    assert "transactions.type" in compiled
    assert "transactions.affects_balance" in compiled


def test_sum_and_avg_always_group_by_transaction_currency() -> None:
    for metric in ("sum", "avg"):
        query = build_query_statement(_spec(metric=metric), uuid4(), date(2026, 12, 1), date(2026, 12, 11))
        compiled = str(query)

        assert "GROUP BY" in compiled
        assert "transactions.currency" in compiled.split("GROUP BY", 1)[1]


def test_count_without_currency_filter_does_not_group_by_currency() -> None:
    query = build_query_statement(_spec(metric="count"), uuid4(), date(2026, 12, 1), date(2026, 12, 11))
    compiled = str(query)

    assert "GROUP BY" not in compiled
    assert "transactions.currency" not in compiled


def test_count_with_currency_filter_groups_and_filters_by_currency() -> None:
    query = build_query_statement(
        _spec(metric="count", currency="USD"),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )
    compiled = str(query)

    assert "transactions.currency =" in compiled
    assert "transactions.currency" in compiled.split("GROUP BY", 1)[1]


def test_category_grouping_joins_categories_and_groups_by_label() -> None:
    query = build_query_statement(
        _spec(group_by="category"),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )
    compiled = str(query)

    assert "LEFT OUTER JOIN categories" in compiled
    assert "coalesce(categories.name" in compiled
    assert "GROUP BY" in compiled


def test_subcategory_and_account_grouping_use_outer_joins() -> None:
    subcategory_query = build_query_statement(
        _spec(group_by="subcategory"),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )
    account_query = build_query_statement(
        _spec(group_by="account"),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )

    assert "LEFT OUTER JOIN subcategories" in str(subcategory_query)
    assert "LEFT OUTER JOIN accounts" in str(account_query)


def test_month_grouping_uses_date_trunc_and_ignores_limit() -> None:
    query = build_query_statement(
        _spec(group_by="month", limit=1, order="desc"),
        uuid4(),
        date(2026, 1, 1),
        date(2026, 12, 11),
    )
    compiled = str(query)

    assert "date_trunc" in compiled
    assert "ORDER BY" in compiled
    assert "LIMIT" not in compiled


def test_grouped_queries_apply_order_and_limit() -> None:
    query = build_query_statement(
        _spec(group_by="category", order="asc", limit=3),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )
    compiled = str(query)

    assert "ORDER BY" in compiled
    assert "ASC" in compiled
    assert "LIMIT" in compiled


def test_all_time_statement_has_no_date_bounds() -> None:
    query = build_query_statement(_spec(period="all_time"), uuid4(), None, None)
    compiled = str(query)

    assert "transactions.expense_date" not in compiled
    assert "transactions.user_id" in compiled


def test_unused_categories_statement_starts_from_categories_with_left_join() -> None:
    query = build_query_statement(
        _spec(group_by="category", category_scope="unused"),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
    )
    compiled = str(query)

    assert "FROM categories" in compiled
    assert "LEFT OUTER JOIN transactions" in compiled
    assert "transactions.id IS NULL" in compiled
    assert "categories.user_id" in compiled
    assert "categories.type" in compiled
    assert "transactions.expense_date >=" in compiled
    assert "transactions.affects_balance" in compiled


def test_unused_categories_all_time_join_has_no_date_bounds() -> None:
    query = build_query_statement(
        _spec(group_by="category", category_scope="unused", period="all_time"),
        uuid4(),
        None,
        None,
    )
    compiled = str(query)

    assert "FROM categories" in compiled
    assert "LEFT OUTER JOIN transactions" in compiled
    assert "transactions.expense_date" not in compiled


def test_resolved_filters_are_applied_by_transaction_ids() -> None:
    category_id = uuid4()
    subcategory_id = uuid4()
    account_id = uuid4()

    query = build_query_statement(
        _spec(),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
        {
            "category_id": category_id,
            "subcategory_id": subcategory_id,
            "account_id": account_id,
        },
    )
    compiled = str(query)

    assert "transactions.category_id =" in compiled
    assert "transactions.subcategory_id =" in compiled
    assert "transactions.account_id =" in compiled


def test_subcategory_filter_works_without_category_filter() -> None:
    subcategory_id = uuid4()

    query = build_query_statement(
        _spec(),
        uuid4(),
        date(2026, 12, 1),
        date(2026, 12, 11),
        {"subcategory_id": subcategory_id},
    )
    compiled = str(query)

    assert "transactions.subcategory_id =" in compiled
    assert "transactions.category_id =" not in compiled


def test_format_single_sum_uses_es_ar_formatting() -> None:
    message = format_query_result(
        _spec(),
        _rows({"label": None, "currency": "ARS", "value": 1234.5}),
        "este mes",
    )

    assert message == "Por monto, este mes gastaste $1.234,50."


def test_format_single_count_states_count() -> None:
    message = format_query_result(
        _spec(metric="count"),
        _rows({"label": None, "currency": None, "value": 8}),
        "este mes",
    )

    assert message == "Por cantidad de movimientos, este mes registraste 8 gastos."


def test_format_single_avg_states_promedio() -> None:
    message = format_query_result(
        _spec(metric="avg"),
        _rows({"label": None, "currency": "ARS", "value": 100}),
        "este mes",
    )

    assert message == "Este mes tu gasto promedio por movimiento fue $100."


def test_format_multicurrency_never_mixes_amounts() -> None:
    message = format_query_result(
        _spec(),
        _rows(
            {"label": None, "currency": "ARS", "value": 180},
            {"label": None, "currency": "USD", "value": 25},
        ),
        "este mes",
    )

    assert "• $180 (ARS)" in message
    assert "• US$25 (USD)" in message
    assert "$205" not in message


def test_format_grouped_category_single_row() -> None:
    message = format_query_result(
        _spec(group_by="category", limit=1),
        _rows({"label": "Alimentación", "currency": "ARS", "value": 150}),
        "este mes",
    )

    assert message == "Por monto, la categoría en la que más gastaste este mes fue Alimentación, con $150."


def test_format_grouped_day_of_week_uses_spanish_names() -> None:
    message = format_query_result(
        _spec(group_by="day_of_week", limit=1),
        _rows({"label": 5, "currency": "ARS", "value": 100}),
        "este mes",
    )

    assert "viernes" in message
    assert "$100" in message


def test_format_month_grouping_lists_months() -> None:
    message = format_query_result(
        _spec(group_by="month", period="this_year"),
        _rows(
            {"label": datetime(2026, 1, 1), "currency": "ARS", "value": 100},
            {"label": datetime(2026, 2, 1), "currency": "ARS", "value": 200},
        ),
        "este año",
    )

    assert message == "Por monto, tus gastos por mes este año:\n• enero: $100\n• febrero: $200"


def test_format_empty_result_mentions_period() -> None:
    message = format_query_result(_spec(), [], "el mes pasado")

    assert message == "No encontré movimientos de gastos el mes pasado."


def test_format_unused_categories_all_time_lists_categories() -> None:
    message = format_query_result(
        _spec(group_by="category", category_scope="unused", period="all_time"),
        _rows(
            {"label": "Mascotas", "currency": None, "value": 0},
            {"label": "Viajes", "currency": None, "value": 0},
        ),
        "en todo el historial",
    )

    assert message == "Todavía no usaste estas categorías de gastos:\n• Mascotas\n• Viajes"


def test_format_unused_categories_in_period_does_not_say_nunca() -> None:
    message = format_query_result(
        _spec(group_by="category", category_scope="unused"),
        _rows({"label": "Viajes", "currency": None, "value": 0}),
        "este mes",
    )

    assert message == "No usaste la categoría de gastos Viajes este mes."
    assert "Todavía" not in message


def test_format_unused_categories_empty_message_differs_by_period() -> None:
    all_time = format_query_result(
        _spec(group_by="category", category_scope="unused", period="all_time"),
        [],
        "en todo el historial",
    )
    this_month = format_query_result(
        _spec(group_by="category", category_scope="unused"),
        [],
        "este mes",
    )

    assert all_time == "No hay categorías de gastos sin movimientos en todo el historial."
    assert this_month == "No hay categorías de gastos sin movimientos este mes."


def test_route_query_with_spec_goes_to_run_query() -> None:
    state = {"parse_output": ParseOutput(kind="query", query=_spec())}

    assert _route_after_parse(state) == "run_query"


def test_route_query_without_spec_goes_to_handle_chat() -> None:
    state = {"parse_output": ParseOutput(kind="query")}

    assert _route_after_parse(state) == "handle_chat"


async def test_run_query_reports_unknown_category_filter() -> None:
    ctx = AgentContext(
        expense_category_code_to_id={"e1": str(uuid4())},
        user_id=uuid4(),
        session=object(),
    )
    state = {
        "parse_output": ParseOutput(kind="query", query=_spec(category="e9")),
        "agent_context": ctx,
    }

    result = await run_query(state)

    assert result["response_type"] == "answer"
    assert "No encontré esa categoría" in result["messages"][0].content
    assert result["query_meta"]["query_status"] == "invalid"


async def test_run_query_without_spec_returns_friendly_message() -> None:
    result = await run_query({"parse_output": ParseOutput(kind="query")})

    assert result["response_type"] == "answer"
    assert "No entendí qué querés consultar" in result["messages"][0].content
    assert result["query_meta"]["query_status"] == "invalid"


async def _create_user() -> User:
    user = User(
        email=f"query-{uuid4()}@example.com",
        google_id=str(uuid4()),
        display_name="Query Test",
    )

    await engine.dispose()

    async with async_session_factory() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)

    return user


async def _create_account(user_id, name: str) -> Account:
    account = Account(user_id=user_id, name=name, currency="ARS")

    async with async_session_factory() as session:
        session.add(account)
        await session.commit()
        await session.refresh(account)

    return account


async def _create_category(user_id, name: str, category_type: str = "expense") -> Category:
    category = Category(user_id=user_id, name=name, type=category_type)

    async with async_session_factory() as session:
        session.add(category)
        await session.commit()
        await session.refresh(category)

    return category


async def _create_subcategory(user_id, category_id, name: str) -> Subcategory:
    subcategory = Subcategory(user_id=user_id, category_id=category_id, name=name)

    async with async_session_factory() as session:
        session.add(subcategory)
        await session.commit()
        await session.refresh(subcategory)

    return subcategory


async def _create_transaction(
    *,
    user_id,
    account_id,
    amount: float,
    transaction_type: TransactionType,
    expense_date: date,
    currency: str = "ARS",
    category_id=None,
    subcategory_id=None,
    account_destination_id=None,
    affects_balance: bool = True,
) -> Transaction:
    transaction = Transaction(
        user_id=user_id,
        account_id=account_id,
        amount=amount,
        currency=currency,
        type=transaction_type,
        expense_date=expense_date,
        description="test",
        category_id=category_id,
        subcategory_id=subcategory_id,
        account_destination_id=account_destination_id,
        affects_balance=affects_balance,
    )

    async with async_session_factory() as session:
        session.add(transaction)
        await session.commit()
        await session.refresh(transaction)

    return transaction


@pytest.mark.asyncio
async def test_run_query_scopes_and_aggregates_only_the_current_user() -> None:
    today = get_argentina_today()
    month_start = today.replace(day=1)

    first_user = await _create_user()
    second_user = await _create_user()

    first_account = await _create_account(first_user.id, "Efectivo")
    second_account = await _create_account(first_user.id, "Galicia")
    other_user_account = await _create_account(second_user.id, "Ajena")

    category = await _create_category(first_user.id, "Comida")
    subcategory = await _create_subcategory(first_user.id, category.id, "Delivery")

    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=100,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=category.id,
        subcategory_id=subcategory.id,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=second_account.id,
        amount=50,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=category.id,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=25,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        currency="USD",
        category_id=category.id,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=30,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=999,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        affects_balance=False,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=1000,
        transaction_type=TransactionType.income,
        expense_date=month_start,
    )
    await _create_transaction(
        user_id=first_user.id,
        account_id=first_account.id,
        amount=200,
        transaction_type=TransactionType.transfer,
        expense_date=month_start,
        account_destination_id=second_account.id,
    )
    await _create_transaction(
        user_id=second_user.id,
        account_id=other_user_account.id,
        amount=777,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=category.id,
    )

    async with async_session_factory() as session:
        ctx = AgentContext(
            account_codes={"Efectivo": "a1", "Galicia": "a2"},
            account_code_to_id={"a1": str(first_account.id), "a2": str(second_account.id)},
            expense_category_codes={"Comida": "e1"},
            expense_category_code_to_id={"e1": str(category.id)},
            expense_subcategory_codes={"e1": {"Delivery": "e1.1"}},
            expense_subcategory_code_to_id={"e1": {"e1.1": str(subcategory.id)}},
            user_id=first_user.id,
            session=session,
        )

        count_result = await run_query(
            {
                "parse_output": ParseOutput(kind="query", query=_spec(metric="count")),
                "agent_context": ctx,
            }
        )
        assert "4 gastos" in count_result["messages"][0].content
        assert "777" not in count_result["messages"][0].content
        assert count_result["query_meta"]["query_status"] == "ok"

        sum_result = await run_query(
            {
                "parse_output": ParseOutput(kind="query", query=_spec()),
                "agent_context": ctx,
            }
        )
        assert "• $180 (ARS)" in sum_result["messages"][0].content
        assert "• US$25 (USD)" in sum_result["messages"][0].content
        assert "777" not in sum_result["messages"][0].content

        category_result = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(group_by="category", limit=5),
                ),
                "agent_context": ctx,
            }
        )
        category_message = category_result["messages"][0].content
        assert "Comida" in category_message
        assert "Sin categoría" in category_message
        assert "$150" in category_message
        assert "777" not in category_message
        assert "999" not in category_message

        subcategory_result = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(subcategory="e1.1"),
                ),
                "agent_context": ctx,
            }
        )
        assert subcategory_result["messages"][0].content == "Por monto, este mes gastaste $100."


@pytest.mark.asyncio
async def test_category_scope_separates_used_unused_and_period_windows() -> None:
    today = get_argentina_today()
    month_start = today.replace(day=1)
    previous_month_date = month_start - timedelta(days=1)

    user = await _create_user()
    other_user = await _create_user()

    account = await _create_account(user.id, "Efectivo")
    other_user_account = await _create_account(other_user.id, "Ajena")

    several = await _create_category(user.id, "Varios")
    single = await _create_category(user.id, "Uno")
    previous_only = await _create_category(user.id, "Anterior")
    await _create_category(user.id, "Nunca")
    await _create_category(user.id, "Sueldo", category_type="income")

    other_user_used = await _create_category(other_user.id, "AjenaUsada")
    await _create_category(other_user.id, "AjenaSinUso")
    hidden = await _create_category(user.id, "Oculta")
    dollars = await _create_category(user.id, "Dolares")

    for _ in range(3):
        await _create_transaction(
            user_id=user.id,
            account_id=account.id,
            amount=10,
            transaction_type=TransactionType.expense,
            expense_date=month_start,
            category_id=several.id,
        )

    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=50,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=single.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=70,
        transaction_type=TransactionType.expense,
        expense_date=previous_month_date,
        category_id=previous_only.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=30,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=hidden.id,
        affects_balance=False,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=25,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        currency="USD",
        category_id=dollars.id,
    )
    await _create_transaction(
        user_id=other_user.id,
        account_id=other_user_account.id,
        amount=999,
        transaction_type=TransactionType.expense,
        expense_date=month_start,
        category_id=other_user_used.id,
    )

    async with async_session_factory() as session:
        ctx = AgentContext(user_id=user.id, session=session)

        least_used = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(metric="count", group_by="category", order="asc", limit=5),
                ),
                "agent_context": ctx,
            }
        )
        least_message = least_used["messages"][0].content
        assert "Uno" in least_message
        assert "Varios" in least_message
        assert "Dolares" in least_message
        assert "Anterior" not in least_message
        assert "Nunca" not in least_message
        assert "Ajena" not in least_message
        assert "Oculta" not in least_message
        assert least_message.index("Uno") < least_message.index("Varios")

        most_used = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(metric="count", group_by="category", order="desc", limit=5),
                ),
                "agent_context": ctx,
            }
        )
        most_message = most_used["messages"][0].content
        assert most_message.index("Varios") < most_message.index("Uno")

        unused_this_month = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(
                        metric="count",
                        group_by="category",
                        category_scope="unused",
                        period="this_month",
                        limit=10,
                    ),
                ),
                "agent_context": ctx,
            }
        )
        unused_month_message = unused_this_month["messages"][0].content
        assert "Anterior" in unused_month_message
        assert "Nunca" in unused_month_message
        assert "Oculta" in unused_month_message
        assert "Varios" not in unused_month_message
        assert "Uno" not in unused_month_message
        assert "Dolares" not in unused_month_message
        assert "Ajena" not in unused_month_message
        assert "Sueldo" not in unused_month_message
        assert "este mes" in unused_month_message

        unused_this_month_ars = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(
                        metric="count",
                        group_by="category",
                        category_scope="unused",
                        period="this_month",
                        currency="ARS",
                        limit=10,
                    ),
                ),
                "agent_context": ctx,
            }
        )
        unused_month_ars_message = unused_this_month_ars["messages"][0].content
        assert "Dolares" in unused_month_ars_message
        assert "Oculta" in unused_month_ars_message

        unused_all_time = await run_query(
            {
                "parse_output": ParseOutput(
                    kind="query",
                    query=_spec(
                        metric="count",
                        group_by="category",
                        category_scope="unused",
                        period="all_time",
                        limit=10,
                    ),
                ),
                "agent_context": ctx,
            }
        )
        unused_all_time_message = unused_all_time["messages"][0].content
        assert "Nunca" in unused_all_time_message
        assert "Oculta" in unused_all_time_message
        assert "Anterior" not in unused_all_time_message
        assert "Varios" not in unused_all_time_message
        assert "Dolares" not in unused_all_time_message
        assert "Ajena" not in unused_all_time_message
        assert "Sueldo" not in unused_all_time_message
        assert "Todavía no usaste" in unused_all_time_message
