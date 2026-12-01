import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_session
from app.models.notification import Notification
from app.models.user import User
from app.schemas.notifications import NotificationListResponse, NotificationRead
from app.services.notification_generation import generate_pending_notifications

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> NotificationListResponse:
    await generate_pending_notifications(session, current_user.id)
    result = await session.execute(
        select(Notification)
        .where(Notification.user_id == current_user.id, Notification.status == "pending")
        .order_by(Notification.due_date.asc(), Notification.created_at.asc())
    )
    items = list(result.scalars().all())
    return NotificationListResponse(items=items, pending_count=len(items))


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
