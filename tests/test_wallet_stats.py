from decimal import Decimal
from pathlib import Path

import pytest

from app.analytics.wallet_stats import (
    buy_gross_sol,
    format_report,
    load_performance,
    sell_net_sol,
    summarize_trades,
)
from app.database.repositories import TradeRepository
from app.models.trade import Trade


def make_trade(
    *,
    side: str,
    token_amount: float,
    sol_amount: float,
    gross_sol: float | None = None,
    fee_sol: float | None = None,
    net_sol: float | None = None,
    tx_fee_sol: float | None = None,
    mint: str = "mint",
    signature: str = "sig",
    wallet: str = "wallet",
    timestamp: int = 1_710_000_000,
) -> Trade:
    return Trade(
        signature=signature,
        timestamp=timestamp,
        wallet=wallet,
        side=side,
        mint=mint,
        sol_amount=sol_amount,
        token_amount=token_amount,
        gross_sol=gross_sol,
        fee_sol=fee_sol,
        net_sol=net_sol,
        tx_fee_sol=tx_fee_sol,
    )


def live_buy() -> Trade:
    return make_trade(
        side="buy",
        token_amount=27_353.737237,
        sol_amount=0.009876542,
        gross_sol=0.01,
        fee_sol=0.000123458,
        net_sol=0.009876542,
        tx_fee_sol=0.000045,
        signature="buy",
    )


def live_sell() -> Trade:
    return make_trade(
        side="sell",
        token_amount=-27_353.737237,
        sol_amount=0.009911375,
        gross_sol=0.009911375,
        fee_sol=0.000123894,
        net_sol=0.009787481,
        tx_fee_sol=0.000045,
        signature="sell",
    )


def test_buy_gross_and_sell_net_helpers_use_explicit_fields():
    assert buy_gross_sol(live_buy()) == Decimal("0.01")
    assert sell_net_sol(live_sell()) == Decimal("0.009787481")


def test_round_trip_uses_gross_cost_and_net_proceeds():
    performance = summarize_trades([live_buy(), live_sell()])

    assert len(performance.round_trips) == 1
    mint = performance.round_trips[0]
    assert mint.tokens_bought == Decimal("27353.737237")
    assert mint.tokens_sold == Decimal("27353.737237")
    assert mint.open_tokens == Decimal("0")
    assert mint.cost_basis_sol == Decimal("0.010045")
    assert mint.proceeds_sol == Decimal("0.009742481")
    assert mint.realized_pnl_sol == Decimal("-0.000302519")
    assert float(mint.realized_pnl_pct) == pytest.approx(-3.0116, abs=1e-4)
    assert performance.realized_pnl_sol == Decimal("-0.000302519")


def test_round_trip_pnl_before_network_fees_excludes_network_fees():
    mint = summarize_trades([live_buy(), live_sell()]).round_trips[0]

    assert mint.traded_gross_cost_sol == Decimal("0.01")
    assert mint.pnl_before_network_fee_sol == Decimal("-0.000212519")
    assert float(mint.pnl_before_network_fee_pct) == pytest.approx(
        -2.12519, abs=1e-4
    )


def test_partial_sell_allocates_cost_proportionally():
    buy = make_trade(
        side="buy",
        token_amount=100.0,
        sol_amount=0.0099,
        gross_sol=0.01,
        fee_sol=0.0001,
        net_sol=0.0099,
        tx_fee_sol=0.000045,
    )
    sell = make_trade(
        side="sell",
        token_amount=-40.0,
        sol_amount=0.006,
        gross_sol=0.006,
        fee_sol=0.00006,
        net_sol=0.00594,
        tx_fee_sol=0.000045,
        signature="sell",
    )

    mint = summarize_trades([buy, sell]).round_trips[0]

    assert mint.sold_ratio == Decimal("0.4")
    assert mint.open_tokens == Decimal("60.0")
    assert mint.cost_basis_sol == Decimal("0.004018")
    assert mint.proceeds_sol == Decimal("0.005895")
    assert mint.realized_pnl_sol == Decimal("0.001877")
    assert mint.traded_gross_cost_sol == Decimal("0.004")
    assert mint.pnl_before_network_fee_sol == Decimal("0.00194")


def test_open_position_has_no_realized_pnl():
    performance = summarize_trades([live_buy()])

    assert performance.round_trips == ()
    assert len(performance.open_positions) == 1
    assert performance.realized_pnl_sol == Decimal("0")
    assert performance.open_positions[0].open_tokens == Decimal("27353.737237")


def test_unmatched_sell_is_excluded_from_pnl():
    sell = make_trade(
        side="sell",
        token_amount=-10.0,
        sol_amount=0.005,
        gross_sol=0.005,
        fee_sol=0.00005,
        net_sol=0.00495,
        tx_fee_sol=0.000045,
    )

    performance = summarize_trades([sell])

    assert performance.round_trips == ()
    assert len(performance.unmatched_sells) == 1
    mint = performance.unmatched_sells[0]
    assert mint.is_unmatched is True
    assert mint.realized_pnl_sol == Decimal("0")
    assert mint.cost_basis_sol == Decimal("0")
    assert mint.proceeds_sol == Decimal("0")
    assert mint.unmatched_sell_tokens == Decimal("10.0")
    assert mint.unmatched_sell_net_sol == Decimal("0.004905")
    assert mint.pnl_before_network_fee_sol == Decimal("0")
    assert performance.realized_pnl_sol == Decimal("0")
    assert "unmatched sell" in format_report(performance)


def test_partially_matched_sell_only_counts_costed_proceeds():
    # A sell larger than the recorded buy: only the bought share is costed and
    # its proceeds count. The excess tokens must not become profit.
    buy = make_trade(
        side="buy",
        token_amount=240_458.716576,
        sol_amount=0.19723162,
        gross_sol=0.1992,
        fee_sol=0.00196838,
        net_sol=0.19723162,
        tx_fee_sol=0.000009,
        signature="buy",
    )
    sell = make_trade(
        side="sell",
        token_amount=-15_502_641.854748,
        sol_amount=2.984274325,
        gross_sol=2.984274325,
        fee_sol=0.036713918,
        net_sol=2.947560407,
        tx_fee_sol=0.000009,
        signature="sell",
    )

    performance = summarize_trades([buy, sell])
    mint = performance.round_trips[0]

    assert mint.unmatched_sell_tokens == Decimal("15262183.138172")
    assert mint.matched_sell_tokens == Decimal("240458.716576")
    assert mint.matched_sell_ratio == pytest.approx(
        Decimal("0.015510821886293826602455949228520631344068884773879")
    )
    assert mint.cost_basis_sol == Decimal("0.199209")
    assert mint.proceeds_sol == pytest.approx(
        Decimal("0.045718944874671762617483062804046551446738542420168")
    )
    assert mint.realized_pnl_sol == pytest.approx(
        Decimal("-0.15349005512532823738251693719595344855326145757983")
    )
    assert mint.realized_pnl_sol < 0
    assert mint.pnl_before_network_fee_sol == pytest.approx(
        Decimal("-0.15348091552793126073807751509241039186757936095987")
    )
    assert mint.unmatched_sell_net_sol == pytest.approx(
        Decimal("2.9018324621253282373825169371959534485532614575798")
    )
    assert performance.realized_pnl_sol == pytest.approx(mint.realized_pnl_sol)
    assert "unmatched sell tokens" in format_report(performance)


def test_legacy_rows_fall_back_without_explicit_gross_and_net():
    buy = make_trade(
        side="buy",
        token_amount=100.0,
        sol_amount=0.0099,
        fee_sol=0.0001,
        signature="legacy-buy",
    )
    sell = make_trade(
        side="sell",
        token_amount=-100.0,
        sol_amount=0.0098,
        fee_sol=0.0001,
        signature="legacy-sell",
    )

    assert buy_gross_sol(buy) == Decimal("0.0100")
    assert sell_net_sol(sell) == Decimal("0.0097")

    mint = summarize_trades([buy, sell]).round_trips[0]
    assert mint.cost_basis_sol == Decimal("0.0100")
    assert mint.proceeds_sol == Decimal("0.0097")
    assert mint.realized_pnl_sol == Decimal("-0.0003")


def test_performance_groups_multiple_mints():
    second_buy = make_trade(
        side="buy",
        token_amount=10.0,
        sol_amount=0.001,
        gross_sol=0.001,
        fee_sol=0.00001,
        net_sol=0.00099,
        tx_fee_sol=0.000005,
        mint="mint-2",
        signature="buy-2",
    )
    second_sell = make_trade(
        side="sell",
        token_amount=-10.0,
        sol_amount=0.002,
        gross_sol=0.002,
        fee_sol=0.00002,
        net_sol=0.00198,
        tx_fee_sol=0.000005,
        mint="mint-2",
        signature="sell-2",
    )

    performance = summarize_trades(
        [live_buy(), live_sell(), second_buy, second_sell]
    )

    assert len(performance.round_trips) == 2
    assert performance.win_count == 1
    assert performance.loss_count == 1


def test_repository_round_trips_new_trade_fields(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    repository.save_trade(live_buy())
    repository.save_trade(live_sell())

    trades = repository.get_trades()

    assert [trade.signature for trade in trades] == ["buy", "sell"]
    stored_buy = trades[0]
    assert stored_buy.gross_sol == Decimal("0.01")
    assert stored_buy.fee_sol == Decimal("0.000123458")
    assert stored_buy.net_sol == Decimal("0.009876542")
    assert stored_buy.tx_fee_sol == Decimal("0.000045")

    assert repository.get_trades(wallet="other") == []
    assert len(repository.get_trades(wallet="wallet")) == 2


def test_load_performance_reads_database(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    repository.save_trade(live_buy())
    repository.save_trade(live_sell())

    performance = load_performance(database, "wallet")

    assert performance.realized_pnl_sol == Decimal("-0.000302519")
