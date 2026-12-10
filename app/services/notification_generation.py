import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account
from app.models.notification import Notification
from app.models.reminder import Reminder
from app.services.reminder_recurrence import due_dates_in_range, get_argentina_date, get_argentina_today


async def generate_pending_notifications(
    session: AsyncSession,
    user_id: uuid.UUID,
    today: date | None = None,
) -> None:
    current_day = today or get_argentina_today()
    lookback_start = current_day - timedelta(days=7)
    reminders_result = await session.execute(
        select(Reminder).where(Reminder.user_id == user_id, Reminder.active.is_(True))
    )

    for reminder in reminders_result.scalars().all():
        for due_date in due_dates_in_range(reminder, lookback_start, current_day):
            statement = (
                insert(Notification)
                .values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    type="reminder",
                    status="pending",
                    due_date=due_date,
                    title=reminder.title,
                    amount=reminder.amount,
                    currency=reminder.currency,
                    account_id=reminder.account_id,
                    category_id=reminder.category_id,
                    subcategory_id=reminder.subcategory_id,
                    reminder_id=reminder.id,
                )
                .on_conflict_do_nothing()
            )
            await session.execute(statement)

    account_result = await session.execute(
        select(Account).where(Account.user_id == user_id, Account.account_type == "credit_card")
    )
    accounts = list(account_result.scalars().all())
    accounts_by_id = {account.id: account for account in accounts}

    for account in accounts:
        due_date = account.payment_due_date
        if due_date is None or not current_day <= due_date <= current_day + timedelta(days=5):
            continue
        statement = (
            insert(Notification)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                type="card_due",
                status="pending",
                due_date=due_date,
                title=account.name,
                currency=account.currency,
                account_id=account.id,
            )
            .on_conflict_do_nothing()
        )
        await session.execute(statement)

    pending_cards_result = await session.execute(
        select(Notification).where(
            Notification.user_id == user_id,
            Notification.type == "card_due",
            Notification.status == "pending",
        )
    )
    now = datetime.now(timezone.utc)
    for notification in pending_cards_result.scalars().all():
        account = accounts_by_id.get(notification.account_id)
        if account is None or account.payment_due_date != notification.due_date:
            notification.status = "dismissed"
            notification.resolved_at = now
        elif (
            notification.read_at is not None
            and get_argentina_date(notification.read_at) < current_day
            and (notification.due_date == current_day or notification.snoozed_until == current_day)
        ):
            notification.read_at = None

    await session.commit()
