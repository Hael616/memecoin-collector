"""Build a small, sanitized SQLite database for the demo reports.

Run from the repository root:

    python scripts/build_demo_db.py --output fixtures/demo_collector.db

The database contains only synthetic wallets, mints, signatures, trades, entry
snapshots, and observation checkpoints. No real wallet or RPC data is used.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.database.connection import get_connection  # noqa: E402
from app.database.repositories import TradeRepository  # noqa: E402
from app.database.wallets import WalletRepository  # noqa: E402
from app.models.entry_snapshot import EntrySnapshot  # noqa: E402
from app.models.observation import ObservationSnapshot  # noqa: E402
from app.models.trade import Trade  # noqa: E402

WALLET_A = "demo-wallet-a"
WALLET_B = "demo-wallet-b"
ENTRY_BASE = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
SUPPLY = Decimal("1000000")
USD_PER_SOL = Decimal("200")
TX_FEE = Decimal("0.000005")


def _decimal(value: object) -> Decimal:
    return Decimal(str(value))


def _trade(
    repository: TradeRepository,
    *,
    signature: str,
    wallet: str,
    side: str,
    mint: str,
    timestamp: int,
    gross_sol: Decimal,
    fee_sol: Decimal,
    net_sol: Decimal,
    token_amount: Decimal,
    index: int,
    program: str = "pump.fun",
) -> Trade:
    latency = {
        "ingest_mode": "wss",
        "block_to_wss_ms": round(820.0 + index * 7.5, 2),
        "wss_to_rpc_ms": round(22.0 + index * 1.5, 2),
        "rpc_to_parser_ms": round(17.0 + index * 0.4, 2),
        "retrieval_ms": round(22.0 + index * 1.5, 2),
        "retrieval_to_parser_ms": round(17.0 + index * 0.4, 2),
        "parser_to_detection_ms": 8.0,
        "signature_to_retrieval_ms": round(22.0 + index * 1.5, 2),
    }
    trade = Trade(
        signature=signature,
        timestamp=timestamp,
        wallet=wallet,
        side=side,
        mint=mint,
        sol_amount=net_sol if side == "buy" else gross_sol,
        token_amount=token_amount,
        program=program,
        latency_ms=latency,
        token_decimals=6,
        gross_sol=gross_sol,
        fee_sol=fee_sol,
        net_sol=net_sol,
        tx_fee_sol=TX_FEE,
    )
    repository.save_trade(trade)
    repository.mark_signature_seen(signature, (wallet,))
    return trade


def _entry(
    repository: TradeRepository,
    trade: Trade,
    *,
    liquidity_sol: Decimal,
    slot: int,
) -> EntrySnapshot:
    entry_time = datetime.fromtimestamp(trade.timestamp, tz=timezone.utc)
    observed_at = entry_time + timedelta(milliseconds=1200)
    basis = abs(trade.gross_sol) / abs(trade.token_amount)
    entry = EntrySnapshot.from_trade(
        trade,
        observed_at=observed_at,
        snapshot_created_at=observed_at,
        slot=slot,
        raw_reference={"fixture": True},
        onchain_state={
            "market_cap_sol": basis * SUPPLY,
            "liquidity_sol": liquidity_sol,
            "price_sol": basis,
            "token_total_supply": int(SUPPLY * Decimal(10) ** 6),
            "token_decimals": 6,
        },
        timing={
            "signature_received_at": entry_time,
            "retrieval_started_at": entry_time,
            "retrieval_completed_at": entry_time,
            "parsed_at": entry_time,
            "detected_at": entry_time,
        },
    )
    repository.save_entry_snapshot(entry)
    return entry


def _observation_times(entry: EntrySnapshot) -> list[datetime]:
    assert entry.transaction_time is not None
    return [
        entry.transaction_time + timedelta(seconds=elapsed)
        for elapsed in (10, 20, 30, 40, 50, 60)
    ]


def _observations(
    repository: TradeRepository,
    entry: EntrySnapshot,
    prices: list[Decimal],
    *,
    liquidity_sol: Decimal,
    graduated: bool = False,
) -> None:
    for step, (price, observed_at) in enumerate(
        zip(prices, _observation_times(entry), strict=True),
        start=1,
    ):
        elapsed = step * 10
        market_cap_sol = price * SUPPLY
        buy_volume = _decimal("0.20") * step
        sell_volume = _decimal("0.08") * step
        repository.save_observation_snapshot(
            ObservationSnapshot(
                entry_snapshot_id=entry.entry_key,
                wallet_address=entry.wallet_address,
                token_mint=entry.token_mint,
                observed_at=observed_at,
                target_at=observed_at,
                market_data_time=observed_at,
                market_data_age_ms=50.0,
                elapsed_seconds=elapsed,
                price=price * USD_PER_SOL,
                market_cap=market_cap_sol * USD_PER_SOL,
                market_cap_sol=market_cap_sol,
                liquidity=liquidity_sol * USD_PER_SOL,
                liquidity_unit="USD",
                liquidity_sol=liquidity_sol,
                price_sol=price,
                buy_volume=buy_volume,
                sell_volume=sell_volume,
                total_volume=buy_volume + sell_volume,
                net_flow=buy_volume - sell_volume,
                buy_count=step * 2,
                sell_count=step,
                interval_buy_volume=_decimal("0.20"),
                interval_sell_volume=_decimal("0.08"),
                interval_total_volume=_decimal("0.28"),
                interval_net_flow=_decimal("0.12"),
                interval_buy_count=2,
                interval_sell_count=1,
                volume_basis="gross_sol",
                volume_source="observed_trades",
                volume_start_at=entry.transaction_time,
                volume_end_at=observed_at,
                bonding_curve_complete=graduated,
                source="solana",
                raw_reference={"fixture": True},
            )
        )


def _complete_window(repository: TradeRepository, entry: EntrySnapshot) -> None:
    assert entry.transaction_time is not None
    started = entry.transaction_time
    ends = started + timedelta(seconds=60)
    with get_connection(repository.database_path) as connection:
        connection.execute(
            """
            INSERT OR REPLACE INTO observations (
                entry_key, started_at, ends_at, status
            ) VALUES (?, ?, ?, ?)
            """,
            (
                entry.entry_key,
                started.isoformat(),
                ends.isoformat(),
                "complete",
            ),
        )


def build_demo_database(output_path: str) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    repository = TradeRepository(str(path))
    wallets = WalletRepository(str(path))
    wallets.save_wallet(
        WALLET_A, label="demo-a", source="demo", metadata={"fixture": True}
    )
    wallets.save_wallet(
        WALLET_B, label="demo-b", source="demo", metadata={"fixture": True}
    )

    scenarios = [
        {
            "wallet": WALLET_A,
            "mint": "alpha-token",
            "offset": 0,
            "buy_gross": Decimal("1.0"),
            "buy_tokens": Decimal("9900"),
            "liquidity": Decimal("20"),
            "prices": [
                "0.00012",
                "0.00014",
                "0.00016",
                "0.00017",
                "0.00018",
                "0.00016",
            ],
            "sells": [
                (30, Decimal("4950"), "0.00014"),
                (60, Decimal("4950"), "0.00016"),
            ],
            "graduated": False,
        },
        {
            "wallet": WALLET_A,
            "mint": "beta-token",
            "offset": 300,
            "buy_gross": Decimal("1.0"),
            "buy_tokens": Decimal("19800"),
            "liquidity": Decimal("10"),
            "prices": [
                "0.000048",
                "0.000045",
                "0.000042",
                "0.000038",
                "0.000035",
                "0.000032",
            ],
            "sells": [(30, Decimal("19800"), "0.000042")],
            "graduated": False,
        },
        {
            "wallet": WALLET_A,
            "mint": "gamma-token",
            "offset": 600,
            "buy_gross": Decimal("0.5"),
            "buy_tokens": Decimal("4950"),
            "liquidity": Decimal("15"),
            "prices": [
                "0.000105",
                "0.00011",
                "0.000115",
                "0.00012",
                "0.000125",
                "0.00013",
            ],
            "sells": [],
            "graduated": False,
        },
        {
            "wallet": WALLET_B,
            "mint": "alpha-token",
            "offset": 900,
            "buy_gross": Decimal("1.0"),
            "buy_tokens": Decimal("9900"),
            "liquidity": Decimal("22"),
            "prices": [
                "0.00013",
                "0.00015",
                "0.00017",
                "0.00019",
                "0.00021",
                "0.00018",
            ],
            "sells": [(60, Decimal("9900"), "0.00018")],
            "graduated": True,
            "sell_program": "pump_amm",
        },
        {
            "wallet": WALLET_B,
            "mint": "beta-token",
            "offset": 1200,
            "buy_gross": Decimal("0.8"),
            "buy_tokens": Decimal("15840"),
            "liquidity": Decimal("9"),
            "prices": [
                "0.000046",
                "0.000042",
                "0.000038",
                "0.000034",
                "0.00003",
                "0.000026",
            ],
            "sells": [(40, Decimal("15840"), "0.000034")],
            "graduated": False,
        },
        {
            "wallet": WALLET_B,
            "mint": "delta-token",
            "offset": 1500,
            "buy_gross": Decimal("0.3"),
            "buy_tokens": Decimal("2970"),
            "liquidity": Decimal("12"),
            "prices": [
                "0.000105",
                "0.00011",
                "0.00012",
                "0.00013",
                "0.00014",
                "0.00015",
            ],
            "sells": [],
            "graduated": False,
        },
    ]

    for index, scenario in enumerate(scenarios):
        timestamp = int((ENTRY_BASE + timedelta(seconds=scenario["offset"])).timestamp())
        fee = scenario["buy_gross"] * Decimal("0.01")
        net = scenario["buy_gross"] - fee
        signature = f"buy-{index + 1:03d}"
        buy = _trade(
            repository,
            signature=signature,
            wallet=scenario["wallet"],
            side="buy",
            mint=scenario["mint"],
            timestamp=timestamp,
            gross_sol=scenario["buy_gross"],
            fee_sol=fee,
            net_sol=net,
            token_amount=scenario["buy_tokens"],
            index=index,
            program=scenario.get("buy_program", "pump.fun"),
        )
        entry = _entry(
            repository,
            buy,
            liquidity_sol=scenario["liquidity"],
            slot=1000 + index,
        )
        _observations(
            repository,
            entry,
            [_decimal(price) for price in scenario["prices"]],
            liquidity_sol=scenario["liquidity"],
            graduated=scenario["graduated"],
        )
        _complete_window(repository, entry)

        for sell_index, (offset, tokens, price) in enumerate(
            scenario["sells"], start=1
        ):
            gross = tokens * _decimal(price)
            sell_fee = gross * Decimal("0.01")
            _trade(
                repository,
                signature=f"sell-{index + 1:03d}-{sell_index}",
                wallet=scenario["wallet"],
                side="sell",
                mint=scenario["mint"],
                timestamp=timestamp + offset,
                gross_sol=gross,
                fee_sol=sell_fee,
                net_sol=gross - sell_fee,
                token_amount=-tokens,
                index=index * 10 + sell_index,
                program=scenario.get("sell_program", "pump.fun"),
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the sanitized demo collector database."
    )
    parser.add_argument(
        "--output",
        default="fixtures/demo_collector.db",
        help="Output SQLite path (default: fixtures/demo_collector.db).",
    )
    args = parser.parse_args(argv)
    build_demo_database(args.output)
    print(f"Wrote demo database to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
