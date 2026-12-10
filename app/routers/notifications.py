import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_session
from app.models.notification import Notification
from app.models.user import User
from app.schemas.notifications import (
    NotificationCountsResponse,
    NotificationListResponse,
    NotificationRead,
)
from app.services.notification_generation import generate_pending_notifications
from app.services.reminder_recurrence import get_argentina_today

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> NotificationListResponse:
    await generate_pending_notifications(session, current_user.id)
    today = get_argentina_today()
    result = await session.execute(
        select(Notification)
        .where(
            Notification.user_id == current_user.id,
            Notification.status == "pending",
            or_(Notification.snoozed_until.is_(None), Notification.snoozed_until <= today),
        )
        .order_by(Notification.due_date.asc(), Notification.created_at.asc())
    )
    items = list(result.scalars().all())
    unread_count = sum(1 for item in items if item.read_at is None)
    return NotificationListResponse(
        items=items,
        pending_count=len(items),
        unread_count=unread_count,
    )


@router.post("/mark-read", response_model=NotificationCountsResponse)
async def mark_notifications_read(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> NotificationCountsResponse:
    await session.execute(
        update(Notification)
        .where(
            Notification.user_id == current_user.id,
            Notification.status == "pending",
            Notification.read_at.is_(None),
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    await session.commit()

    today = get_argentina_today()
    counts = await session.execute(
        select(
            func.count(Notification.id),
            func.count(Notification.id).filter(Notification.read_at.is_(None)),
        ).where(
            Notification.user_id == current_user.id,
            Notification.status == "pending",
            or_(Notification.snoozed_until.is_(None), Notification.snoozed_until <= today),
        )
    )
    pending_count, unread_count = counts.one()
    return NotificationCountsResponse(
        pending_count=pending_count,
        unread_count=unread_count,
    )


@router.post("/{notification_id}/snooze", response_model=NotificationRead)
async def snooze_notification(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> NotificationRead:
    notification = await session.scalar(
        select(Notification)
        .where(Notification.id == notification_id, Notification.user_id == current_user.id)
        .with_for_update()
    )
    if notification is None:
        raise HTTPException(status_code=404, detail="Notificación no encontrada")
    if notification.status != "pending":
        raise HTTPException(status_code=409, detail="La notificación ya fue resuelta")
    if notification.due_date <= get_argentina_today() + timedelta(days=1):
        raise HTTPException(status_code=409, detail="La notificación vence mañana o ya venció")

    notification.snoozed_until = notification.due_date - timedelta(days=1)
    notification.read_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(notification)
    return notification


@router.post("/{notification_id}/dismiss", response_model=NotificationRead)
async def dismiss_notification(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> NotificationRead:
    notification = await session.scalar(
        select(Notification)
        .where(Notification.id == notification_id, Notification.user_id == current_user.id)
        .with_for_update()
    )
    if notification is None:
        raise HTTPException(status_code=404, detail="Notificación no encontrada")
    if notification.status != "pending":
        raise HTTPException(status_code=409, detail="La notificación ya fue resuelta")

    notification.status = "dismissed"
    notification.resolved_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(notification)
    return notification
