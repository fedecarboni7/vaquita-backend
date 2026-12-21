from datetime import date
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import create_access_token
from app.database import async_session_factory, engine
from app.main import app
from app.models.account import Account
from app.models.category import Category
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction, TransactionType
from app.models.user import User


async def _create_test_user() -> User:
    user = User(
        email=f"expense-summary-{uuid4()}@example.com",
        google_id=str(uuid4()),
        display_name="Expense Summary Test",
    )

    await engine.dispose()

    async with async_session_factory() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)

    return user


async def _create_account(user_id: UUID, name: str, currency: str = "ARS") -> Account:
    account = Account(user_id=user_id, name=name, currency=currency)

    async with async_session_factory() as session:
        session.add(account)
        await session.commit()
        await session.refresh(account)

    return account


async def _create_category(user_id: UUID, name: str) -> Category:
    category = Category(user_id=user_id, name=name, type="expense")

    async with async_session_factory() as session:
        session.add(category)
        await session.commit()
        await session.refresh(category)

    return category


async def _create_subcategory(user_id: UUID, category_id: UUID, name: str) -> Subcategory:
    subcategory = Subcategory(user_id=user_id, category_id=category_id, name=name)

    async with async_session_factory() as session:
        session.add(subcategory)
        await session.commit()
        await session.refresh(subcategory)

    return subcategory


async def _create_transaction(
    *,
    user_id: UUID,
    account_id: UUID,
    amount: float,
    transaction_type: TransactionType,
    expense_date: date,
    currency: str = "ARS",
    description: str = "Movimiento de prueba",
    note: str | None = None,
    category_id: UUID | None = None,
    subcategory_id: UUID | None = None,
    account_destination_id: UUID | None = None,
    affects_balance: bool = True,
) -> Transaction:
    transaction = Transaction(
        id=uuid4(),
        user_id=user_id,
        account_id=account_id,
        amount=amount,
        currency=currency,
        type=transaction_type,
        expense_date=expense_date,
        description=description,
        note=note,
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


async def _create_many_expenses(
    *,
    user_id: UUID,
    account_id: UUID,
    count: int,
    amount: float,
    expense_date: date,
) -> None:
    async with async_session_factory() as session:
        for index in range(count):
            session.add(
                Transaction(
                    id=uuid4(),
                    user_id=user_id,
                    account_id=account_id,
                    amount=amount,
                    currency="ARS",
                    type=TransactionType.expense,
                    expense_date=expense_date,
                    description=f"Movimiento {index}",
                    affects_balance=True,
                )
            )
        await session.commit()


def _params(month: str, **filters: object) -> list[tuple[str, str]]:
    params = [("month", month)]
    for key, value in filters.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            params.extend((key, str(item)) for item in value)
        elif isinstance(value, bool):
            params.append((key, "true" if value else "false"))
        else:
            params.append((key, str(value)))
    return params


async def _get_summary(client: AsyncClient, token: str, month: str, **filters: object) -> dict:
    response = await client.get(
        "/expenses/summary",
        params=_params(month, **filters),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_summary_returns_month_totals_including_first_and_last_day() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")

    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=100.0,
        transaction_type=TransactionType.income,
        expense_date=date(2026, 4, 1),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=40.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 30),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=999.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 3, 31),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=999.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 5, 1),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary == {
        "month": "2026-04",
        "totals": {"ARS": {"income": 100.0, "expenses": 40.0, "balance": 60.0}},
    }


@pytest.mark.asyncio
async def test_summary_counts_all_rows_beyond_one_page() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")

    await _create_many_expenses(
        user_id=user.id,
        account_id=account.id,
        count=125,
        amount=2.0,
        expense_date=date(2026, 4, 15),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary["totals"]["ARS"] == {
        "income": 0.0,
        "expenses": 250.0,
        "balance": -250.0,
    }


@pytest.mark.asyncio
async def test_summary_excludes_transfers_and_non_balance_rows() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    source = await _create_account(user.id, "Origen")
    destination = await _create_account(user.id, "Destino")

    await _create_transaction(
        user_id=user.id,
        account_id=source.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=source.id,
        amount=500.0,
        transaction_type=TransactionType.transfer,
        expense_date=date(2026, 4, 11),
        account_destination_id=destination.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=source.id,
        amount=300.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 12),
        affects_balance=False,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary["totals"]["ARS"] == {
        "income": 0.0,
        "expenses": 10.0,
        "balance": -10.0,
    }


@pytest.mark.asyncio
async def test_summary_separates_currencies() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    ars_account = await _create_account(user.id, "Cuenta ARS", "ARS")
    usd_account = await _create_account(user.id, "Cuenta USD", "USD")

    await _create_transaction(
        user_id=user.id,
        account_id=ars_account.id,
        amount=100.0,
        transaction_type=TransactionType.income,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=ars_account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=usd_account.id,
        amount=5.0,
        currency="USD",
        transaction_type=TransactionType.income,
        expense_date=date(2026, 4, 12),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=usd_account.id,
        amount=2.0,
        currency="USD",
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 13),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary["totals"] == {
        "ARS": {"income": 100.0, "expenses": 20.0, "balance": 80.0},
        "USD": {"income": 5.0, "expenses": 2.0, "balance": 3.0},
    }


@pytest.mark.asyncio
async def test_summary_returns_empty_totals_for_month_without_qualifying_rows() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary == {"month": "2026-04", "totals": {}}


@pytest.mark.asyncio
async def test_summary_rejects_invalid_month() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid_value = await client.get(
            "/expenses/summary",
            params=_params("2026-13"),
            headers={"Authorization": f"Bearer {token}"},
        )
        invalid_shape = await client.get(
            "/expenses/summary",
            params=_params("2026/04"),
            headers={"Authorization": f"Bearer {token}"},
        )

    assert invalid_value.status_code == 422
    assert invalid_value.json()["detail"] == "El mes debe tener formato YYYY-MM"
    assert invalid_shape.status_code == 422


@pytest.mark.asyncio
async def test_summary_requires_authentication() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/expenses/summary", params=_params("2026-04"))

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_summary_does_not_leak_other_users_transactions() -> None:
    other_user = await _create_test_user()
    other_account = await _create_account(other_user.id, "Cuenta ajena")
    await _create_transaction(
        user_id=other_user.id,
        account_id=other_account.id,
        amount=900.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    current_user = await _create_test_user()
    token = create_access_token(current_user.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04")

    assert summary["totals"] == {}


@pytest.mark.asyncio
async def test_summary_filters_by_types() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=100.0,
        transaction_type=TransactionType.income,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=40.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", types=["expense"])

    assert summary["totals"]["ARS"] == {
        "income": 0.0,
        "expenses": 40.0,
        "balance": -40.0,
    }


@pytest.mark.asyncio
async def test_summary_filters_by_account_ids() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    first = await _create_account(user.id, "Primera")
    second = await _create_account(user.id, "Segunda")
    await _create_transaction(
        user_id=user.id,
        account_id=first.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=second.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", account_ids=[str(first.id)])

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_filters_by_category_ids() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    first = await _create_category(user.id, "Comida")
    second = await _create_category(user.id, "Transporte")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=first.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=second.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", category_ids=[str(first.id)])

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_filters_by_subcategory_ids() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Comida")
    first = await _create_subcategory(user.id, category.id, "Bebidas")
    second = await _create_subcategory(user.id, category.id, "Platos")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=category.id,
        subcategory_id=first.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=category.id,
        subcategory_id=second.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", subcategory_ids=[str(first.id)])

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_filters_uncategorized_rows() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Comida")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=category.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", uncategorized=True)

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_uncategorized_combines_with_selected_category_ids() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    selected = await _create_category(user.id, "Comida")
    other = await _create_category(user.id, "Transporte")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=selected.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=30.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 12),
        category_id=other.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(
            client,
            token,
            "2026-04",
            uncategorized=True,
            category_ids=[str(selected.id)],
        )

    assert summary["totals"]["ARS"]["expenses"] == 30.0


@pytest.mark.asyncio
async def test_summary_filters_rows_without_subcategory() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Comida")
    subcategory = await _create_subcategory(user.id, category.id, "Bebidas")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=category.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=category.id,
        subcategory_id=subcategory.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", no_subcategory=True)

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_searches_description_case_insensitively() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        description="Cafecito con leche",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        description="Almuerzo",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="CAFECITO")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_searches_note() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        note="Pago de tarjeta",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        note="Otro",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="TARJETA")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_searches_category_name() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Supermercado")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=category.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="supermercado")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_searches_subcategory_name() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Comida")
    subcategory = await _create_subcategory(user.id, category.id, "Bebidas")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=category.id,
        subcategory_id=subcategory.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=category.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="BEBIDAS")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_searches_source_account_name() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    principal = await _create_account(user.id, "Cuenta Principal")
    savings = await _create_account(user.id, "Ahorros")
    await _create_transaction(
        user_id=user.id,
        account_id=principal.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=savings.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="principal")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_search_treats_like_wildcards_literally() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        description="Descuento 100% aplicado",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        description="Descuento 100X aplicado",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(client, token, "2026-04", search="100%")

    assert summary["totals"]["ARS"]["expenses"] == 10.0


@pytest.mark.asyncio
async def test_summary_combines_category_ids_and_search() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    selected = await _create_category(user.id, "Comida")
    other = await _create_category(user.id, "Transporte")
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        category_id=selected.id,
        description="Cafecito",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=20.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 11),
        category_id=selected.id,
        description="Té",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=30.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 12),
        category_id=other.id,
        description="Cafecito",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        summary = await _get_summary(
            client,
            token,
            "2026-04",
            category_ids=[str(selected.id)],
            search="cafecito",
        )

    assert summary["totals"]["ARS"]["expenses"] == 10.0
