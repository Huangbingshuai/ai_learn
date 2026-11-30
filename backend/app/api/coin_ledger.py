from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select, tuple_

from app.api.dependencies import DB, CurrentUser
from app.api.errors import ApiError, ErrorView, not_found
from app.db import CoinLedgerEntry, User

router = APIRouter(
    responses={401: {"model": ErrorView}, 404: {"model": ErrorView}, 422: {"model": ErrorView}}
)


class CoinLedgerItem(BaseModel):
    transactionId: str
    category: Literal["GAIN", "SPEND"]
    entryType: str
    title: str
    description: str | None = None
    coinDelta: int
    balanceAfter: int
    createdAt: datetime


class CoinLedgerPage(BaseModel):
    coinBalance: int
    items: list[CoinLedgerItem]
    nextCursor: str | None = None


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        decoded = b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True).decode("ascii")
        timestamp, transaction_id = decoded.split("|")
        created_at = datetime.fromisoformat(timestamp)
        if created_at.utcoffset() is None:
            raise ValueError("Expected a timezone")
        return created_at, str(UUID(transaction_id))
    except (ValueError, UnicodeError, Base64Error):
        raise ApiError(422, "INVALID_CURSOR", "金币明细的翻页位置无效，请返回后重试。") from None


@router.get("/coin-ledger")
def list_coin_ledger(
    db: DB,
    user_id: CurrentUser,
    cursor: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    category: Annotated[Literal["GAIN", "SPEND"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> CoinLedgerPage:
    user = db.get(User, user_id)
    if user is None:
        raise not_found()
    statement = select(CoinLedgerEntry).where(CoinLedgerEntry.user_id == user_id)
    if category is not None:
        statement = statement.where(CoinLedgerEntry.category == category)
    if cursor is not None:
        created_at, transaction_id = _parse_cursor(cursor)
        statement = statement.where(
            tuple_(CoinLedgerEntry.created_at, CoinLedgerEntry.id) < (created_at, transaction_id)
        )
    entries = db.scalars(
        statement.order_by(CoinLedgerEntry.created_at.desc(), CoinLedgerEntry.id.desc()).limit(
            limit + 1
        )
    ).all()
    page_entries = entries[:limit]
    next_cursor = None
    if len(entries) > limit:
        last = page_entries[-1]
        next_cursor = urlsafe_b64encode(
            f"{last.created_at.isoformat()}|{last.id}".encode()
        ).decode()
    return CoinLedgerPage(
        coinBalance=user.coin_balance,
        items=[
            CoinLedgerItem(
                transactionId=entry.id,
                category=entry.category,
                entryType=entry.entry_type,
                title=entry.title,
                description=entry.description,
                coinDelta=entry.coin_delta,
                balanceAfter=entry.balance_after,
                createdAt=entry.created_at,
            )
            for entry in page_entries
        ],
        nextCursor=next_cursor,
    )
