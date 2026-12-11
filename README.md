# Solana memecoin collector

[![CI](https://github.com/Hael616/memecoin-collector/actions/workflows/ci.yml/badge.svg)](https://github.com/Hael616/memecoin-collector/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A Python service that watches one or more Solana wallets for Pump.fun and Pump
AMM trades, stores each trade and buy entry, and records how the token behaves
after the buy.

It is a research and data-collection system, not a trading bot: every number it
reports is derived from on-chain evidence, labeled with its source, and
reproducible from the stored raw transactions.

## What it does

1. Subscribes to Solana `logsSubscribe` for the configured wallets over
   WebSocket.
2. Filters Pump.fun / Pump AMM buy and sell instructions and fetches the full
   transaction over RPC.
3. Parses the trade into a normalized `Trade` (mint, side, SOL amount, token
   amount, latency).
4. Creates an immutable entry snapshot for every buy.
5. Observes the token at fixed checkpoints after a buy, recording price, market
   cap, liquidity, bonding-curve state, and cumulative trade activity.
6. Persists trades, entry snapshots, and observation checkpoints in SQLite.

Sells stop any active observation for the same mint.

## Architecture

```mermaid
flowchart LR
    W[Watched wallets] --> WS[Solana WSS<br/>logsSubscribe]
    WS --> DET[Pump.fun / PumpSwap<br/>instruction detection]
    DET --> RPC[Solana RPC<br/>getTransaction]
    RPC --> RAW[(raw_transactions)]
    RPC --> PARSE[Parser and<br/>fee accounting]
    PARSE --> TRADES[(trades)]
    PARSE --> ENTRY[Entry snapshot<br/>from same transaction]
    ENTRY --> OBS[Target-time<br/>observation scheduler]
    OBS --> STATE[On-chain pool and<br/>curve state]
    OBS --> CHECKS[(observation_snapshots)]
    TRADES --> ANALYTICS[PnL, positions,<br/>wallet intelligence]
    CHECKS --> ANALYTICS
    TRADES --> BACKTEST[Deterministic<br/>backtest]
    CHECKS --> BACKTEST
```

Collection, parsing, and analytics are separate layers. Raw transactions are
persisted before parsing, so a parser change can be replayed against historical
evidence without touching the chain. All reports are read-only: they query the
stored data and never write to the collector database.

The reasoning behind the main technical choices is recorded in
[docs/design-decisions.md](docs/design-decisions.md), and the next planned work
is in [docs/roadmap.md](docs/roadmap.md).

## Metrics and units

SOL is the canonical unit. Token prices, market caps, and liquidity are derived
entirely on-chain, so collection does not depend on any external market-data
provider:

- `price_sol` — SOL per UI token. On the bonding curve this is
  `virtual_sol_reserves / virtual_token_reserves`; on PumpSwap it is
  `effective_quote_reserves / base_vault`, where effective quote reserves are
  the quote vault plus PumpSwap's signed `virtual_quote_reserves`. For
  non-WSOL quotes the quote asset is converted to SOL using its deepest WSOL
  market.
- `market_cap_sol` — `token_total_supply_ui * price_sol`.
- `liquidity_sol` — `2 *` the effective SOL-side reserves (virtual SOL on the
  curve, effective quote reserves on PumpSwap).
- `token_price_sol_at_entry` — the wallet's curve fill:
  `sol_spent / token_amount`.
- `token_price_sol_at_entry_gross` — the all-in fill including Pump.fun fees:
  `(sol_spent + fee_sol) / token_amount`.

Entry snapshots use the transaction itself for the exact post-trade state:
Pump.fun's `TradeEvent` on the bonding curve, and the PumpSwap pool vault
balances plus the pool's virtual quote reserves for AMM buys. This avoids
comparing the fill to a snapshot read seconds later, after other trades have
moved the price.

Pump.fun trade rows keep three SOL bases:

- `gross_sol` — total swap value before Pump.fun fees. For buys this is the
  full wallet debit, including the protocol and creator fees; for sells it is
  the gross curve output.
- `fee_sol` — Pump.fun protocol plus creator fees.
- `net_sol` — after Pump.fun fees. For buys this is the amount that reached the
  curve; for sells it is the amount returned to the wallet before the network
  fee.
- `tx_fee_sol` — Solana network fee from transaction metadata.

For a round trip after Pump.fun fees, compare buy `gross_sol` with sell
`net_sol`. Comparing buy `sol_amount` with sell `sol_amount` measures the curve
price move and omits the buy fee, so it understates the loss on a losing round
trip. Temporary associated-token-account rent is excluded from these fields.

PumpSwap WSOL trades are costed from the pool quote vault and its fee transfers,
not the wallet's native SOL delta, because Jupiter routes often move wrapped SOL
through temporary token accounts. Trades with no SOL settlement are skipped so a
token-to-token swap does not appear as a zero-value sell.

When a bonding curve reports complete, the collector resolves the PumpSwap pool
and switches the same observation window to the pool's vaults. It never keeps
returning the frozen curve price after graduation. PumpSwap, Raydium AMM v4,
and Raydium CPMM pools are decoded on-chain. Pool discovery prefers
`getProgramAccounts`; when the RPC rejects that method, DexScreener pair hints
are used and the selected pool is still verified by decoding it on-chain.

Mint decimals are read from the mint account and cached. USD values (`price`,
`market_cap`, `liquidity`) are optional enrichment: when a SOL/USD rate is
available they are derived from the SOL-denominated fields, otherwise they stay
`null`. When a DEX layout is not decoded on-chain, the reverse conversion fills
missing SOL values from labeled external USD data (`external_usd/sol`).
DexScreener and Bitquery are optional and never block collection.

## Requirements

- Python 3.10+
- A Solana RPC/WSS endpoint
- The public address of the wallet to monitor

Optional: a Bitquery API key for supplementary market data. DexScreener is used
without a key.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set at least `WALLET_ADDRESS`. Do not commit `.env`.

Install test dependencies when working on the code:

```bash
pip install -r requirements-dev.txt
```

## Configuration

All settings are read from the environment through `app/config.py`
(`python-dotenv` loads `.env` automatically).

| Variable | Default | Purpose |
| --- | --- | --- |
| `WALLET_ADDRESS` | none | Wallet to monitor (single-wallet shorthand) |
| `WALLET_ADDRESSES` | none | Comma-separated wallets; falls back to `WALLET_ADDRESS` |
| `SOLANA_RPC_URL` | `https://api.mainnet.solana.com` | HTTP RPC endpoint |
| `SOLANA_WSS_URL` | `wss://api.mainnet.solana.com` | WebSocket RPC endpoint |
| `DATABASE_PATH` | `data/memecoin_collector.db` | SQLite database path |
| `OBSERVATION_SECONDS` | `180` | Total post-entry observation window |
| `OBSERVATION_INTERVAL_SECONDS` | `10` | Spacing between checkpoints |
| `OBSERVE_AFTER_SELL` | `1` | Keep observing the token after the wallet sells |
| `SIGNATURE_BACKFILL_SECONDS` | `0` | Signature polling interval; `0` disables it |
| `SIGNATURE_BACKFILL_LIMIT` | `50` | Signatures fetched per wallet per poll |
| `SIGNATURE_BACKFILL_MAX_PER_CYCLE` | `10` | Global signatures scheduled per backfill cycle |
| `RPC_RATE_LIMIT_COOLDOWN_SECONDS` | `30` | Cooldown after an RPC rate-limit response |
| `FAILED_SIGNATURE_RETRY_SECONDS` | `300` | Delay before retrying a failed transaction fetch |
| `ONCHAIN_STATE_REFRESH_SECONDS` | `10` | On-chain state refresh interval |
| `SUPPLEMENTARY_STATE_REFRESH_SECONDS` | `30` | DexScreener/Bitquery refresh interval |
| `SUPPLEMENTARY_MISSING_RETRY_SECONDS` | `5` | Retry interval when supplementary fields are missing |
| `BITQUERY_GRAPHQL_URL` | `https://streaming.bitquery.io/graphql` | Bitquery endpoint |
| `BITQUERY_API_KEY` | none | Optional Bitquery API key |

Checkpoints default to 10, 20, ..., 180 seconds after the entry transaction
time. The list is derived from `OBSERVATION_SECONDS` and
`OBSERVATION_INTERVAL_SECONDS`. A checkpoint more than 5 seconds late is
skipped rather than recorded at the wrong target time. By default the window
keeps running after a sell so post-entry behavior is not censored by the exit;
set `OBSERVE_AFTER_SELL=0` to stop at the sell.

Observation activity is explicit about scope and basis:

- `buy_volume` / `sell_volume` / `total_volume` / `net_flow` are
  **cumulative gross SOL** from entry to the checkpoint.
- `interval_*` fields are the gross SOL flow inside just that checkpoint
  interval.
- Counts have the same cumulative/interval split.
- Rows carry `volume_basis=gross_sol`, `volume_source=observed_trades`, and the
  entry-to-checkpoint `volume_start_at` / `volume_end_at` window.

External `volume` values from providers remain separate enrichment and are not
mixed with observed-trade volumes.

Backfill schedules at most `SIGNATURE_BACKFILL_MAX_PER_CYCLE` signatures
across all wallets per cycle, rotating the starting wallet so none is starved.
It stops scheduling while the RPC is cooling down. On the free tier, start
with `SIGNATURE_BACKFILL_SECONDS=3` and `SIGNATURE_BACKFILL_LIMIT=5`.

## Run

Start the collector:

```bash
python -m app.main
```

It connects to the WebSocket endpoint, prints the subscription response, then
processes trade events until stopped with `Ctrl+C`.

## Database

The collector writes to `DATABASE_PATH` (default
`data/memecoin_collector.db`). Tables:

- `trades` — every parsed Pump.fun buy/sell, keyed by `(signature, wallet)`
- `raw_transactions` — raw RPC evidence keyed by signature, for replay/audit
- `wallets` — discovered wallets admitted into the monitor
- `seen_signatures` — per-wallet processed-signature memory for backfill
- `entry_snapshots` — one immutable snapshot per buy, keyed by `entry_key`
- `observations` — observation window state per entry
- `observation_snapshots` — token state and trade activity at each checkpoint

`entry_key` is `signature:wallet`, so a transaction that moves balances for two
watched wallets produces two independent trades, entries, observation windows,
and positions. Opening an older database rewrites the trade primary key and
derives entry keys from the existing signature and wallet.

SOL and token amounts are stored as decimal `TEXT` and handled with `Decimal`
end to end. Opening a database that still has legacy `REAL` trade columns
rewrites the `trades` table once, preserving each value's decimal text.

## Timing and provenance

Entry snapshots preserve the full detection chain separately:

- `signature_received_at`
- `retrieval_started_at`
- `retrieval_completed_at`
- `parsed_at`
- `detected_at`
- `observed_at`
- `snapshot_created_at`

Trade `latency_json` also records the derived retrieval, parser, detection, and
signature-to-retrieval durations. Observations store `market_data_time` and
`market_data_age_ms` alongside the checkpoint, so a value captured from a stale
refresh is distinguishable from one captured at the target time.

Inspect new checkpoints live:

```bash
python -m app.database.watch --interval 1
```

Clear all rows while keeping the schema:

```bash
python -m app.database.reset        # asks for confirmation
python -m app.database.reset --yes  # skip the prompt
```

The `data/` directory and SQLite files are gitignored.

## Fomo wallet discovery

Fomo is a discovery/enrichment source, not a trade source. Import discovered
wallets into the local registry; at startup the monitor merges them with
`WALLET_ADDRESSES` and still verifies every trade from Solana data:

```bash
python -m app.sources.fomo --file wallets.json
python -m app.sources.fomo --file wallets.txt
python -m app.sources.fomo --list
```

JSON accepts a list of addresses, objects with `address`/`wallet` and optional
`label`/`metadata`, or a `{"wallets": [...]}` wrapper. Text files accept one
address per line, optionally `address,label`. Discovery metadata is stored
separately in the `wallets` table; it is never treated as proof of a trade.
Restart the collector to pick up newly imported wallets.

## Raw evidence and replay

Each fetched transaction is stored in `raw_transactions` before parsing, keyed
by signature and tagged with the parser version. Replay the current parser over
that evidence into a separate database (the source is never modified):

```bash
python -m app.database.replay \
  --source-database data/memecoin_collector.db \
  --target-database /tmp/replay.db

python -m app.database.replay --dry-run
```

Replay rebuilds normalized **trades** only. Historical entry market state and
observation checkpoints cannot be reconstructed from the transaction alone, so
they stay in the original database. The report shows unchanged, changed, and new
trades plus source trades that have no raw evidence.

## Wallet performance report

Report all-in realized performance from the stored trades:

```bash
python -m app.analytics.wallet_stats
python -m app.analytics.wallet_stats --json
python -m app.analytics.wallet_stats --database data/memecoin_collector.db
```

Buys are costed at `gross_sol` plus the Solana network fee; sells return
`net_sol` minus the Solana network fee. Pump.fun protocol and creator fees are
already inside gross/net. The report also shows PnL before network fees, and
excludes sells that have no recorded buy from realized PnL. When a sell is
larger than the recorded buy, only the bought share is costed and only that
share of the proceeds counts; the excess is reported as unmatched sell tokens.
Temporary associated-token-account rent is not included.

## Per-wallet table

Compare all configured wallets side by side:

```bash
python -m app.analytics.wallet_table
python -m app.analytics.wallet_table --json
python -m app.analytics.wallet_table --database data/memecoin_collector.db
```

The table shows buys, sells, round trips, realized PnL, open and unmatched
positions, plus entry count, priced/complete windows, final/MFE/MAE returns,
and how many exits happened before the window ended. Wallets are labeled
`wallet_1`, `wallet_2`, … so addresses are never printed.

## Wallet intelligence

Report behavioral aggregates for every configured wallet:

```bash
python -m app.analytics.intelligence
python -m app.analytics.intelligence --json
python -m app.analytics.intelligence --database data/memecoin_collector.db
python -m app.analytics.intelligence --wallet <address>
```

Each report covers:

- **Consistency**: win rate, profit factor, mean/median/standard deviation and
  coefficient of variation of realized returns, best/worst round trip, maximum
  consecutive losses, and realized/max multiples.
- **Holding and exit timing**: mean/median holding duration and time to peak.
- **Detection latency**: block-to-WSS, WSS-to-RPC, retrieval, parser, and
  detection percentiles. Backfilled signatures are marked with
  `ingest_mode=backfill` and excluded from WSS/block latency because their
  receipt time is the backfill time, not the original broadcast.
- **Preferred entry ranges**: entry counts and post-entry outcomes bucketed by
  entry market cap and liquidity in SOL.
- **Graduation behavior**: outcomes split by whether the token graduated within
  the observed window, plus entries whose graduation state was not observed.

## Positions and exits

Reconstruct complete positions with FIFO sell allocation:

```bash
python -m app.analytics.positions
python -m app.analytics.positions --json
python -m app.analytics.positions --database data/memecoin_collector.db
```

Each buy starts a position; sells are allocated FIFO across open positions. The
report shows tokens bought/sold/open, all-in cost basis, net proceeds, realized
and unrealized PnL, holding duration, exit price/time, maximum multiple,
time-to-peak, and max drawdown from the entry's observation window. Positions
are labeled `closed`, `partial`, or `open`; sells without a matching buy are
reported as unmatched tokens.

## Post-entry performance

Report how each bought token moved after entry:

```bash
python -m app.observation.performance
python -m app.observation.performance --json
python -m app.observation.performance --database data/memecoin_collector.db
```

Returns are measured from the wallet's all-in entry price
(`token_price_sol_at_entry_gross`). The report shows final return, best and
worst excursion (MFE/MAE), time to peak, max drawdown, checkpoint coverage,
and per-horizon averages. Entries with no observation window (for example a
historical backfill) are listed as not observed instead of being scored.
Stale backfills are also recorded in the `observations` table with a
`skipped:stale_entry` status, so the decision to skip them is auditable.
Non-WSOL AMM pools have no SOL checkpoint price and are counted as unpriced.
Complete and truncated windows are reported separately, and each entry shows
when the wallet exited, so holding-period returns are not confused with
full-window token behavior.

## Strategy backtest

Replay a fixed copy-entry strategy over stored entries and checkpoints:

```bash
python -m app.strategy.backtest
python -m app.strategy.backtest --json
python -m app.strategy.backtest --database data/memecoin_collector.db
python -m app.strategy.backtest --take-profit 50 --stop-loss 25 --max-holding 180
```

The simulation enters at the wallet's recorded pre-fee fill, applies entry and
exit slippage, charges protocol and network fees, and exits at the first
checkpoint that hits take-profit, stop-loss, or the holding limit. Trades with
no trigger by the last checkpoint are marked `open` and valued at that
checkpoint; entries with no SOL basis or no priced checkpoints are counted as
skipped, never guessed. The report shows realized/unrealized PnL, ROI on
deployed capital, win rate, profit factor, mean/median return, max drawdown,
holding time, and exit-reason counts.

Optional filters narrow the population by entry market cap, entry liquidity, or
graduation state (`--require-graduated yes|no`). The backtest is read-only: it
never writes to the collector database and never queries the chain.

## Tests

Install the development tooling and run the suite:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check app tests
.venv/bin/python -m pytest -q
```

Coverage:

```bash
.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing
```

CI runs ruff and pytest with a 75% coverage floor on every push and pull
request.

Tests cover transaction parsing, entry snapshots, on-chain curve decoding,
observation scheduling, market-data lifecycle, PumpSwap and Raydium pool state,
post-entry performance, wallet performance, positions, replay, and the
legacy-database migration.

## Layout

| Path | Role |
| --- | --- |
| `app/main.py` | Entry point; starts the wallet monitor |
| `app/config.py` | Environment-driven settings and program IDs |
| `app/sources/` | Solana RPC/WebSocket, Pump.fun, market data, and Fomo discovery |
| `app/detection/` | Pump.fun instruction/log parsing and trade classification |
| `app/observation/` | Post-entry checkpoint scheduling, capture, and performance reporting |
| `app/snapshots/` | Entry snapshot construction |
| `app/database/` | SQLite connection, repositories, wallet registry, replay, reset, and watch tools |
| `app/models/` | Dataclasses for trades, tokens, wallets, and snapshots |
| `app/analytics/` | All-in wallet trading performance, intelligence, and reporting CLI |
| `app/strategy/` | Deterministic backtesting over stored entries and observations |
| `docs/` | Project brief, design decisions, and roadmap |
| `tests/` | Parser, snapshot, observation, market-data, and analytics tests |

## Current limitations

- Watches one or more wallets from a comma-separated list.
- A transaction can produce one trade row per watched wallet involved, keyed by
  `(signature, wallet)`. Entry and observation identities use
  `entry_key = signature:wallet`, so two watched wallets in the same
  transaction keep separate trades, positions, and PnL.
- Supports Pump.fun, PumpSwap, Raydium AMM v4, and Raydium CPMM trade
  detection. Trades on other venues are not detected as trades, though their
  market data may still be enriched externally.
- Graduated PumpSwap, Raydium AMM v4, and Raydium CPMM pools are decoded
  on-chain. Raydium CLMM, Meteora, and Orca layouts are not decoded yet; their
  market data comes from DexScreener/Bitquery and is converted from USD to SOL
  when a SOL/USD price is available. Those values are labeled
  `external_usd/sol` and never overwrite on-chain SOL values.
- PumpSwap pools quoted in a non-SOL asset need an external quote/SOL rate:
  the quote asset's deepest WSOL pair is used, with a USD/SOL fallback. The
  pool price and reserves themselves remain on-chain.
- Rows written before the gross/fee/net accounting migration cannot recover the
  buy-side fee; the report falls back to the curve amount and marks those
  estimates as such.
- Logging uses `print`; there is no structured logging or metrics yet.
