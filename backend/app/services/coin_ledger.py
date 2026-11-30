from datetime import datetime

from app.db import CoinLedgerEntry


def add_coin_ledger_entry(
    db,
    *,
    user_id: str,
    source_type: str,
    source_id: str,
    entry_type: str,
    title: str,
    description: str | None,
    coin_delta: int,
    balance_after: int,
    created_at: datetime,
) -> None:
    if coin_delta == 0:
        return
    db.add(
        CoinLedgerEntry(
            user_id=user_id,
            source_type=source_type,
            source_id=source_id,
            category="GAIN" if coin_delta > 0 else "SPEND",
            entry_type=entry_type,
            title=title,
            description=description[:300] if description else None,
            coin_delta=coin_delta,
            balance_after=balance_after,
            created_at=created_at,
        )
    )
