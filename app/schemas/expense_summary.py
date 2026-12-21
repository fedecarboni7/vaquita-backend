from pydantic import BaseModel


class CurrencyTotals(BaseModel):
    income: float
    expenses: float
    balance: float


class ExpenseSummaryResponse(BaseModel):
    month: str
    totals: dict[str, CurrencyTotals]
