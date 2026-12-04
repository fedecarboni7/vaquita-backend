from datetime import date, datetime, timezone
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.database import async_session_factory, engine
from app.jobs.daily_notifications import run_daily_notifications
from app.models.email_digest import EmailDigest
from app.models.notification import Notification
from app.models.reminder import Reminder
from app.models.user import User

TODAY = date(2026, 12, 2)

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


async def _create_user(
    prefix: str,
    *,
    verified: bool = True,
    reminders: bool = False,
    cards: bool = False,
) -> User:
    user = User(
        email=f"{prefix}-{uuid4()}@example.com",
        google_id=str(uuid4()),
        email_verified=verified,
        email_reminders_enabled=reminders,
        email_card_alerts_enabled=cards,
    )
    await engine.dispose()
    async with async_session_factory() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)
    _created_user_ids.append(user.id)
    return user


async def _create_notification(
    user_id: UUID,
    *,
    notification_type: str = "reminder",
    title: str = "Alquiler",
    due_date: date = TODAY,
) -> Notification:
    notification = Notification(
        id=uuid4(),
        user_id=user_id,
        type=notification_type,
        status="pending",
        due_date=due_date,
        title=title,
        currency="ARS",
    )
    async with async_session_factory() as session:
        session.add(notification)
        await session.commit()
        await session.refresh(notification)
    return notification


async def _create_reminder(user_id: UUID, due_day: int) -> Reminder:
    reminder = Reminder(
        id=uuid4(),
        user_id=user_id,
        title="Recordatorio de hoy",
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


class RecordingSender:
    def __init__(self, results: list[bool] | None = None):
        self.calls: list[dict[str, str]] = []
        self.results = list(results or [])

    async def __call__(self, to: str, subject: str, html: str, text: str) -> bool:
        self.calls.append({"to": to, "subject": subject, "html": html, "text": text})
        return self.results.pop(0) if self.results else True


class RaisingSender:
    def __init__(self, failing_email: str):
        self.failing_email = failing_email
        self.calls: list[str] = []

    async def __call__(self, to: str, subject: str, html: str, text: str) -> bool:
        self.calls.append(to)
        if to == self.failing_email:
            raise RuntimeError("send failed")
        return True


async def _digest_count(user_id: UUID) -> int:
    async with async_session_factory() as session:
        return await session.scalar(select(func.count(EmailDigest.id)).where(EmailDigest.user_id == user_id))


@pytest.mark.asyncio
async def test_job_sends_once_to_qualifying_users_only() -> None:
    qualifying = await _create_user("digest-qualifying", reminders=True)
    await _create_notification(qualifying.id, title="Alquiler")

    unverified = await _create_user("digest-unverified", verified=False, reminders=True)
    await _create_notification(unverified.id, title="Sin verificar")

    without_preferences = await _create_user("digest-no-preferences")
    await _create_notification(without_preferences.id, title="Sin preferencias")

    without_items = await _create_user("digest-no-items", reminders=True)

    sender = RecordingSender()
    summary = await run_daily_notifications(
        today=TODAY,
        sender=sender,
        user_ids=[qualifying.id, unverified.id, without_preferences.id, without_items.id],
    )

    assert len(sender.calls) == 1
    assert sender.calls[0]["to"] == qualifying.email
    assert "Alquiler" in sender.calls[0]["text"]
    assert summary.users_processed == 4
    assert summary.emails_sent == 1
    assert summary.skipped == 3
    assert summary.skipped_unverified == 1
    assert summary.skipped_no_preferences == 1
    assert summary.skipped_nothing_due == 1
    assert summary.failed == 0
    assert await _digest_count(qualifying.id) == 1
    assert await _digest_count(unverified.id) == 0
    assert await _digest_count(without_preferences.id) == 0
    assert await _digest_count(without_items.id) == 0


@pytest.mark.asyncio
async def test_job_does_not_send_twice_on_the_same_day() -> None:
    user = await _create_user("digest-idempotent", reminders=True)
    await _create_notification(user.id, title="Alquiler")
    sender = RecordingSender()

    first = await run_daily_notifications(today=TODAY, sender=sender, user_ids=[user.id])
    second = await run_daily_notifications(today=TODAY, sender=sender, user_ids=[user.id])

    assert first.emails_sent == 1
    assert second.emails_sent == 0
    assert second.skipped == 1
    assert second.skipped_already_sent_today == 1
    assert len(sender.calls) == 1
    assert await _digest_count(user.id) == 1


@pytest.mark.asyncio
async def test_failed_send_does_not_write_digest_and_can_be_retried() -> None:
    user = await _create_user("digest-retry", reminders=True)
    await _create_notification(user.id, title="Alquiler")

    failed_sender = RecordingSender(results=[False])
    failed = await run_daily_notifications(today=TODAY, sender=failed_sender, user_ids=[user.id])

    assert failed.emails_sent == 0
    assert failed.failed == 1
    assert await _digest_count(user.id) == 0

    retry_sender = RecordingSender(results=[True])
    retried = await run_daily_notifications(today=TODAY, sender=retry_sender, user_ids=[user.id])

    assert retried.emails_sent == 1
    assert retried.failed == 0
    assert len(retry_sender.calls) == 1
    assert await _digest_count(user.id) == 1


@pytest.mark.asyncio
async def test_one_user_failure_does_not_stop_others() -> None:
    failing = await _create_user("digest-failing", reminders=True)
    await _create_notification(failing.id, title="Falla")
    succeeding = await _create_user("digest-succeeding", reminders=True)
    await _create_notification(succeeding.id, title="Funciona")

    sender = RaisingSender(failing_email=failing.email)
    summary = await run_daily_notifications(
        today=TODAY,
        sender=sender,
        user_ids=[failing.id, succeeding.id],
    )

    assert set(sender.calls) == {failing.email, succeeding.email}
    assert summary.failed == 1
    assert summary.emails_sent == 1
    assert await _digest_count(failing.id) == 0
    assert await _digest_count(succeeding.id) == 1


@pytest.mark.asyncio
async def test_dry_run_sends_and_writes_nothing() -> None:
    user = await _create_user("digest-dry-run", reminders=True)
    await _create_notification(user.id, title="Alquiler")
    reminder_user = await _create_user("digest-dry-run-reminder", reminders=True)
    await _create_reminder(reminder_user.id, TODAY.day)

    sender = RecordingSender()
    summary = await run_daily_notifications(
        today=TODAY,
        sender=sender,
        dry_run=True,
        user_ids=[user.id, reminder_user.id],
    )

    assert sender.calls == []
    assert summary.users_processed == 2
    assert summary.emails_sent == 0
    assert summary.would_send == 1
    assert summary.failed == 0
    assert await _digest_count(user.id) == 0

    async with async_session_factory() as session:
        generated = await session.scalar(
            select(func.count(Notification.id)).where(Notification.user_id == reminder_user.id)
        )
    assert generated == 0
