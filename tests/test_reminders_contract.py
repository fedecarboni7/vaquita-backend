from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from app.auth import create_access_token
from app.database import async_session_factory, engine
from app.main import app
from app.models.account import Account
from app.models.category import Category
from app.models.notification import Notification
from app.models.reminder import Reminder
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction
from app.models.user import User
from app.services.notification_generation import generate_pending_notifications
from app.services.reminder_recurrence import get_argentina_today


_created_user_ids: list[UUID] = []


@pytest_asyncio.fixture(autouse=True)
async def cleanup_created_users():
    _created_user_ids.clear()
    yield
    user_ids = list(_created_user_ids)
    _created_user_ids.clear()
    if not user_ids:
        return
    await engine.dispose()
    async with async_session_factory() as session:
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.commit()


async def _create_user(prefix: str) -> User:
    user = User(email=f"{prefix}-{uuid4()}@example.com", google_id=str(uuid4()), display_name=prefix)
    await engine.dispose()
    async with async_session_factory() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)
    _created_user_ids.append(user.id)
    return user


async def _create_account(user_id, *, name: str = "Cuenta", currency: str = "ARS", due_date=None) -> Account:
    account = Account(
        id=uuid4(),
        user_id=user_id,
        name=name,
        account_type="credit_card" if due_date is not None else "checking",
        currency=currency,
        payment_due_date=due_date,
    )
    async with async_session_factory() as session:
        session.add(account)
        await session.commit()
        await session.refresh(account)
    return account


async def _create_category(user_id, *, category_type: str = "expense") -> Category:
    category = Category(id=uuid4(), user_id=user_id, name=f"Category-{uuid4()}", type=category_type)
    async with async_session_factory() as session:
        session.add(category)
        await session.commit()
        await session.refresh(category)
    return category


async def _create_reminder(user_id, due_day: int, *, title: str = "Internet") -> Reminder:
    reminder = Reminder(
        id=uuid4(),
        user_id=user_id,
        title=title,
        frequency="monthly",
        day_of_month=due_day,
        active=True,
        created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    async with async_session_factory() as session:
        session.add(reminder)
        await session.commit()
        await session.refresh(reminder)
    return reminder


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


@pytest.mark.asyncio
async def test_reminder_crud_validation_and_ownership() -> None:
    owner = await _create_user("reminder-owner")
    other = await _create_user("reminder-other")
    account = await _create_account(owner.id, currency="USD")
    category = await _create_category(owner.id)
    income_category = await _create_category(owner.id, category_type="income")
    subcategory = Subcategory(id=uuid4(), user_id=owner.id, category_id=category.id, name="Monthly")
    async with async_session_factory() as session:
        session.add(subcategory)
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/reminders",
            json={
                "title": " Internet ",
                "amount": "19.99",
                "currency": "usd",
                "account_id": str(account.id),
                "category_id": str(category.id),
                "subcategory_id": str(subcategory.id),
                "frequency": "monthly",
                "day_of_month": 31,
            },
            headers=_headers(owner),
        )
        assert created.status_code == 201
        reminder = created.json()
        assert reminder["title"] == "Internet"
        assert reminder["currency"] == "USD"

        listed = await client.get("/reminders", headers=_headers(other))
        assert listed.status_code == 200
        assert listed.json() == []

        wrong_currency = await client.post(
            "/reminders",
            json={
                "title": "Wrong currency",
                "account_id": str(account.id),
                "currency": "ARS",
                "frequency": "monthly",
                "day_of_month": 1,
            },
            headers=_headers(owner),
        )
        assert wrong_currency.status_code == 400

        wrong_category = await client.post(
            "/reminders",
            json={
                "title": "Income category",
                "category_id": str(income_category.id),
                "frequency": "monthly",
                "day_of_month": 1,
            },
            headers=_headers(owner),
        )
        assert wrong_category.status_code == 400

        yearly_without_month = await client.post(
            "/reminders",
            json={"title": "Annual", "frequency": "yearly", "day_of_month": 1},
            headers=_headers(owner),
        )
        assert yearly_without_month.status_code == 422

        updated = await client.patch(
            f"/reminders/{reminder['id']}",
            json={"frequency": "yearly", "month": 2},
            headers=_headers(owner),
        )
        assert updated.status_code == 200
        assert updated.json()["frequency"] == "yearly"
        assert updated.json()["month"] == 2

        foreign_update = await client.patch(
            f"/reminders/{reminder['id']}", json={"active": False}, headers=_headers(other)
        )
        assert foreign_update.status_code == 404

        async with async_session_factory() as session:
            pending = Notification(
                id=uuid4(),
                user_id=owner.id,
                type="reminder",
                status="pending",
                due_date=get_argentina_today(),
                title="Pending",
                reminder_id=uuid4(),
            )
            resolved = Notification(
                id=uuid4(),
                user_id=owner.id,
                type="reminder",
                status="registered",
                due_date=get_argentina_today() - timedelta(days=1),
                title="Resolved",
                reminder_id=UUID(reminder["id"]),
                resolved_at=datetime.now(timezone.utc),
            )
            pending.reminder_id = UUID(reminder["id"])
            session.add_all([pending, resolved])
            await session.commit()
            pending_id = pending.id
            resolved_id = resolved.id

        deleted = await client.delete(f"/reminders/{reminder['id']}", headers=_headers(owner))
        assert deleted.status_code == 204
        async with async_session_factory() as session:
            assert await session.get(Notification, pending_id) is None
            resolved_row = await session.get(Notification, resolved_id)
            assert resolved_row is not None
            assert resolved_row.reminder_id is None


@pytest.mark.asyncio
async def test_notification_generation_is_idempotent_and_uses_seven_day_lookback() -> None:
    user = await _create_user("notification-lookback")
    today = get_argentina_today()
    due_in_window = today - timedelta(days=7)
    too_old = today - timedelta(days=8)
    await _create_reminder(user.id, due_in_window.day, title="Lookback edge")
    await _create_reminder(user.id, too_old.day, title="Outside lookback")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.get("/notifications", headers=_headers(user))
        second = await client.get("/notifications", headers=_headers(user))

    assert first.status_code == 200
    assert first.json()["pending_count"] == 1
    assert first.json()["items"][0]["title"] == "Lookback edge"
    assert second.json()["pending_count"] == 1
    async with async_session_factory() as session:
        count = await session.scalar(
            select(func.count(Notification.id)).where(Notification.user_id == user.id, Notification.type == "reminder")
        )
    assert count == 1


@pytest.mark.asyncio
async def test_card_due_notifications_use_upcoming_inclusive_window() -> None:
    user = await _create_user("notification-cards")
    today = get_argentina_today()
    await _create_account(user.id, name="Due In Five", due_date=today + timedelta(days=5))
    await _create_account(user.id, name="Due In Two", due_date=today + timedelta(days=2))
    await _create_account(user.id, name="Due Tomorrow", due_date=today + timedelta(days=1))
    await _create_account(user.id, name="Due Today", due_date=today)
    await _create_account(user.id, name="Due In Six", due_date=today + timedelta(days=6))
    await _create_account(user.id, name="Already Past", due_date=today - timedelta(days=1))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/notifications", headers=_headers(user))

    assert response.status_code == 200
    assert {item["title"] for item in response.json()["items"]} == {
        "Due In Five",
        "Due In Two",
        "Due Tomorrow",
        "Due Today",
    }


@pytest.mark.asyncio
async def test_card_due_notifications_are_dismissed_when_due_date_changes_or_is_removed() -> None:
    user = await _create_user("notification-card-dismiss")
    today = get_argentina_today()
    changed_account = await _create_account(user.id, name="Changed Card", due_date=today + timedelta(days=2))
    removed_account = await _create_account(user.id, name="Removed Card", due_date=today + timedelta(days=2))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.get("/notifications", headers=_headers(user))
        assert created.status_code == 200
        assert {item["title"] for item in created.json()["items"]} == {"Changed Card", "Removed Card"}

        async with async_session_factory() as session:
            changed = await session.get(Account, changed_account.id)
            removed = await session.get(Account, removed_account.id)
            assert changed is not None
            assert removed is not None
            changed.payment_due_date = today + timedelta(days=10)
            removed.payment_due_date = None
            await session.commit()

        refreshed = await client.get("/notifications", headers=_headers(user))
        assert refreshed.status_code == 200
        assert refreshed.json()["items"] == []

    async with async_session_factory() as session:
        stale_notifications = list(
            (
                await session.execute(
                    select(Notification).where(
                        Notification.user_id == user.id,
                        Notification.account_id.in_([changed_account.id, removed_account.id]),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(stale_notifications) == 2
    assert all(notification.status == "dismissed" for notification in stale_notifications)
    assert all(notification.resolved_at is not None for notification in stale_notifications)


@pytest.mark.asyncio
async def test_overdue_pending_card_due_notification_stays_until_dismissed() -> None:
    user = await _create_user("notification-overdue")
    today = get_argentina_today()
    due_date = today + timedelta(days=2)
    account = await _create_account(user.id, name="Overdue Card", due_date=due_date)

    async with async_session_factory() as session:
        await generate_pending_notifications(session, user.id, today=today)

    async with async_session_factory() as session:
        await generate_pending_notifications(session, user.id, today=due_date + timedelta(days=1))

    async with async_session_factory() as session:
        notifications = list(
            (
                await session.execute(
                    select(Notification).where(
                        Notification.user_id == user.id,
                        Notification.account_id == account.id,
                    )
                )
            )
            .scalars()
            .all()
        )

    assert len(notifications) == 1
    assert notifications[0].status == "pending"
    assert notifications[0].due_date == due_date
    assert notifications[0].resolved_at is None


@pytest.mark.asyncio
async def test_notification_dismiss_is_user_scoped_and_pending_only() -> None:
    owner = await _create_user("dismiss-owner")
    other = await _create_user("dismiss-other")
    notification = Notification(
        id=uuid4(), user_id=owner.id, type="reminder", status="pending", due_date=get_argentina_today(), title="Due"
    )
    async with async_session_factory() as session:
        session.add(notification)
        await session.commit()
        notification_id = notification.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        foreign = await client.post(f"/notifications/{notification_id}/dismiss", headers=_headers(other))
        assert foreign.status_code == 404
        dismissed = await client.post(f"/notifications/{notification_id}/dismiss", headers=_headers(owner))
        assert dismissed.status_code == 200
        assert dismissed.json()["status"] == "dismissed"
        repeated = await client.post(f"/notifications/{notification_id}/dismiss", headers=_headers(owner))
        assert repeated.status_code == 409


@pytest.mark.asyncio
async def test_expense_registration_is_atomic_and_rejects_foreign_notification() -> None:
    owner = await _create_user("register-owner")
    other = await _create_user("register-other")
    account = await _create_account(owner.id)
    notification = Notification(
        id=uuid4(), user_id=owner.id, type="reminder", status="pending", due_date=get_argentina_today(), title="Rent"
    )
    foreign_notification = Notification(
        id=uuid4(), user_id=other.id, type="reminder", status="pending", due_date=get_argentina_today(), title="Rent"
    )
    async with async_session_factory() as session:
        session.add_all([notification, foreign_notification])
        await session.commit()
        notification_id = notification.id
        foreign_notification_id = foreign_notification.id

    payload = {
        "amount": 100,
        "description": "Rent",
        "type": "expense",
        "account_id": str(account.id),
        "expense_date": get_argentina_today().isoformat(),
        "notification_id": str(notification_id),
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/expenses", json=payload, headers=_headers(owner))
        assert created.status_code == 201
        repeated = await client.post("/expenses", json=payload, headers=_headers(owner))
        assert repeated.status_code == 409

        foreign_payload = {**payload, "notification_id": str(foreign_notification_id)}
        foreign = await client.post("/expenses", json=foreign_payload, headers=_headers(owner))
        assert foreign.status_code == 404

    async with async_session_factory() as session:
        registered = await session.get(Notification, notification_id)
        assert registered is not None
        assert registered.status == "registered"
        assert registered.transaction_id == UUID(created.json()["id"])
        assert await session.scalar(select(func.count(Transaction.id)).where(Transaction.user_id == owner.id)) == 1
        untouched = await session.get(Notification, foreign_notification_id)
        assert untouched is not None
        assert untouched.status == "pending"


@pytest.mark.asyncio
async def test_reminder_validation_errors_are_spanish() -> None:
    user = await _create_user("reminder-validation")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid_day = await client.post(
            "/reminders",
            json={"title": "Alquiler", "frequency": "monthly", "day_of_month": 32},
            headers=_headers(user),
        )
        invalid_month = await client.post(
            "/reminders",
            json={"title": "Alquiler", "frequency": "yearly", "day_of_month": 1, "month": 13},
            headers=_headers(user),
        )
        invalid_amount = await client.post(
            "/reminders",
            json={"title": "Alquiler", "amount": "0", "frequency": "monthly", "day_of_month": 1},
            headers=_headers(user),
        )
        invalid_title = await client.post(
            "/reminders",
            json={"title": "x" * 256, "frequency": "monthly", "day_of_month": 1},
            headers=_headers(user),
        )

    assert invalid_day.status_code == 422
    assert "El día debe estar entre 1 y 31" in str(invalid_day.json())
    assert invalid_month.status_code == 422
    assert "El mes debe estar entre 1 y 12" in str(invalid_month.json())
    assert invalid_amount.status_code == 422
    assert "El monto debe ser mayor a 0" in str(invalid_amount.json())
    assert invalid_title.status_code == 422
    assert "El título no puede superar 255 caracteres" in str(invalid_title.json())
