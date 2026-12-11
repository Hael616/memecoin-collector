from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class RawTransaction:
    """Immutable raw evidence captured from Solana RPC."""

    signature: str
    slot: int | None
    block_time: int | None
    fetched_at: datetime
    transaction: dict[str, Any]
    parser_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "signature": self.signature,
            "slot": self.slot,
            "block_time": self.block_time,
            "fetched_at": self.fetched_at.isoformat(),
            "parser_version": self.parser_version,
            "transaction": self.transaction,
        }
