from uuid import UUID

from pydantic_core import PydanticCustomError
from sqlalchemy import Select, and_, or_

from app.models.account import Account
from app.models.category import Category
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction, TransactionType

VALID_CURRENCIES = {"ARS", "USD"}


def validate_currency(value: str) -> str:
    normalized = value.upper() if isinstance(value, str) else value
    if normalized not in VALID_CURRENCIES:
        raise PydanticCustomError("currency", "La moneda debe ser ARS o USD")
    return normalized


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def apply_transaction_filters(
    query: Select,
    *,
    uncategorized: bool,
    category_ids: list[UUID] | None,
    no_subcategory: bool,
    subcategory_ids: list[UUID] | None,
    search: str | None,
    currency: str | None = None,
) -> Select:
    """Apply the filters the transactions page used to apply in the browser.

    The joins are all one-to-one through nullable foreign keys, so they do not
    duplicate rows in either the items query or the count query.
    """
    if uncategorized:
        uncategorized_condition = Transaction.category_id.is_(None)
        if category_ids:
            uncategorized_condition = or_(
                uncategorized_condition,
                Transaction.category_id.in_(category_ids),
            )
        query = query.where(and_(uncategorized_condition, Transaction.type != TransactionType.transfer))

    if no_subcategory:
        no_subcategory_condition = Transaction.subcategory_id.is_(None)
        if subcategory_ids:
            no_subcategory_condition = or_(
                no_subcategory_condition,
                Transaction.subcategory_id.in_(subcategory_ids),
            )
        query = query.where(and_(no_subcategory_condition, Transaction.type != TransactionType.transfer))

    if search and search.strip():
        pattern = f"%{_escape_like(search)}%"
        query = (
            query.outerjoin(Category, Category.id == Transaction.category_id)
            .outerjoin(Subcategory, Subcategory.id == Transaction.subcategory_id)
            .outerjoin(Account, Account.id == Transaction.account_id)
            .where(
                or_(
                    Transaction.description.ilike(pattern, escape="\\"),
                    Transaction.note.ilike(pattern, escape="\\"),
                    Category.name.ilike(pattern, escape="\\"),
                    Subcategory.name.ilike(pattern, escape="\\"),
                    Account.name.ilike(pattern, escape="\\"),
                )
            )
        )

    if currency is not None:
        query = query.where(Transaction.currency == currency)

    return query
