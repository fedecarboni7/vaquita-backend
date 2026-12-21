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
        email=f"expenses-filters-{uuid4()}@example.com",
        google_id=str(uuid4()),
        display_name="Expenses Filters Test",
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
        affects_balance=True,
    )

    async with async_session_factory() as session:
        session.add(transaction)
        await session.commit()
        await session.refresh(transaction)

    return transaction


async def _create_many_transactions(
    *,
    user_id: UUID,
    account_id: UUID,
    count: int,
    description: str,
    expense_date: date,
) -> None:
    async with async_session_factory() as session:
        for index in range(count):
            session.add(
                Transaction(
                    id=uuid4(),
                    user_id=user_id,
                    account_id=account_id,
                    amount=1.0 + index,
                    currency="ARS",
                    type=TransactionType.expense,
                    expense_date=expense_date,
                    description=f"{description} {index}",
                    affects_balance=True,
                )
            )
        await session.commit()


def _params(**filters: object) -> list[tuple[str, str]]:
    params: list[tuple[str, str]] = []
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


async def _get_expenses(client: AsyncClient, token: str, **filters: object) -> dict:
    response = await client.get(
        "/expenses",
        params=_params(**filters),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_list_search_matches_description_case_insensitively() -> None:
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
        result = await _get_expenses(client, token, search="CAFECITO")

    assert result["total"] == 1
    assert [item["amount"] for item in result["items"]] == [10.0]


@pytest.mark.asyncio
async def test_list_search_matches_note() -> None:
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
        result = await _get_expenses(client, token, search="TARJETA")

    assert result["total"] == 1
    assert result["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_search_matches_category_and_subcategory_names() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Supermercado")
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
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        by_category = await _get_expenses(client, token, search="supermercado")
        by_subcategory = await _get_expenses(client, token, search="BEBIDAS")

    assert by_category["total"] == 1
    assert by_category["items"][0]["amount"] == 10.0
    assert by_subcategory["total"] == 1
    assert by_subcategory["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_search_matches_source_account_name() -> None:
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
        result = await _get_expenses(client, token, search="principal")

    assert result["total"] == 1
    assert result["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_search_escapes_like_wildcards() -> None:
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
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=30.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 12),
        description="Codigo A_B",
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=40.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 13),
        description="Codigo AXB",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        by_percent = await _get_expenses(client, token, search="100%")
        by_underscore = await _get_expenses(client, token, search="A_B")

    assert [item["amount"] for item in by_percent["items"]] == [10.0]
    assert [item["amount"] for item in by_underscore["items"]] == [30.0]


@pytest.mark.asyncio
async def test_list_uncategorized_filter() -> None:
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
        result = await _get_expenses(client, token, uncategorized=True)

    assert result["total"] == 1
    assert result["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_uncategorized_combines_with_category_ids() -> None:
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
        result = await _get_expenses(
            client,
            token,
            uncategorized=True,
            category_ids=[str(selected.id)],
        )

    assert sorted(item["amount"] for item in result["items"]) == [10.0, 20.0]


@pytest.mark.asyncio
async def test_list_no_subcategory_filter() -> None:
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
        result = await _get_expenses(client, token, no_subcategory=True)

    assert result["total"] == 1
    assert result["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_no_subcategory_combines_with_subcategory_ids() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    category = await _create_category(user.id, "Comida")
    selected = await _create_subcategory(user.id, category.id, "Bebidas")
    other = await _create_subcategory(user.id, category.id, "Platos")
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
        subcategory_id=selected.id,
    )
    await _create_transaction(
        user_id=user.id,
        account_id=account.id,
        amount=30.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 12),
        category_id=category.id,
        subcategory_id=other.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await _get_expenses(
            client,
            token,
            no_subcategory=True,
            subcategory_ids=[str(selected.id)],
        )

    assert sorted(item["amount"] for item in result["items"]) == [10.0, 20.0]


@pytest.mark.asyncio
async def test_list_filters_by_transaction_currency() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    ars_account = await _create_account(user.id, "Cuenta ARS", "ARS")
    usd_account = await _create_account(user.id, "Cuenta USD", "USD")
    await _create_transaction(
        user_id=user.id,
        account_id=ars_account.id,
        amount=10.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=usd_account.id,
        amount=5.0,
        currency="USD",
        transaction_type=TransactionType.income,
        expense_date=date(2026, 4, 11),
    )
    await _create_transaction(
        user_id=user.id,
        account_id=usd_account.id,
        amount=2.0,
        currency="USD",
        transaction_type=TransactionType.transfer,
        expense_date=date(2026, 4, 12),
        account_destination_id=usd_account.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await _get_expenses(client, token, currency="USD")

    assert result["total"] == 2
    assert sorted(item["amount"] for item in result["items"]) == [2.0, 5.0]


@pytest.mark.asyncio
async def test_list_rejects_invalid_currency_with_spanish_message() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/expenses",
            params=_params(currency="EUR"),
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "La moneda debe ser ARS o USD"


@pytest.mark.asyncio
async def test_list_combines_category_ids_and_search() -> None:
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
        description="Te",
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
        result = await _get_expenses(
            client,
            token,
            category_ids=[str(selected.id)],
            search="cafecito",
        )

    assert result["total"] == 1
    assert result["items"][0]["amount"] == 10.0


@pytest.mark.asyncio
async def test_list_pagination_counts_only_filtered_rows() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")

    await _create_many_transactions(
        user_id=user.id,
        account_id=account.id,
        count=120,
        description="Buscado",
        expense_date=date(2026, 4, 10),
    )
    await _create_many_transactions(
        user_id=user.id,
        account_id=account.id,
        count=5,
        description="Otro",
        expense_date=date(2026, 4, 11),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first_page = await _get_expenses(client, token, search="Buscado", limit=100, offset=0)
        second_page = await _get_expenses(client, token, search="Buscado", limit=100, offset=100)

    assert first_page["total"] == 120
    assert len(first_page["items"]) == 100
    assert first_page["has_more"] is True

    assert second_page["total"] == 120
    assert len(second_page["items"]) == 20
    assert second_page["has_more"] is False


@pytest.mark.asyncio
async def test_list_new_filters_do_not_leak_other_users_rows() -> None:
    other_user = await _create_test_user()
    other_account = await _create_account(other_user.id, "Cuenta ajena")
    await _create_transaction(
        user_id=other_user.id,
        account_id=other_account.id,
        amount=900.0,
        transaction_type=TransactionType.expense,
        expense_date=date(2026, 4, 10),
        description="Cafecito ajeno",
    )

    current_user = await _create_test_user()
    token = create_access_token(current_user.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await _get_expenses(client, token, search="cafecito")

    assert result["total"] == 0
    assert result["items"] == []


@pytest.mark.asyncio
async def test_list_behavior_is_unchanged_without_new_filters() -> None:
    user = await _create_test_user()
    token = create_access_token(user.id)
    account = await _create_account(user.id, "Cuenta Principal")
    destination = await _create_account(user.id, "Ahorros")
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
        amount=500.0,
        transaction_type=TransactionType.transfer,
        expense_date=date(2026, 4, 11),
        account_destination_id=destination.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await _get_expenses(client, token)

    assert result["total"] == 2
    assert sorted(item["type"] for item in result["items"]) == ["expense", "transfer"]
    assert result["has_more"] is False
