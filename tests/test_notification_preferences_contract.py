from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.auth import create_access_token
from app.database import async_session_factory, engine
from app.main import app
from app.models.user import User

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
    user = User(email=f"{prefix}-{uuid4()}@example.com", google_id=str(uuid4()), email_verified=True)
    await engine.dispose()
    async with async_session_factory() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)
    _created_user_ids.append(user.id)
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


@pytest.mark.asyncio
async def test_notification_preferences_default_to_false() -> None:
    user = await _create_user("preferences-default")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/settings/notification-preferences", headers=_headers(user))

    assert response.status_code == 200
    assert response.json() == {
        "email_reminders_enabled": False,
        "email_card_alerts_enabled": False,
    }


@pytest.mark.asyncio
async def test_notification_preferences_patch_only_changes_sent_fields() -> None:
    user = await _create_user("preferences-patch")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reminders = await client.patch(
            "/settings/notification-preferences",
            json={"email_reminders_enabled": True},
            headers=_headers(user),
        )
        assert reminders.status_code == 200
        assert reminders.json() == {
            "email_reminders_enabled": True,
            "email_card_alerts_enabled": False,
        }

        cards = await client.patch(
            "/settings/notification-preferences",
            json={"email_card_alerts_enabled": True},
            headers=_headers(user),
        )
        assert cards.status_code == 200
        assert cards.json() == {
            "email_reminders_enabled": True,
            "email_card_alerts_enabled": True,
        }

        disabled = await client.patch(
            "/settings/notification-preferences",
            json={"email_reminders_enabled": False},
            headers=_headers(user),
        )
        assert disabled.status_code == 200
        assert disabled.json() == {
            "email_reminders_enabled": False,
            "email_card_alerts_enabled": True,
        }


@pytest.mark.asyncio
async def test_notification_preferences_are_user_scoped() -> None:
    owner = await _create_user("preferences-owner")
    other = await _create_user("preferences-other")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        updated = await client.patch(
            "/settings/notification-preferences",
            json={"email_reminders_enabled": True, "email_card_alerts_enabled": True},
            headers=_headers(owner),
        )
        assert updated.status_code == 200

        other_response = await client.get("/settings/notification-preferences", headers=_headers(other))

    assert other_response.status_code == 200
    assert other_response.json() == {
        "email_reminders_enabled": False,
        "email_card_alerts_enabled": False,
    }
