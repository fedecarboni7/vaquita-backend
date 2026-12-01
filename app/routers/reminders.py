import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_session
from app.models.account import Account
from app.models.category import Category
from app.models.notification import Notification
from app.models.reminder import Reminder
from app.models.subcategory import Subcategory
from app.models.user import User
from app.schemas.reminders import ReminderCreate, ReminderRead, ReminderUpdate

router = APIRouter(prefix="/reminders", tags=["reminders"])


async def _validate_scope(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    account_id: uuid.UUID | None,
    currency: str | None,
    category_id: uuid.UUID | None,
    subcategory_id: uuid.UUID | None,
) -> None:
    if account_id is not None:
        account = await session.scalar(select(Account).where(Account.id == account_id, Account.user_id == user_id))
        if account is None:
            raise HTTPException(status_code=400, detail="La cuenta seleccionada no existe")
        if currency is not None and account.currency != currency:
            raise HTTPException(status_code=400, detail="La moneda no coincide con la cuenta seleccionada")

    if category_id is not None:
        category = await session.scalar(select(Category).where(Category.id == category_id, Category.user_id == user_id))
        if category is None or category.type != "expense":
            raise HTTPException(status_code=400, detail="La categoría no existe o no es de gastos")

    if subcategory_id is not None:
        subcategory = await session.scalar(
            select(Subcategory).where(
                Subcategory.id == subcategory_id,
                Subcategory.user_id == user_id,
                Subcategory.category_id == category_id,
            )
        )
        if subcategory is None:
            raise HTTPException(status_code=400, detail="La subcategoría no pertenece a la categoría seleccionada")


async def _get_owned_reminder(session: AsyncSession, reminder_id: uuid.UUID, user_id: uuid.UUID) -> Reminder:
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id, Reminder.user_id == user_id))
    if reminder is None:
        raise HTTPException(status_code=404, detail="Recordatorio no encontrado")
    return reminder


def _validate_recurrence(frequency: str, month: int | None) -> None:
    if frequency == "yearly" and month is None:
        raise HTTPException(status_code=400, detail="El mes es obligatorio para recordatorios anuales")
    if frequency == "monthly" and month is not None:
        raise HTTPException(status_code=400, detail="El mes solo corresponde a recordatorios anuales")


@router.get("", response_model=list[ReminderRead])
async def list_reminders(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ReminderRead]:
    result = await session.execute(
        select(Reminder).where(Reminder.user_id == current_user.id).order_by(Reminder.created_at, Reminder.id)
    )
    return list(result.scalars().all())


@router.post("", response_model=ReminderRead, status_code=status.HTTP_201_CREATED)
async def create_reminder(
    body: ReminderCreate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ReminderRead:
    await _validate_scope(
        session,
        current_user.id,
        account_id=body.account_id,
        currency=body.currency,
        category_id=body.category_id,
        subcategory_id=body.subcategory_id,
    )
    reminder = Reminder(id=uuid.uuid4(), user_id=current_user.id, **body.model_dump())
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)
    return reminder


@router.patch("/{reminder_id}", response_model=ReminderRead)
async def update_reminder(
    reminder_id: uuid.UUID,
    body: ReminderUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ReminderRead:
    reminder = await _get_owned_reminder(session, reminder_id, current_user.id)
    fields_set = body.model_fields_set
    values = body.model_dump(exclude_unset=True)
    resolved = {
        "account_id": values.get("account_id", reminder.account_id),
        "currency": values.get("currency", reminder.currency),
        "category_id": values.get("category_id", reminder.category_id),
        "subcategory_id": values.get("subcategory_id", reminder.subcategory_id),
        "frequency": values.get("frequency", reminder.frequency),
        "month": values.get("month", reminder.month),
    }
    if "category_id" in fields_set and body.category_id is None:
        resolved["subcategory_id"] = None
    if "frequency" in fields_set and body.frequency == "monthly" and "month" not in fields_set:
        resolved["month"] = None

    await _validate_scope(
        session,
        current_user.id,
        account_id=resolved["account_id"],
        currency=resolved["currency"],
        category_id=resolved["category_id"],
        subcategory_id=resolved["subcategory_id"],
    )
    _validate_recurrence(resolved["frequency"], resolved["month"])

    for field in fields_set:
        setattr(reminder, field, values[field])
    if "category_id" in fields_set and body.category_id is None:
        reminder.subcategory_id = None
    if "frequency" in fields_set and body.frequency == "monthly" and "month" not in fields_set:
        reminder.month = None

    await session.commit()
    await session.refresh(reminder)
    return reminder


@router.delete("/{reminder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_reminder(
    reminder_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    reminder = await _get_owned_reminder(session, reminder_id, current_user.id)
    await session.execute(
        delete(Notification).where(
            Notification.user_id == current_user.id,
            Notification.reminder_id == reminder.id,
            Notification.status == "pending",
        )
    )
    await session.delete(reminder)
    await session.commit()
