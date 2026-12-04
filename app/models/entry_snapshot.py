from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.models.trade import Trade


@dataclass(frozen=True)
class EntrySnapshot:
    wallet_address: str
    token_mint: str
    transaction_signature: str
    slot: int | None
    transaction_time: datetime | None
    observed_at: datetime
    snapshot_created_at: datetime
    detection_latency_ms: float | None
    sol_spent: Decimal
    token_amount: Decimal
    token_price_at_entry: Decimal | None = None
    market_cap_at_entry: Decimal | None = None
    liquidity_at_entry: Decimal | None = None
    source: str = "on_chain"
    raw_reference: dict[str, Any] | None = None

    @classmethod
    def from_trade(
        cls,
        trade: Trade,
        *,
        observed_at: datetime,
        snapshot_created_at: datetime | None = None,
        slot: int | None = None,
        raw_reference: dict[str, Any] | None = None,
    ) -> "EntrySnapshot":
        if trade.side != "buy":
            raise ValueError("Entry snapshots can only be created from buy trades")

        transaction_time = (
            datetime.fromtimestamp(trade.timestamp, tz=timezone.utc)
            if trade.timestamp is not None
            else None
        )
        created_at = snapshot_created_at or observed_at
        latency_ms = None
        if transaction_time is not None:
            latency_ms = round(
                (observed_at - transaction_time).total_seconds() * 1000, 2
            )

        return cls(
            wallet_address=trade.wallet,
            token_mint=trade.mint,
            transaction_signature=trade.signature,
            slot=slot,
            transaction_time=transaction_time,
            observed_at=observed_at,
            snapshot_created_at=created_at,
            detection_latency_ms=latency_ms,
            sol_spent=Decimal(str(trade.sol_amount)),
            token_amount=Decimal(str(trade.token_amount)),
            raw_reference=raw_reference,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "wallet_address": self.wallet_address,
            "token_mint": self.token_mint,
            "transaction_signature": self.transaction_signature,
            "slot": self.slot,
            "transaction_time": (
                self.transaction_time.isoformat() if self.transaction_time else None
            ),
            "observed_at": self.observed_at.isoformat(),
            "snapshot_created_at": self.snapshot_created_at.isoformat(),
            "detection_latency_ms": self.detection_latency_ms,
            "sol_spent": str(self.sol_spent),
            "token_amount": str(self.token_amount),
            "token_price_at_entry": (
                str(self.token_price_at_entry)
                if self.token_price_at_entry is not None
                else None
            ),
            "market_cap_at_entry": (
                str(self.market_cap_at_entry)
                if self.market_cap_at_entry is not None
                else None
            ),
            "liquidity_at_entry": (
                str(self.liquidity_at_entry)
                if self.liquidity_at_entry is not None
                else None
            ),
            "source": self.source,
            "raw_reference": self.raw_reference,
        }
