import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CurrencyCode = Literal["ARS", "USD"]
FrequencyCode = Literal["monthly", "yearly"]


class ReminderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=255)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode | None = None
    account_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    subcategory_id: uuid.UUID | None = None
    frequency: FrequencyCode
    day_of_month: int = Field(ge=1, le=31)
    month: int | None = Field(default=None, ge=1, le=12)
    active: bool = True

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("El título no puede estar vacío")
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_frequency_month(self):
        if self.frequency == "yearly" and self.month is None:
            raise ValueError("El mes es obligatorio para recordatorios anuales")
        if self.frequency == "monthly" and self.month is not None:
            raise ValueError("El mes solo corresponde a recordatorios anuales")
        return self


class ReminderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode | None = None
    account_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    subcategory_id: uuid.UUID | None = None
    frequency: FrequencyCode | None = None
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    month: int | None = Field(default=None, ge=1, le=12)
    active: bool | None = None

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("El título no puede estar vacío")
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.upper() if isinstance(value, str) else value


class ReminderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    title: str
    amount: Decimal | None
    currency: CurrencyCode | None
    account_id: uuid.UUID | None
    category_id: uuid.UUID | None
    subcategory_id: uuid.UUID | None
    frequency: FrequencyCode
    day_of_month: int
    month: int | None
    active: bool
    created_at: datetime
