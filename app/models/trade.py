from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


@dataclass(frozen=True)
class Trade:
    signature: str
    timestamp: int | None
    wallet: str
    side: str
    mint: str
    sol_amount: Decimal
    token_amount: Decimal
    program: str = "pump.fun"
    latency_ms: dict[str, Any] = field(default_factory=dict)
    token_decimals: int | None = None
    gross_sol: Decimal | None = None
    fee_sol: Decimal | None = None
    net_sol: Decimal | None = None
    tx_fee_sol: Decimal | None = None

    @classmethod
    def from_summary(
        cls, summary: dict, *, latency_ms: dict[str, Any] | None = None
    ) -> "Trade":
        return cls(
            signature=summary["signature"],
            timestamp=summary.get("timestamp"),
            wallet=summary["wallet"],
            side=summary["side"],
            mint=summary["mint"],
            sol_amount=_decimal(summary["sol_amount"]) or Decimal(0),
            token_amount=_decimal(summary["token_amount"]) or Decimal(0),
            program=summary.get("program", "pump.fun"),
            latency_ms=latency_ms or {},
            token_decimals=summary.get("token_decimals"),
            gross_sol=_decimal(summary.get("gross_sol")),
            fee_sol=_decimal(summary.get("fee_sol")),
            net_sol=_decimal(summary.get("net_sol")),
            tx_fee_sol=_decimal(summary.get("tx_fee_sol")),
        )

    @property
    def timestamp_human(self) -> str | None:
        if self.timestamp is None:
            return None
        return datetime.fromtimestamp(self.timestamp, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )

    def to_dict(self) -> dict:
        return {
            "signature": self.signature,
            "timestamp": self.timestamp,
            "timestamp_human": self.timestamp_human,
            "wallet": self.wallet,
            "side": self.side,
            "mint": self.mint,
            "sol_amount": str(self.sol_amount),
            "token_amount": str(self.token_amount),
            "program": self.program,
            "latency_ms": self.latency_ms,
            "token_decimals": self.token_decimals,
            "gross_sol": str(self.gross_sol) if self.gross_sol is not None else None,
            "fee_sol": str(self.fee_sol) if self.fee_sol is not None else None,
            "net_sol": str(self.net_sol) if self.net_sol is not None else None,
            "tx_fee_sol": (
                str(self.tx_fee_sol) if self.tx_fee_sol is not None else None
            ),
        }
