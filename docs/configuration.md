# Configuration

All settings are environment variables read through `app/config.py`;
`python-dotenv` loads `.env` automatically. Never commit `.env`.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `WALLET_ADDRESS` | none | Wallet to monitor (single-wallet shorthand) |
| `WALLET_ADDRESSES` | none | Comma-separated wallets; falls back to `WALLET_ADDRESS` |
| `SOLANA_RPC_URL` | `https://api.mainnet.solana.com` | Primary HTTP RPC endpoint |
| `SOLANA_WSS_URL` | `wss://api.mainnet.solana.com` | Primary WebSocket endpoint |
| `SOLANA_RPC_URLS` | none | Comma-separated HTTP endpoints; overrides `SOLANA_RPC_URL` |
| `SOLANA_WSS_URLS` | none | Comma-separated WebSocket endpoints; overrides `SOLANA_WSS_URL` |
| `DATABASE_PATH` | `data/memecoin_collector.db` | SQLite database path |
| `DEMO_DATABASE_PATH` | `fixtures/demo_collector.db` | Sanitized demo database path |
| `OBSERVATION_SECONDS` | `180` | Total post-entry observation window |
| `OBSERVATION_INTERVAL_SECONDS` | `10` | Spacing between checkpoints |
| `OBSERVATION_HORIZON_RULES` | none | JSON per-entry horizon overrides |
| `API_HOST` | `127.0.0.1` | Read-only API bind host |
| `API_PORT` | `8080` | Read-only API bind port |
| `API_AUTO_START_COLLECTOR` | `1` | Start a collector child when API starts without a running collector |
| `OBSERVE_AFTER_SELL` | `1` | Keep observing the token after the wallet sells |
| `SIGNATURE_BACKFILL_SECONDS` | `0` | Signature polling interval; `0` disables it |
| `SIGNATURE_BACKFILL_LIMIT` | `50` | Signatures fetched per wallet per poll |
| `SIGNATURE_BACKFILL_MAX_PER_CYCLE` | `10` | Global signatures scheduled per backfill cycle |
| `INGEST_QUEUE_MAXSIZE` | `256` | Maximum pending signatures in the ingest queue |
| `INGEST_WORKER_COUNT` | `1` | Worker tasks consuming signatures from the queue |
| `RPC_RATE_LIMIT_COOLDOWN_SECONDS` | `30` | Cooldown after an RPC rate-limit response |
| `RPC_PROVIDER_FAILURE_THRESHOLD` | `2` | Consecutive failures before a provider is marked unhealthy |
| `RPC_PROVIDER_UNHEALTHY_SECONDS` | `30` | How long an unhealthy provider is skipped |
| `RPC_PROVIDER_BUDGET_REQUESTS` | `0` | Per-provider request budget per window; `0` disables |
| `RPC_PROVIDER_BUDGET_WINDOW_SECONDS` | `60` | Budget window for each provider |
| `RPC_HEALTH_CHECK_SECONDS` | `30` | Probe interval for unhealthy providers; `0` disables |
| `FAILED_SIGNATURE_RETRY_SECONDS` | `300` | Delay before retrying a failed fetch |
| `ONCHAIN_STATE_REFRESH_SECONDS` | `10` | On-chain state refresh interval |
| `SUPPLEMENTARY_STATE_REFRESH_SECONDS` | `30` | DexScreener/Bitquery refresh interval |
| `SUPPLEMENTARY_MISSING_RETRY_SECONDS` | `5` | Retry interval when enrichment fields are missing |
| `BITQUERY_GRAPHQL_URL` | `https://streaming.bitquery.io/graphql` | Bitquery endpoint |
| `BITQUERY_API_KEY` | none | Optional Bitquery API key |
| `LOG_LEVEL` | `INFO` | Minimum log level |
| `LOG_FORMAT` | `text` | `text` (`event key=value`) or `json` |
| `METRICS_SUMMARY_SECONDS` | `60` | Periodic counter summary; `0` disables |

## RPC providers and failover

`SOLANA_RPC_URLS` and `SOLANA_WSS_URLS` accept comma-separated endpoints. When
unset, the single `SOLANA_RPC_URL` / `SOLANA_WSS_URL` is used, preserving the
original free-tier behavior.

- HTTP requests route through a provider pool. A timeout, transport error, HTTP
  error, or 429 fails over to the next provider in the same request.
- A 429 cools down only that provider; other providers remain usable. After
  `RPC_PROVIDER_FAILURE_THRESHOLD` consecutive failures, a provider is skipped
  for `RPC_PROVIDER_UNHEALTHY_SECONDS`.
- `RPC_PROVIDER_BUDGET_REQUESTS` (with `RPC_PROVIDER_BUDGET_WINDOW_SECONDS`)
  caps requests per provider in a window and fails over when exhausted.
- Unhealthy providers are probed with `getHealth` every
  `RPC_HEALTH_CHECK_SECONDS`; healthy providers are not probed.
- WebSocket connections try providers in order. On failure the collector
  connects to the next usable endpoint and resubscribes all wallets.
- Logs and metrics identify providers as `provider_1`, `provider_2`, …; request
  URLs and API keys are never logged.

## API and dashboard

`python -m app.api` serves JSON reports and a static dashboard from one process.
The CLI flags `--host`, `--port`, and `--database` override `API_HOST`,
`API_PORT`, and `DATABASE_PATH`.

- Collector supervision is enabled by default when
  `API_AUTO_START_COLLECTOR=1`. The API checks a cross-process lock keyed by the
  resolved database path. If a collector already holds it, the API reports
  `external` and leaves it running. Otherwise it spawns
  `python -m app.main --database <same-db> --backfill-on-start` as a managed
  child and stops that child on normal API exit (Ctrl+C or SIGTERM).
- `--no-auto-start` (or `API_AUTO_START_COLLECTOR=0`) disables spawning. The
  sanitized demo database path also disables auto-start automatically.
- The managed collector runs one rotating recent-history backfill pass on
  startup when `SIGNATURE_BACKFILL_SECONDS=0`; configure periodic backfill for
  continuous catch-up. A collector already running manually is never restarted
  or stopped by the API.
- Collector lock files live under the system temp directory and are derived
  from a hash of the resolved database path; they never contain wallet data.
- The dashboard polls `/api/collector`, `/api/wallets`, and the active report
  endpoint every 5 seconds while the page is visible, updates the collector
  status badge, adds newly observed wallet labels automatically, and refreshes
  the public wallet-address directory shown in the selector, overview key, and
  tables. The backtest tab does not auto-rerun over form input.
- All API handlers are read-only GETs. The database is opened with SQLite
  `mode=ro` plus `PRAGMA query_only=ON`; repository schema creation and
  migrations are skipped in read-only mode. Only the managed collector child
  writes collection data.
- Report endpoints accept and return `wallet_1…N` labels. `/api/wallets`
  returns both labels and the label-to-public-address map used by the
  dashboard. Unknown labels and raw wallet addresses passed as selectors return
  `404` without echoing the input.
- Invalid query parameters return `400`; writes such as `POST` return `405`.
- The default bind is `127.0.0.1`. Bind `0.0.0.0` only in a container or behind
  a reverse proxy with authentication/TLS.
- Static dashboard assets are served from `/` and `/static/` with no external
  CDN or build step.
- Read-only mode does not migrate legacy schemas. Run the collector or a report
  command once after upgrading an older database before starting the API.

## Observation window

Checkpoints are scheduled at `entry_time + interval`. The default intervals are
derived from `OBSERVATION_SECONDS` and `OBSERVATION_INTERVAL_SECONDS`, so the
defaults are `10, 20, ..., 180` seconds.

Per-entry overrides use `OBSERVATION_HORIZON_RULES`, a JSON object mapping a
selector to a horizon. Supported selectors are `entry:<signature>:<wallet>`,
`signature:<signature>`, `mint:<mint>`, `wallet:<wallet>`, and
`program:<program>`. Precedence is entry, signature, mint, wallet, program,
then the global default. Values can be:

- An integer total horizon in seconds using the default spacing.
- `{"seconds": 45, "interval": 15}` for explicit total horizon and spacing.
- `{"intervals": [5, 15, 45]}` for an explicit checkpoint schedule.

Example:

```json
{
  "program:pump_amm": 360,
  "mint:<mint-address>": {"seconds": 45, "interval": 15},
  "entry:<signature>:<wallet>": {"intervals": [5, 15, 60, 180]}
}
```

The resolved schedule is stored with the observation window and used by
performance and position reports, so entries with different schedules can be
compared using their own expected checkpoints and windows. Legacy windows
without a stored schedule fall back to the global interval spacing filtered by
their recorded duration. Invalid rule JSON or values fail at startup rather than
silently changing collection behavior.

- A checkpoint more than 5 seconds late is skipped, not recorded under the wrong
  target time.
- Backfilled entries whose window has already passed are skipped and recorded in
  `observations` as `skipped:stale_entry`; their planned schedule is retained
  for audit.
- `OBSERVE_AFTER_SELL=1` keeps the window running after the wallet sells so the
  post-entry path is not censored by the exit. Set it to `0` to stop at the sell.
- A value captured from a stale refresh is distinguishable because each
  checkpoint stores `market_data_time` and `market_data_age_ms`.

### Activity fields

- `buy_volume`, `sell_volume`, `total_volume`, `net_flow` are **cumulative gross
  SOL** from entry to the checkpoint.
- `interval_*` fields are the gross SOL flow inside just that interval.
- Counts use the same cumulative/interval split.
- Rows carry `volume_basis=gross_sol`, `volume_source=observed_trades`, and the
  `volume_start_at` / `volume_end_at` window.
- External `volume` from providers is separate enrichment and is never mixed
  with observed-trade volume.

## Backfill

- At most `SIGNATURE_BACKFILL_MAX_PER_CYCLE` signatures are scheduled per cycle
  across all wallets.
- `SIGNATURE_BACKFILL_LIMIT` bounds the recent signatures requested per wallet
  per cycle; the current implementation does not paginate past the newest page.
- Wallet priority rotates so no wallet is permanently starved.
- Scheduling pauses while the RPC is cooling down after a rate-limit response.
- `seen_signatures` records `(signature, wallet)` so a signature is processed
  once per wallet, including when it is a non-trade for that wallet.
- Live WebSocket events are processed immediately; backfill is the catch-up
  path, not the primary source.
- Each completed/error cycle is recorded in `backfill_cycles` with mode
  (`periodic` or `initial`), wallets checked, signatures queued, skipped
  already-seen/already-queued/invalid counts, queue-full/cooldown flags, status,
  and error type. The newest 500 rows are retained; no wallet addresses are
  stored in the cycle table.
- `GET /api/backfill` and the dashboard's dedicated Backfill tab explain the
  difference between live and catch-up collection, show current settings and
  cycle telemetry, and list trades recorded with `ingest_mode=backfill`
  (labeled by wallet). Restart the dashboard/collector after changing settings.

A stable free-tier starting point is:

```text
SIGNATURE_BACKFILL_SECONDS=3
SIGNATURE_BACKFILL_LIMIT=5
SIGNATURE_BACKFILL_MAX_PER_CYCLE=10
```

## Ingestion queue and backpressure

Live WebSocket events and backfill signatures both enter a bounded queue
(`INGEST_QUEUE_MAXSIZE`) consumed by `INGEST_WORKER_COUNT` worker tasks. The
WebSocket reader only enqueues, so slow RPC or parsing work cannot delay
observation checkpoints.

- **Full queue policy:** a new signature is dropped, counted as
  `signature_queue_dropped{reason=full}`, and logged with `reason=queue_full`.
  It is not marked seen, so the backfill poller can recover it later.
- **Backfill pressure:** a backfill cycle stops as soon as the queue is full and
  counts `backfill_deferred{reason=queue_full}`; remaining signatures are picked
  up on later cycles.
- **Failures:** a failed or unresolved signature is removed from the in-flight
  set and retried after `FAILED_SIGNATURE_RETRY_SECONDS`, or after the RPC
  cooldown plus one second when rate-limited.
- **Depth:** `signature_queue_depth` is reported as a gauge alongside the
  periodic metrics summary.

## Timing and provenance

Entry snapshots preserve the full detection chain separately:

- `signature_received_at`
- `retrieval_started_at`
- `retrieval_completed_at`
- `parsed_at`
- `detected_at`
- `observed_at`
- `snapshot_created_at`

Trade `latency_json` also records derived durations and `ingest_mode`
(`wss` or `backfill`). Backfilled signatures are excluded from live block/WSS
latency because their receipt time is the backfill time, not the original
broadcast.

## Logging and metrics

Operational code emits structured logs. `LOG_FORMAT=text` prints
`timestamp LEVEL logger event key=value...`; `LOG_FORMAT=json` emits one JSON
object per line with `ts`, `level`, `logger`, `event`, and `fields`.

Warnings for skipped observations and checkpoints include the wallet label,
mint, signature, and reason. Wallet addresses are mapped to labels and are not
printed.

Process-local counters and gauges are summarized every
`METRICS_SUMMARY_SECONDS` as a `metrics_summary` event. Set it to `0` to disable
the summary. Counters cover received signatures, queue enqueues/dequeues/drops,
parsed/skipped trades, observed/skipped checkpoints, RPC retries/errors,
rate-limit cooldowns, provider failures/rate limits/budgets/health checks, and
failed transaction tasks. Gauges include the current `signature_queue_depth`.

## Fomo wallet import

Fomo is a discovery source, not a trade source. Imported wallets enter the same
monitor and every trade is still verified from Solana data.

```bash
python -m app.sources.fomo --file wallets.json
python -m app.sources.fomo --file wallets.txt
python -m app.sources.fomo --list
```

JSON accepts a list of addresses, objects with `address`/`wallet` and optional
`label`/`metadata`, or a `{"wallets": [...]}` wrapper. Text files accept one
address per line, optionally `address,label`. Metadata is stored in the
`wallets` table and is never treated as proof of a trade. Restart the collector
to pick up newly imported wallets.

## Units

SOL is canonical. USD values are optional enrichment and are labeled with their
source. Buys cost `gross_sol + tx_fee_sol`; sells credit
`net_sol - tx_fee_sol`. Temporary associated-token-account rent is excluded.
See the [README](../README.md#units-and-accounting) for the field definitions.
