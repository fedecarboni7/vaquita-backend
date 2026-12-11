from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CurrencyCode = Literal["ARS", "USD"]


class PendingDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["expense", "income", "transfer"] | None = None
    amount: float | None = None
    to_amount: float | None = None
    description: str | None = None
    account_id: str | None = None
    account_destination_id: str | None = None
    category_id: str | None = None
    subcategory_id: str | None = None
    expense_date: str | None = None
    currency: CurrencyCode | None = None
    installments: int | None = None
    note: str | None = None


class QuerySpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    metric: Literal["sum", "count", "avg"]
    tx_type: Literal["expense", "income"]
    group_by: Literal["category", "subcategory", "account", "month", "day_of_week", "none"] = "none"
    category_scope: Literal["used", "unused"] = "used"
    category: str | None = None
    subcategory: str | None = None
    account: str | None = None
    period: Literal["this_month", "last_month", "last_30_days", "this_year", "all_time", "custom"] = "this_month"
    date_from: str | None = None
    date_to: str | None = None
    currency: CurrencyCode | None = None
    order: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=5, ge=1, le=10)


class ParseOutput(BaseModel):
    kind: Literal["transaction", "query", "chat"]
    reply: str | None = None
    tx_type: Literal["expense", "income", "transfer"] | None = None
    starts_new_transaction: bool = False
    amount: float | None = None
    to_amount: float | None = None
    description: str | None = None
    account: str | None = None
    account_destination: str | None = None
    category: str | None = None
    subcategory: str | None = None
    date: str | None = None
    currency: CurrencyCode | None = None
    installments: int | None = None
    note: str | None = None
    query: QuerySpec | None = None
