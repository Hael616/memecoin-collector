from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class Trade:
    signature: str
    timestamp: int | None
    wallet: str
    side: str
    mint: str
    sol_amount: float
    token_amount: float
    program: str = "pump.fun"
    latency_ms: dict[str, float] = field(default_factory=dict)
    token_decimals: int | None = None
    gross_sol: float | None = None
    fee_sol: float | None = None
    net_sol: float | None = None
    tx_fee_sol: float | None = None

    @classmethod
    def from_summary(
        cls, summary: dict, *, latency_ms: dict[str, float] | None = None
    ) -> "Trade":
        return cls(
            signature=summary["signature"],
            timestamp=summary.get("timestamp"),
            wallet=summary["wallet"],
            side=summary["side"],
            mint=summary["mint"],
            sol_amount=float(summary["sol_amount"]),
            token_amount=float(summary["token_amount"]),
            program=summary.get("program", "pump.fun"),
            latency_ms=latency_ms or {},
            token_decimals=summary.get("token_decimals"),
            gross_sol=summary.get("gross_sol"),
            fee_sol=summary.get("fee_sol"),
            net_sol=summary.get("net_sol"),
            tx_fee_sol=summary.get("tx_fee_sol"),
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
            "sol_amount": self.sol_amount,
            "token_amount": self.token_amount,
            "program": self.program,
            "latency_ms": self.latency_ms,
            "token_decimals": self.token_decimals,
            "gross_sol": self.gross_sol,
            "fee_sol": self.fee_sol,
            "net_sol": self.net_sol,
            "tx_fee_sol": self.tx_fee_sol,
        }
