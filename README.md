# Solana memecoin collector

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

On-chain research collector for Solana wallets trading Pump.fun and graduated
DEXs. It turns raw wallet activity into auditable trades, entry snapshots,
post-entry checkpoints, positions, and performance reports.

It is a research pipeline, **not a trading bot**. Execution is out of scope.

## What it answers

- Which tokens did a wallet buy or sell, when, and at what SOL price?
- What was the token's market state at entry?
- What did the token do after entry: MFE, MAE, drawdown, time to peak?
- How and when did the wallet exit, and what was the realized PnL?
- How consistent is the wallet across trades and market-cap ranges?
- Would a fixed copy-entry strategy have made money after fees and slippage?

## Quick start

Requires Python 3.12 and a Solana RPC/WSS endpoint.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set `WALLET_ADDRESS` or `WALLET_ADDRESSES` in `.env`, then:

```bash
python -m app.main
```

The monitor subscribes over WebSocket and logs trade events until `Ctrl+C`.
Never commit `.env`.

## Demo data and Docker

Run every report without an RPC endpoint or API key using the sanitized fixture
database:

```bash
python scripts/build_demo_db.py --output fixtures/demo_collector.db
python -m app.demo --database fixtures/demo_collector.db
```

Or build and run the container:

```bash
docker build -t memecoin-collector .
docker run --rm memecoin-collector
```

The demo prints wallet table/performance, positions, intelligence, post-entry
performance, and backtest reports. All fixture wallets are synthetic and labeled
`wallet_1…N`. The tracked fixture is never modified; the demo runs against a
temporary copy. Use `--output-dir` to write `all_reports.md`.

The demo database also powers the read-only API and dashboard:

```bash
docker run --rm -p 8080:8080 memecoin-collector \
  python -m app.api --database fixtures/demo_collector.db \
  --host 0.0.0.0 --port 8080 --no-auto-start
```

## API and dashboard

Start the local API and dashboard:

```bash
python -m app.api --database fixtures/demo_collector.db --no-auto-start
# then open http://127.0.0.1:8080
```

For live collection against your real database, omit `--no-auto-start` (or use
the default configured database):

```bash
python -m app.api --database data/memecoin_collector.db
```

By default the API checks a cross-process collector lock. If no collector is
running for that database, it starts a managed collector child
(`python -m app.main --database <same-db> --backfill-on-start`) and stops that
child when the API exits. If a collector is already running externally, the API
reuses it and does not start a second one. The managed collector runs one
bounded recent-history backfill pass across configured wallets on startup when
periodic backfill is disabled; set `SIGNATURE_BACKFILL_SECONDS` for continuous
historical catch-up. Use `--no-auto-start` or `API_AUTO_START_COLLECTOR=0` to
disable supervision. The sanitized demo fixture path disables auto-start
automatically.

The dashboard is a static, same-origin page served by the API process and needs
no Node build, CDN, or external chart library. It shows the collector status
badge and refreshes reports, wallet labels, and the public wallet-address
mapping every 5 seconds while visible (except the backtest form, which
refreshes when submitted). Wallet addresses appear in the wallet selector, an
overview Wallet directory, and wallet cells in tables. The Backfill tab
explains live-versus-catch-up collection and shows current limits, latest and
recent cycle telemetry, and backfilled trades across wallets. The API uses
Python's standard library HTTP server, opens SQLite with `mode=ro`, and skips
write migrations; only the managed collector child writes data.

Endpoints:

| Endpoint | Returns |
| --- | --- |
| `GET /api/health` | Database readability check |
| `GET /api/collector` | Collector supervision/run status |
| `GET /api/wallets` | Available `wallet_1…N` labels + public address map |
| `GET /api/wallet-table` | Per-wallet overview rows |
| `GET /api/wallets/{label}/performance` | Wallet PnL and mint breakdown |
| `GET /api/wallets/{label}/intelligence` | Consistency, latency, ranges, graduation |
| `GET /api/positions?wallet={label}` | FIFO positions and venue transitions |
| `GET /api/post-entry?wallet={label}` | MFE/MAE, horizons, per-entry checkpoints |
| `GET /api/backfill?wallet={label}` | Settings, recent cycles, backfilled trades |
| `GET /api/backtest?wallet={label}&...` | Configurable copy-entry backtest |

All endpoints are GET-only. Report endpoints address wallets by
`wallet_1…N` labels; `/api/wallets` additionally returns the label-to-public-
address map used by the dashboard so you can see which wallet is which. Raw
addresses are not accepted as report selectors. The server binds `127.0.0.1` by
default; use a reverse proxy with authentication/TLS if exposing it beyond
localhost (public wallet addresses are visible to anyone who can reach the
dashboard). The read-only API expects a current schema: start the collector or
run a report command once after upgrading an older database.

## How it works

```text
wallet -> WSS/RPC -> parse -> detect -> entry snapshot -> checkpoints -> positions -> analytics
```

Design invariants:

- **SOL is canonical.** USD is optional enrichment and is always labeled.
- **Pump.fun and PumpSwap entry state comes from the trade transaction**, not a
  later pool read. Direct-DEX swaps take fill price from the transaction and
  non-fill state from the first available pool refresh.
- **Direct-DEX swaps are detected from on-chain wallet balance changes** on
  Raydium AMM v4/CPMM/CLMM, Meteora DLMM, and Orca Whirlpool; ambiguous
  token-to-token and multi-mint swaps are skipped.
- **Token-account ownership is reconstructed natively.** Wallet balances sum
  every owned token account, infer missing owners from token/ATA instructions,
  and use parsed token flows when an owned temporary account is absent from RPC
  balance entries; unknown owners are skipped rather than guessed.
- **Positions preserve venue across graduation.** FIFO round trips keep the
  entry program and every exit program, detect cross-venue exits, and report
  curve-to-pool round trips (`pump.fun` entry to decoded DEX exit) without
  splitting the position at graduation.
- **Observation horizons are configurable per entry.** Planned checkpoint
  offsets are resolved from rules by entry, signature, mint, wallet, or
  program, persisted with each observation window, and reused by performance
  and position reports instead of assuming one global schedule.
- **The API is read-only and supervises collection.** SQLite API access uses
  `mode=ro` and `query_only`, every payload reuses the report layer, report
  endpoints stay label-keyed, and `/api/wallets` exposes the public address
  directory shown by the dashboard.
- **Pools are decoded on-chain** for PumpSwap, Raydium AMM v4/CPMM/CLMM,
  Meteora DLMM, and Orca Whirlpool; other venues use labeled external fallback.
  Pool discovery also runs for direct-DEX entries without a curve account.
- **Checkpoints are append-only** and scheduled at target times; late ones are
  skipped rather than relabeled.
- **Raw transactions are stored** before parsing, so replay is possible.
- **Ingestion is bounded.** A signature queue decouples WebSocket reads from
  RPC/parse work; full-queue drops are counted and recovered by backfill.
- **RPC providers fail over.** HTTP and WebSocket endpoints are tried in order;
  rate-limited or failing providers cool down while others continue, and
  WebSocket failover resubscribes all wallets.
- **A transaction can belong to several watched wallets.** Trades are keyed by
  `(signature, wallet)`; entries use `entry_key = signature:wallet`.
- **CLI reports label wallets `wallet_1…N`.** The dashboard additionally maps
  labels to public wallet addresses in its directory, selector, and tables.

## Units and accounting

| Field | Meaning |
| --- | --- |
| `price_sol` | SOL per token, from curve or pool reserves |
| `market_cap_sol` | supply × `price_sol` |
| `liquidity_sol` | effective SOL-side reserves |
| `gross_sol` | swap value before separately itemized Pump.fun fees |
| `fee_sol` | Pump.fun protocol + creator fees; `0` for direct-DEX swaps |
| `net_sol` | after separately itemized Pump.fun fees |
| `tx_fee_sol` | Solana network fee |

Buys cost `gross_sol + tx_fee_sol`; sells credit `net_sol - tx_fee_sol`.
For direct-DEX swaps, embedded protocol fees stay inside the observed SOL
settlement, so `gross_sol == net_sol` and `fee_sol` is `0`; the swap amount is
derived from the wallet's native SOL and WSOL balance changes. Temporary ATA
rent is excluded for Pump.fun/PumpSwap flows; direct-DEX balance deltas cannot
separate same-transaction native transfers or rent. USD values are optional and
labeled.

## Commands

Collector:

| Command | What it does |
| --- | --- |
| `python -m app.main` | Start the live monitor |
| `python -m app.database.watch --interval 1` | Tail new observation checkpoints |
| `python -m app.database.reset [--yes]` | Clear rows, keep the schema |
| `python -m app.sources.fomo --file wallets.json` | Import Fomo wallets |
| `python -m app.sources.fomo --list` | List registered wallets without addresses |
| `python -m app.demo` | Print all reports from the sanitized fixture database |
| `python -m app.api` | Serve the read-only reports API and dashboard |

Reports accept `--json` and `--database`. Most also accept `--wallet`;
`wallet_table` always covers every configured wallet.

| Command | Report |
| --- | --- |
| `python -m app.analytics.wallet_stats` | Realized PnL, fees, unmatched sells |
| `python -m app.analytics.wallet_table` | Side-by-side wallet PnL and post-entry table |
| `python -m app.analytics.intelligence` | Consistency, latency, entry ranges, graduation |
| `python -m app.analytics.positions` | FIFO positions, venue transitions, exits, unrealized PnL |
| `python -m app.observation.performance` | Post-entry MFE/MAE, drawdown, horizons |
| `python -m app.strategy.backtest` | Copy-entry backtest with fees and slippage |
| `python -m app.strategy.sweep` | Parameter sweep and walk-forward backtest |

Replay:

```bash
python -m app.database.replay \
  --source-database data/memecoin_collector.db \
  --target-database /tmp/replay.db
python -m app.database.replay --dry-run
```

Replay rebuilds trades only. Entry state and checkpoints stay in the source
database because a transaction alone cannot reconstruct them.

## Strategy research

`backtest` replays one fixed-rule configuration. `sweep` evaluates a
deterministic grid of exit and cost parameters, reports sensitivity to fees,
slippage, and exit rules, and runs time-ordered walk-forward folds that select
parameters on train and evaluate them on the next test segment:

```bash
python -m app.strategy.sweep --folds 3
python -m app.strategy.sweep --json
```

Use `--take-profit-grid`, `--stop-loss-grid`, `--max-holding-grid`,
`--fee-bps-grid`, and `--slippage-bps-grid` to define the grid; `--folds 0`
disables walk-forward. Every row and fold reports entry and trade counts so
small samples stay visible.

## Configuration

Core settings. The full table is in [docs/configuration.md](docs/configuration.md).

| Variable | Default | Purpose |
| --- | --- | --- |
| `WALLET_ADDRESS` | none | Single wallet shorthand |
| `WALLET_ADDRESSES` | none | Comma-separated wallets |
| `SOLANA_RPC_URL` | `https://api.mainnet.solana.com` | HTTP RPC |
| `SOLANA_WSS_URL` | `wss://api.mainnet.solana.com` | WebSocket RPC |
| `DATABASE_PATH` | `data/memecoin_collector.db` | SQLite path |
| `OBSERVATION_SECONDS` | `180` | Post-entry window |
| `OBSERVATION_INTERVAL_SECONDS` | `10` | Checkpoint spacing |
| `OBSERVATION_HORIZON_RULES` | none | Per-entry JSON horizon overrides |
| `API_HOST` | `127.0.0.1` | Read-only API bind host |
| `API_PORT` | `8080` | Read-only API bind port |
| `API_AUTO_START_COLLECTOR` | `1` | Auto-start collector when API starts and none is running |
| `SIGNATURE_BACKFILL_SECONDS` | `0` | Backfill poll interval; `0` disables |

Free-tier starting point:

```text
SIGNATURE_BACKFILL_SECONDS=3
SIGNATURE_BACKFILL_LIMIT=5
SIGNATURE_BACKFILL_MAX_PER_CYCLE=10
```

Multi-endpoint failover, health checks, and per-provider request budgets use
`SOLANA_RPC_URLS`, `SOLANA_WSS_URLS`, and the `RPC_PROVIDER_*` settings; see
[docs/configuration.md](docs/configuration.md#rpc-providers-and-failover).

Structured logs and periodic metric summaries are configured with `LOG_LEVEL`,
`LOG_FORMAT`, and `METRICS_SUMMARY_SECONDS`; see
[docs/configuration.md](docs/configuration.md#logging-and-metrics).

## Data model

| Table | Holds |
| --- | --- |
| `trades` | Parsed buys/sells, keyed by `(signature, wallet)` |
| `raw_transactions` | Raw RPC evidence for replay |
| `entry_snapshots` | Immutable entry state, keyed by `entry_key` |
| `observations` | Observation window status, including skipped entries |
| `observation_snapshots` | Token state and activity per checkpoint |
| `wallets` | Fomo/discovered wallet registry |
| `seen_signatures` | Per-wallet backfill memory |
| `backfill_cycles` | Recent backfill cycle diagnostics (counts, no addresses) |

Amounts are `Decimal` and stored as decimal `TEXT`. Older databases are
migrated on open.

## Layout

| Path | Role |
| --- | --- |
| `app/main.py` | Entry point; starts the wallet monitor |
| `app/sources/` | Solana RPC/WebSocket, Pump.fun, market data, Fomo |
| `app/detection/` | Transaction parsing and trade classification |
| `app/observation/` | Checkpoint scheduling, capture, performance |
| `app/snapshots/` | Entry snapshot construction |
| `app/database/` | SQLite repositories, replay, reset, watch |
| `app/analytics/` | Wallet PnL, positions, intelligence |
| `app/api/` | Read-only report HTTP API and static dashboard |
| `app/strategy/` | Deterministic backtesting, parameter sweeps, walk-forward |
| `docs/` | Brief, configuration, design decisions, roadmap |
| `fixtures/` | Sanitized demo database and parser fixtures |
| `scripts/` | Demo database builder |
| `Dockerfile` | Self-contained demo image running all reports offline |

## Limitations

- Detects Pump.fun and PumpSwap trades from protocol events/instructions, and
  direct SOL swaps on Raydium AMM v4/CPMM/CLMM, Meteora DLMM, and Orca
  Whirlpool from wallet balance changes.
- Token-to-token swaps without SOL settlement and multi-mint or otherwise
  ambiguous swaps are skipped. Direct-DEX amounts are net wallet balance
  changes, so embedded protocol fees are not itemized and same-transaction
  native transfers or rent are not decomposed.
- Direct-DEX entry snapshots use the transaction fill price; market cap and
  liquidity come from the first available on-chain pool refresh (or labeled
  external fallback), not a decoded post-trade pool state in the transaction.
- Token-account ownership inference requires an explicit RPC owner or a parsed
  initialization/creation/close/transfer-authority signal; accounts with no
  ownership evidence are ignored. Instruction-flow fallback does not synthesize
  WSOL deltas because `syncNative` credits are not token transfers.
- Venue labels come from parsed transaction programs. An aggregated multi-DEX
  route is stored as one combined program label rather than split per leg.
  Curve-to-pool detection means the wallet bought on the Pump.fun curve and
  exited on a non-curve program; it does not assert that the wallet caused the
  token's graduation.
- On-chain pool state covers PumpSwap, Raydium AMM v4/CPMM/CLMM, Meteora DLMM,
  and Orca Whirlpool. Other venues fall back to external USD converted to SOL
  and labeled `external_usd/sol`.
- Backfill is budgeted globally and yields to RPC rate limits, so historical
  catch-up can lag behind live traffic.

## Docs

- [Configuration](docs/configuration.md)
- [Design decisions](docs/design-decisions.md)
- [Roadmap](docs/roadmap.md)
- [Project brief](docs/project-brief.md)

## Tests

```bash
pip install -r requirements-dev.txt
ruff check app tests
pytest -q --cov=app --cov-report=term-missing
```

CI runs ruff and pytest with a 75% coverage floor on every push and pull
request.
