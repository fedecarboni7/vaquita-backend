import logging
import uuid
import csv
import io
from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_FLOOR
from typing import Annotated, Literal

import filetype
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BeforeValidator
from sqlalchemy import func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth import get_current_user
from app.database import get_session
from app.models.account import Account
from app.models.category import Category
from app.models.notification import Notification
from app.models.subcategory import Subcategory
from app.models.transaction import Transaction, TransactionType
from app.models.user import User
from app.schemas.expenses import (
    PaginatedTransactionsResponse,
    TransactionCreate,
    TransactionResponse,
    TransactionUpdate,
)
from app.schemas.expense_summary import ExpenseSummaryResponse
from app.services.expense_filters import apply_transaction_filters, validate_currency
from app.services.expense_summary import (
    build_expense_summary_query,
    parse_month_bounds,
    pivot_expense_summary,
    validate_month_shape,
)
from app.services.r2 import delete_receipt, get_receipt_signed_url, upload_receipt
from app.services.upload_rate_limit import check_and_increment_upload_usage

router = APIRouter(prefix="/expenses", tags=["expenses"])
MONEY_SCALE = Decimal("0.01")
RECEIPT_MAX_SIZE_BYTES = 1 * 1024 * 1024
RECEIPT_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
MonthParam = Annotated[str, BeforeValidator(validate_month_shape)]
CurrencyParam = Annotated[Literal["ARS", "USD"], BeforeValidator(validate_currency)]
logger = logging.getLogger(__name__)


def _add_months(base_date: date, months: int) -> date:
    month_index = (base_date.month - 1) + months
    target_year = base_date.year + (month_index // 12)
    target_month = (month_index % 12) + 1
    target_day = min(base_date.day, monthrange(target_year, target_month)[1])
    return date(target_year, target_month, target_day)


def _build_installment_description(
    base_description: str,
    total_amount: Decimal,
    installment_number: int,
    installments: int,
) -> str:
    return f"{base_description} (Total: ${total_amount:.2f} - Cuota {installment_number}/{installments})"


def _build_transaction(
    *,
    user_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    transaction_type: TransactionType,
    account_id: uuid.UUID,
    category_id: uuid.UUID | None,
    subcategory_id: uuid.UUID | None,
    description: str,
    note: str | None,
    installments: int | None,
    account_destination_id: uuid.UUID | None,
    to_amount: Decimal | None,
    affects_balance: bool,
    expense_date: date,
) -> Transaction:
    return Transaction(
        id=uuid.uuid4(),
        user_id=user_id,
        amount=amount,
        currency=currency,
        type=transaction_type,
        account_id=account_id,
        category_id=category_id,
        subcategory_id=subcategory_id,
        description=description,
        note=note,
        installments=installments,
        account_destination_id=account_destination_id,
        to_amount=to_amount,
        affects_balance=affects_balance,
        expense_date=expense_date,
    )


def _normalize_transfer_to_amount(
    to_amount_raw: Decimal | float | int | None,
) -> Decimal | None:
    if to_amount_raw is None:
        return None

    to_amount = Decimal(str(to_amount_raw)).quantize(MONEY_SCALE)
    if to_amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="to_amount must be greater than 0",
        )

    return to_amount


async def _get_account_for_user(
    session: AsyncSession,
    current_user: User,
    account_id: uuid.UUID,
) -> Account:
    result = await session.execute(
        select(Account).where(
            Account.id == account_id,
            Account.user_id == current_user.id,
        )
    )
    account = result.scalar_one_or_none()
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid account_id",
        )
    return account


def _validate_account_currency_match(
    account: Account,
    currency: str,
) -> None:
    if account.currency != currency:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"La cuenta '{account.name}' opera en {account.currency}. "
                f"No se puede registrar una transacción en {currency}."
            ),
        )


async def _get_subcategory(
    session: AsyncSession,
    current_user: User,
    subcategory_id: uuid.UUID,
) -> Subcategory:
    result = await session.execute(
        select(Subcategory)
        .options(selectinload(Subcategory.category))
        .where(Subcategory.id == subcategory_id, Subcategory.user_id == current_user.id)
    )
    subcategory = result.scalar_one_or_none()
    if not subcategory:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid subcategory_id")
    return subcategory


async def _get_category(
    session: AsyncSession,
    current_user: User,
    category_id: uuid.UUID,
) -> Category:
    result = await session.execute(
        select(Category).where(Category.id == category_id, Category.user_id == current_user.id)
    )
    category = result.scalar_one_or_none()
    if not category:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category_id")
    return category


async def _get_transaction_for_user(
    session: AsyncSession,
    current_user: User,
    transaction_id: uuid.UUID,
) -> Transaction:
    result = await session.execute(
        select(Transaction)
        .options(
            selectinload(Transaction.subcategory),
            selectinload(Transaction.category),
            selectinload(Transaction.source_account),
            selectinload(Transaction.destination_account),
        )
        .where(Transaction.id == transaction_id, Transaction.user_id == current_user.id)
    )
    transaction = result.scalar_one_or_none()
    if not transaction:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")
    return transaction


def _apply_list_expenses_filters(
    base_query,
    *,
    date_from: date | None,
    date_to: date | None,
    category: str | None,
    category_ids: list[uuid.UUID] | None,
    subcategory_id: uuid.UUID | None,
    subcategory_ids: list[uuid.UUID] | None,
    account: str | None,
    account_id: uuid.UUID | None,
    account_ids: list[uuid.UUID] | None,
    type: str | None,
    types: list[TransactionType] | None,
):
    if date_from:
        base_query = base_query.where(Transaction.expense_date >= date_from)
    if date_to:
        base_query = base_query.where(Transaction.expense_date <= date_to)

    if category_ids:
        base_query = base_query.where(Transaction.category_id.in_(category_ids))
    elif category:
        base_query = base_query.where(Transaction.category.has(Category.name == category))

    if subcategory_ids:
        base_query = base_query.where(Transaction.subcategory_id.in_(subcategory_ids))
    elif subcategory_id:
        base_query = base_query.where(Transaction.subcategory_id == subcategory_id)

    account_ids_to_filter = account_ids if account_ids else ([account_id] if account_id else None)
    if account_ids_to_filter:
        # A transfer should match when the selected account is either source or destination.
        base_query = base_query.where(
            or_(
                Transaction.account_id.in_(account_ids_to_filter),
                Transaction.account_destination_id.in_(account_ids_to_filter),
            )
        )
    elif account:
        base_query = base_query.where(
            or_(
                Transaction.source_account.has(Account.name == account),
                Transaction.destination_account.has(Account.name == account),
            )
        )

    if types:
        base_query = base_query.where(Transaction.type.in_(types))
    elif type:
        try:
            legacy_type = TransactionType(type)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid transaction type '{type}'",
            ) from exc
        base_query = base_query.where(Transaction.type == legacy_type)

    return base_query


def _format_csv_decimal(value: Decimal | float | int | None) -> str:
    if value is None:
        return ""

    return f"{Decimal(str(value)).quantize(MONEY_SCALE):.2f}"


def _build_transactions_csv_rows(transactions: list[Transaction]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(
        [
            "date",
            "type",
            "amount",
            "currency",
            "account_name",
            "category_name",
            "subcategory_name",
            "account_destination_name",
            "to_amount",
            "to_currency",
            "description",
        ]
    )

    for transaction in transactions:
        is_transfer = transaction.type == TransactionType.transfer
        writer.writerow(
            [
                transaction.expense_date.isoformat(),
                transaction.type.value,
                _format_csv_decimal(transaction.amount),
                transaction.currency,
                transaction.account or "",
                "" if is_transfer else (transaction.category_name or ""),
                "" if is_transfer else (transaction.subcategory_name or ""),
                transaction.account_destination if is_transfer else "",
                _format_csv_decimal(transaction.to_amount) if is_transfer else "",
                transaction.account_destination_currency if (is_transfer and transaction.to_amount is not None) else "",
                transaction.description or "",
            ]
        )

    return output.getvalue()


async def _get_transactions_for_export(
    session: AsyncSession,
    current_user: User,
) -> list[Transaction]:
    result = await session.execute(
        select(Transaction)
        .options(
            selectinload(Transaction.subcategory),
            selectinload(Transaction.category),
            selectinload(Transaction.source_account),
            selectinload(Transaction.destination_account),
        )
        .where(Transaction.user_id == current_user.id)
        .order_by(Transaction.expense_date.asc(), Transaction.created_at.asc())
    )
    return list(result.scalars().all())


@router.get("/export")
async def export_expenses_csv(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    transactions = await _get_transactions_for_export(session, current_user)
    csv_content = _build_transactions_csv_rows(transactions)
    filename = f"transactions-{date.today().isoformat()}.csv"

    return StreamingResponse(
        iter([csv_content]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/available-months", response_model=list[str])
async def get_available_months(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[str]:
    month_bucket = func.date_trunc(literal("month"), Transaction.expense_date)
    result = await session.execute(
        select(month_bucket).where(Transaction.user_id == current_user.id).order_by(month_bucket).distinct()
    )
    return [bucket.strftime("%Y-%m") for bucket in result.scalars()]


@router.get("/summary", response_model=ExpenseSummaryResponse)
async def get_expenses_summary(
    month: MonthParam = Query(..., pattern=r"^\d{4}-\d{2}$"),
    types: list[TransactionType] | None = Query(None),
    account_ids: list[uuid.UUID] | None = Query(None),
    category_ids: list[uuid.UUID] | None = Query(None),
    subcategory_ids: list[uuid.UUID] | None = Query(None),
    uncategorized: bool = Query(False),
    no_subcategory: bool = Query(False),
    search: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ExpenseSummaryResponse:
    month_start, month_end = parse_month_bounds(month)
    query = build_expense_summary_query(user_id=current_user.id)
    # The shared list filter owns month, type, account, category and subcategory
    # semantics. For "sin categoría"/"sin subcategoría" the list omits the ID
    # filters, so the summary does the same and applies the OR logic below.
    query = _apply_list_expenses_filters(
        query,
        date_from=month_start,
        date_to=month_end,
        category=None,
        category_ids=None if uncategorized else category_ids,
        subcategory_id=None,
        subcategory_ids=None if no_subcategory else subcategory_ids,
        account=None,
        account_id=None,
        account_ids=account_ids,
        type=None,
        types=types,
    )
    query = apply_transaction_filters(
        query,
        uncategorized=uncategorized,
        category_ids=category_ids,
        no_subcategory=no_subcategory,
        subcategory_ids=subcategory_ids,
        search=search,
    )
    result = await session.execute(query)
    return ExpenseSummaryResponse(month=month, totals=pivot_expense_summary(result.all()))


@router.get("", response_model=PaginatedTransactionsResponse)
async def list_expenses(
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    category: str | None = Query(None),
    category_ids: list[uuid.UUID] | None = Query(None),
    subcategory_id: uuid.UUID | None = Query(None),
    subcategory_ids: list[uuid.UUID] | None = Query(None),
    account: str | None = Query(None),
    account_id: uuid.UUID | None = Query(None),
    account_ids: list[uuid.UUID] | None = Query(None),
    type: str | None = Query(None),
    types: list[TransactionType] | None = Query(None),
    search: str | None = Query(None),
    uncategorized: bool = Query(False),
    no_subcategory: bool = Query(False),
    currency: CurrencyParam | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> PaginatedTransactionsResponse:
    base_query = select(Transaction).where(Transaction.user_id == current_user.id)
    # As in the summary, "sin categoría"/"sin subcategoría" replace the ID
    # filters with an OR/null condition applied by the shared filter helper.
    base_query = _apply_list_expenses_filters(
        base_query,
        date_from=date_from,
        date_to=date_to,
        category=category,
        category_ids=None if uncategorized else category_ids,
        subcategory_id=subcategory_id,
        subcategory_ids=None if no_subcategory else subcategory_ids,
        account=account,
        account_id=account_id,
        account_ids=account_ids,
        type=type,
        types=types,
    )
    base_query = apply_transaction_filters(
        base_query,
        uncategorized=uncategorized,
        category_ids=category_ids,
        no_subcategory=no_subcategory,
        subcategory_ids=subcategory_ids,
        search=search,
        currency=currency,
    )

    count_result = await session.execute(select(func.count()).select_from(base_query.subquery()))
    total = count_result.scalar_one()

    items_query = (
        base_query.options(
            selectinload(Transaction.subcategory),
            selectinload(Transaction.category),
            selectinload(Transaction.source_account),
            selectinload(Transaction.destination_account),
        )
        .order_by(
            Transaction.expense_date.desc(),
            Transaction.created_at.desc(),
            Transaction.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(items_query)
    items = result.scalars().all()

    return PaginatedTransactionsResponse(
        items=items,
        total=total,
        has_more=(offset + limit) < total,
    )


@router.post("", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def create_expense(
    body: TransactionCreate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> TransactionResponse:
    linked_notification = None
    if body.notification_id is not None:
        if body.type != "expense":
            raise HTTPException(status_code=400, detail="Una notificación solo puede registrarse como gasto")
        linked_notification = await session.scalar(
            select(Notification)
            .where(Notification.id == body.notification_id, Notification.user_id == current_user.id)
            .with_for_update()
        )
        if linked_notification is None:
            raise HTTPException(status_code=404, detail="Notificación no encontrada")
        if linked_notification.type != "reminder" or linked_notification.status != "pending":
            raise HTTPException(status_code=409, detail="La notificación no está pendiente de registro")

    if body.subcategory_id:
        subcategory = await _get_subcategory(session, current_user, body.subcategory_id)
        if body.category_id:
            if subcategory.category_id != body.category_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="subcategory_id does not belong to category",
                )
        else:
            # Derive category from the subcategory when not explicitly provided
            body.category_id = subcategory.category_id
    elif body.category_id:
        await _get_category(session, current_user, body.category_id)

    source_account = await _get_account_for_user(session, current_user, body.account_id)
    _validate_account_currency_match(source_account, body.currency)

    destination_account: Account | None = None
    destination_account_id: uuid.UUID | None = None
    transfer_to_amount: Decimal | None = None
    if body.type == "transfer":
        if body.account_destination_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="account_destination_id is required for transfer",
            )
        destination_account = await _get_account_for_user(
            session,
            current_user,
            body.account_destination_id,
        )
        destination_account_id = destination_account.id
    elif body.to_amount is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="to_amount is only valid for transfer",
        )

    transaction_type = TransactionType(body.type)
    total_amount = Decimal(str(body.amount)).quantize(MONEY_SCALE)

    if body.type == "transfer":
        transfer_to_amount = _normalize_transfer_to_amount(body.to_amount)
        if transfer_to_amount is None and destination_account is not None:
            # Keep previous same-currency behavior unless to_amount is explicitly provided.
            _validate_account_currency_match(destination_account, body.currency)

    if body.installments is not None:
        installments = body.installments
        if installments <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="installments must be greater than 0",
            )

        installment_amount = (total_amount / installments).quantize(MONEY_SCALE, rounding=ROUND_FLOOR)
        residual = (total_amount - (installment_amount * installments)).quantize(MONEY_SCALE)

        transactions: list[Transaction] = []
        for index in range(installments):
            installment_number = index + 1
            current_amount = installment_amount
            if installment_number == installments:
                current_amount += residual

            transactions.append(
                _build_transaction(
                    user_id=current_user.id,
                    amount=current_amount,
                    currency=body.currency,
                    transaction_type=transaction_type,
                    account_id=source_account.id,
                    category_id=body.category_id,
                    subcategory_id=body.subcategory_id,
                    description=_build_installment_description(
                        base_description=body.description,
                        total_amount=total_amount,
                        installment_number=installment_number,
                        installments=installments,
                    ),
                    note=body.note,
                    installments=installments,
                    account_destination_id=destination_account_id,
                    to_amount=None,
                    affects_balance=body.affects_balance,
                    expense_date=_add_months(body.expense_date, index),
                )
            )

        session.add_all(transactions)
        created_transaction_id = transactions[0].id
    else:
        transaction = _build_transaction(
            user_id=current_user.id,
            amount=total_amount,
            currency=body.currency,
            transaction_type=transaction_type,
            account_id=source_account.id,
            category_id=body.category_id,
            subcategory_id=body.subcategory_id,
            description=body.description,
            note=body.note,
            installments=body.installments,
            account_destination_id=destination_account_id,
            to_amount=transfer_to_amount,
            affects_balance=body.affects_balance,
            expense_date=body.expense_date,
        )
        session.add(transaction)
        created_transaction_id = transaction.id

    if linked_notification is not None:
        await session.flush()
        linked_notification.status = "registered"
        linked_notification.transaction_id = created_transaction_id
        linked_notification.resolved_at = datetime.now(timezone.utc)

    await session.commit()
    return await _get_transaction_for_user(session, current_user, created_transaction_id)


@router.put("/{transaction_id}", response_model=TransactionResponse)
async def update_expense(
    transaction_id: uuid.UUID,
    body: TransactionUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> TransactionResponse:
    transaction = await _get_transaction_for_user(session, current_user, transaction_id)

    update_data = body.model_dump(exclude_unset=True)
    if "amount" in update_data and update_data["amount"] is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="amount must be a number greater than 0",
        )

    if "amount" in update_data and update_data["amount"] <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="amount must be greater than 0",
        )

    if "affects_balance" in update_data and update_data["affects_balance"] is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="affects_balance must be a boolean",
        )

    if "type" in update_data:
        update_data["type"] = TransactionType(update_data["type"])

    resolved_currency = update_data.get("currency", transaction.currency)
    resolved_account_id = update_data.get("account_id", transaction.account_id)
    resolved_type = update_data.get("type", transaction.type)
    resolved_destination_id = update_data.get(
        "account_destination_id",
        transaction.account_destination_id,
    )
    resolved_to_amount = update_data.get("to_amount", transaction.to_amount)

    if resolved_account_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="account_id is required",
        )

    source_account = await _get_account_for_user(session, current_user, resolved_account_id)
    _validate_account_currency_match(source_account, resolved_currency)

    if resolved_type == TransactionType.transfer:
        if resolved_destination_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="account_destination_id is required for transfer",
            )
        destination_account = await _get_account_for_user(session, current_user, resolved_destination_id)
        if resolved_to_amount is None:
            _validate_account_currency_match(destination_account, resolved_currency)
            update_data["to_amount"] = None
        else:
            update_data["to_amount"] = _normalize_transfer_to_amount(resolved_to_amount)
    else:
        update_data["account_destination_id"] = None
        update_data["to_amount"] = None

    if "category_id" in update_data and update_data["category_id"] is not None:
        await _get_category(session, current_user, update_data["category_id"])

    if "subcategory_id" in update_data:
        new_subcategory_id = update_data["subcategory_id"]
        if new_subcategory_id is not None:
            subcategory = await _get_subcategory(session, current_user, new_subcategory_id)
            category_id = update_data.get("category_id", transaction.category_id)
            if category_id and subcategory.category_id != category_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="subcategory_id does not belong to category",
                )
    elif "category_id" in update_data and transaction.subcategory_id is not None:
        subcategory = await _get_subcategory(session, current_user, transaction.subcategory_id)
        new_category_id = update_data.get("category_id")
        if new_category_id and subcategory.category_id != new_category_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Current subcategory_id does not belong to category",
            )

    for field, value in update_data.items():
        setattr(transaction, field, value)

    await session.commit()
    return await _get_transaction_for_user(session, current_user, transaction.id)


@router.post("/{transaction_id}/receipt")
async def upload_transaction_receipt(
    transaction_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    transaction = await _get_transaction_for_user(session, current_user, transaction_id)

    await check_and_increment_upload_usage(session, current_user.id)

    file_bytes = await file.read()
    if len(file_bytes) > RECEIPT_MAX_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="El comprobante no puede superar 1MB",
        )

    kind = filetype.guess(file_bytes)
    if kind is None or kind.mime not in RECEIPT_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Tipo de archivo no permitido",
        )

    if transaction.receipt_url:
        try:
            await delete_receipt(transaction.receipt_url)
        except Exception:
            logger.exception("Failed to delete previous receipt from R2")

    object_key = await upload_receipt(
        file_bytes=file_bytes,
        content_type=kind.mime,
        user_id=str(current_user.id),
        transaction_id=str(transaction.id),
    )

    transaction.receipt_url = object_key
    await session.commit()

    signed_url = await get_receipt_signed_url(object_key)
    return {"receipt_url": signed_url}


@router.get("/{transaction_id}/receipt")
async def get_transaction_receipt(
    transaction_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    transaction = await _get_transaction_for_user(session, current_user, transaction_id)

    if not transaction.receipt_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")

    signed_url = await get_receipt_signed_url(transaction.receipt_url)
    return {"receipt_url": signed_url}


@router.delete("/{transaction_id}/receipt", status_code=status.HTTP_204_NO_CONTENT)
async def delete_transaction_receipt(
    transaction_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    transaction = await _get_transaction_for_user(session, current_user, transaction_id)

    if not transaction.receipt_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")

    try:
        await delete_receipt(transaction.receipt_url)
    except Exception:
        logger.exception("Failed to delete receipt from R2")

    transaction.receipt_url = None
    await session.commit()


@router.delete("/{transaction_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_expense(
    transaction_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    transaction = await _get_transaction_for_user(session, current_user, transaction_id)

    if transaction.receipt_url:
        try:
            await delete_receipt(transaction.receipt_url)
        except Exception:
            logger.exception("Failed to delete receipt before removing transaction")

    await session.delete(transaction)
    await session.commit()
