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
    signature_received_at: datetime | None = None
    retrieval_started_at: datetime | None = None
    retrieval_completed_at: datetime | None = None
    parsed_at: datetime | None = None
    detected_at: datetime | None = None
    token_decimals: int | None = None
    token_price_sol_at_entry: Decimal | None = None
    gross_sol_spent: Decimal | None = None
    fee_sol: Decimal | None = None
    tx_fee_sol: Decimal | None = None
    token_price_sol_at_entry_gross: Decimal | None = None
    market_cap_sol_at_entry: Decimal | None = None
    liquidity_sol_at_entry: Decimal | None = None
    token_price_at_entry: Decimal | None = None
    market_cap_at_entry: Decimal | None = None
    liquidity_at_entry: Decimal | None = None
    source: str = "on_chain"
    raw_reference: dict[str, Any] | None = None

    @property
    def entry_key(self) -> str:
        """Stable identity for one wallet's entry in a transaction.

        A Solana transaction can move balances for more than one watched
        wallet, so the signature alone is not a unique entry key.
        """
        return f"{self.transaction_signature}:{self.wallet_address}"

    @classmethod
    def from_trade(
        cls,
        trade: Trade,
        *,
        observed_at: datetime,
        snapshot_created_at: datetime | None = None,
        slot: int | None = None,
        raw_reference: dict[str, Any] | None = None,
        onchain_state: dict[str, Any] | None = None,
        timing: dict[str, datetime | None] | None = None,
    ) -> "EntrySnapshot":
        if trade.side != "buy":
            raise ValueError("Entry snapshots can only be created from buy trades")

        timing = timing or {}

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

        state = onchain_state or {}
        token_decimals = trade.token_decimals
        if token_decimals is None:
            token_decimals = state.get("token_decimals")

        token_price_sol_at_entry = None
        if trade.token_amount > 0:
            token_price_sol_at_entry = Decimal(
                str(trade.sol_amount)
            ) / Decimal(str(trade.token_amount))

        fee_sol = (
            Decimal(str(trade.fee_sol)) if trade.fee_sol is not None else None
        )
        gross_sol = (
            Decimal(str(trade.gross_sol))
            if trade.gross_sol is not None
            else Decimal(str(trade.sol_amount)) + (fee_sol or Decimal(0))
        )
        tx_fee_sol = (
            Decimal(str(trade.tx_fee_sol))
            if trade.tx_fee_sol is not None
            else None
        )
        token_price_sol_at_entry_gross = None
        if trade.token_amount > 0:
            token_price_sol_at_entry_gross = gross_sol / Decimal(
                str(trade.token_amount)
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
            signature_received_at=timing.get("signature_received_at"),
            retrieval_started_at=timing.get("retrieval_started_at"),
            retrieval_completed_at=timing.get("retrieval_completed_at"),
            parsed_at=timing.get("parsed_at"),
            detected_at=timing.get("detected_at"),
            token_decimals=token_decimals,
            token_price_sol_at_entry=token_price_sol_at_entry,
            gross_sol_spent=gross_sol,
            fee_sol=fee_sol,
            tx_fee_sol=tx_fee_sol,
            token_price_sol_at_entry_gross=token_price_sol_at_entry_gross,
            market_cap_sol_at_entry=state.get("market_cap_sol"),
            liquidity_sol_at_entry=state.get("liquidity_sol"),
            raw_reference=raw_reference,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_key": self.entry_key,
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
            "signature_received_at": (
                self.signature_received_at.isoformat()
                if self.signature_received_at is not None
                else None
            ),
            "retrieval_started_at": (
                self.retrieval_started_at.isoformat()
                if self.retrieval_started_at is not None
                else None
            ),
            "retrieval_completed_at": (
                self.retrieval_completed_at.isoformat()
                if self.retrieval_completed_at is not None
                else None
            ),
            "parsed_at": (
                self.parsed_at.isoformat()
                if self.parsed_at is not None
                else None
            ),
            "detected_at": (
                self.detected_at.isoformat()
                if self.detected_at is not None
                else None
            ),
            "sol_spent": str(self.sol_spent),
            "token_amount": str(self.token_amount),
            "token_decimals": self.token_decimals,
            "token_price_sol_at_entry": (
                str(self.token_price_sol_at_entry)
                if self.token_price_sol_at_entry is not None
                else None
            ),
            "gross_sol_spent": (
                str(self.gross_sol_spent)
                if self.gross_sol_spent is not None
                else None
            ),
            "fee_sol": str(self.fee_sol) if self.fee_sol is not None else None,
            "tx_fee_sol": (
                str(self.tx_fee_sol) if self.tx_fee_sol is not None else None
            ),
            "token_price_sol_at_entry_gross": (
                str(self.token_price_sol_at_entry_gross)
                if self.token_price_sol_at_entry_gross is not None
                else None
            ),
            "market_cap_sol_at_entry": (
                str(self.market_cap_sol_at_entry)
                if self.market_cap_sol_at_entry is not None
                else None
            ),
            "liquidity_sol_at_entry": (
                str(self.liquidity_sol_at_entry)
                if self.liquidity_sol_at_entry is not None
                else None
            ),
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
