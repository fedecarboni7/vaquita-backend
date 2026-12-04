import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict


class NotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    type: Literal["reminder", "card_due"]
    status: Literal["pending", "registered", "dismissed"]
    due_date: date
    title: str
    amount: Decimal | None
    currency: Literal["ARS", "USD"] | None
    account_id: uuid.UUID | None
    category_id: uuid.UUID | None
    subcategory_id: uuid.UUID | None
    reminder_id: uuid.UUID | None
    transaction_id: uuid.UUID | None
    created_at: datetime
    resolved_at: datetime | None


class NotificationListResponse(BaseModel):
    items: list[NotificationRead]
    pending_count: int
