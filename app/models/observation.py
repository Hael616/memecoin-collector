from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class ObservationSnapshot:
    """Historical immutable snapshot of token state at a scheduled observation checkpoint.
    
    Captures both target timing (intended checkpoint) and actual capture time.
    Activity metrics (buy_volume, sell_volume, etc.) are derived from observed trades.
    All source/provenance information must be traceable to on-chain or external authority.
    """
    entry_snapshot_id: str
    wallet_address: str
    token_mint: str
    observed_at: datetime
    elapsed_seconds: int
    target_at: datetime | None = None
    market_data_time: datetime | None = None
    market_data_age_ms: float | None = None
    
    # Token state metrics
    price: Decimal | None = None
    market_cap: Decimal | None = None
    market_cap_sol: Decimal | None = None
    liquidity: Decimal | None = None
    liquidity_unit: str | None = None
    liquidity_sol: Decimal | None = None
    price_sol: Decimal | None = None
    
    # Activity metrics derived from observed trades
    buy_volume: Decimal | None = None
    sell_volume: Decimal | None = None
    total_volume: Decimal | None = None
    net_flow: Decimal | None = None
    buy_count: int | None = None
    sell_count: int | None = None
    interval_buy_volume: Decimal | None = None
    interval_sell_volume: Decimal | None = None
    interval_total_volume: Decimal | None = None
    interval_net_flow: Decimal | None = None
    interval_buy_count: int | None = None
    interval_sell_count: int | None = None
    volume_basis: str | None = None
    volume_source: str | None = None
    volume_start_at: datetime | None = None
    volume_end_at: datetime | None = None
    
    # Bonding-curve state
    bonding_curve_complete: bool | None = None
    virtual_sol_reserves: int | None = None
    virtual_token_reserves: int | None = None
    
    source: str = "unknown"
    raw_reference: dict[str, Any] | None = None
