import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

CurrencyCode = Literal["ARS", "USD"]
FrequencyCode = Literal["monthly", "yearly"]


class ReminderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    amount: Decimal | None = None
    currency: CurrencyCode | None = None
    account_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    subcategory_id: uuid.UUID | None = None
    frequency: FrequencyCode
    day_of_month: int
    month: int | None = None
    active: bool = True

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("El título no puede estar vacío")
        if len(value) > 255:
            raise ValueError("El título no puede superar 255 caracteres")
        return value

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= 0:
            raise ValueError("El monto debe ser mayor a 0")
        return value

    @field_validator("day_of_month")
    @classmethod
    def validate_day_of_month(cls, value: int) -> int:
        if value < 1 or value > 31:
            raise ValueError("El día debe estar entre 1 y 31")
        return value

    @field_validator("month")
    @classmethod
    def validate_month(cls, value: int | None) -> int | None:
        if value is not None and (value < 1 or value > 12):
            raise ValueError("El mes debe estar entre 1 y 12")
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

    title: str | None = None
    amount: Decimal | None = None
    currency: CurrencyCode | None = None
    account_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    subcategory_id: uuid.UUID | None = None
    frequency: FrequencyCode | None = None
    day_of_month: int | None = None
    month: int | None = None
    active: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("El título no puede estar vacío")
        if len(value) > 255:
            raise ValueError("El título no puede superar 255 caracteres")
        return value

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= 0:
            raise ValueError("El monto debe ser mayor a 0")
        return value

    @field_validator("day_of_month")
    @classmethod
    def validate_day_of_month(cls, value: int | None) -> int | None:
        if value is not None and (value < 1 or value > 31):
            raise ValueError("El día debe estar entre 1 y 31")
        return value

    @field_validator("month")
    @classmethod
    def validate_month(cls, value: int | None) -> int | None:
        if value is not None and (value < 1 or value > 12):
            raise ValueError("El mes debe estar entre 1 y 12")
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
