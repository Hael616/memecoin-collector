from datetime import datetime
from typing import Any

from app.models.entry_snapshot import EntrySnapshot
from app.models.trade import Trade


def create_entry_snapshot(
    trade: Trade,
    *,
    observed_at: datetime,
    snapshot_created_at: datetime | None = None,
    slot: int | None = None,
    raw_reference: dict[str, Any] | None = None,
    onchain_state: dict[str, Any] | None = None,
    timing: dict[str, datetime | None] | None = None,
) -> EntrySnapshot:
    return EntrySnapshot.from_trade(
        trade,
        observed_at=observed_at,
        snapshot_created_at=snapshot_created_at,
        slot=slot,
        raw_reference=raw_reference,
        onchain_state=onchain_state,
        timing=timing,
    )
