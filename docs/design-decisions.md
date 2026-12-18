# Design decisions

This project turns raw Solana activity into research data that can be audited
and replayed. The notes below record the decisions that shaped it, the problem
each one solves, and the trade-off accepted.

## 1. SOL is the canonical unit; USD is optional enrichment

**Decision.** Store prices, market caps, liquidity, and PnL in SOL, derived from
on-chain reserves. Read USD values only as optional enrichment, and never let
external USD data overwrite an on-chain SOL value.

**Why.** A USD number answers "what was it worth?" but not "what did this wallet
actually pay and receive?" SOL is the settlement asset on these venues, so it is
the only unit that stays correct through fee changes, stale price feeds, and
provider outages. It also makes the backtest independent of a market-data vendor.

**Trade-off.** USD reporting needs a SOL/USD rate, and that rate is itself an
external dependency. Those values are labeled with their provenance
(`external_usd/sol`) instead of being mixed into on-chain fields.

**Details.** Amounts are `Decimal` end to end and stored as decimal `TEXT`.
Binary floats never touch money. Legacy `REAL` columns are migrated on open by
rewriting the table while preserving each value's decimal text.

## 2. Entry state comes from the transaction, not a later read

**Decision.** Build the entry snapshot from the same transaction that produced
the trade: Pump.fun's `TradeEvent` on the bonding curve, and post-trade vault
balances plus signed virtual reserves on PumpSwap.

**Why.** Reading pool state a second later measures whatever the next trader did,
not the state this wallet entered at. Using the transaction removes that
look-ahead bias and keeps entry price and fill basis consistent.

**Trade-off.** Snapshot construction is coupled to each venue's account layout,
so every new DEX needs its own decoder and fixture tests. The alternative
(a generic "read the pool afterwards" path) would be simpler but wrong.
Direct-DEX swaps keep the fill price from the transaction but do not decode a
post-trade pool state, so their market cap/liquidity use the first available
pool refresh and are labeled with that provenance.

## 3. Observation checkpoints are scheduled against target time

**Decision.** Each checkpoint is scheduled at `entry_time + interval`, not
`sleep(interval)` from the previous capture. A checkpoint more than five seconds
late is skipped, not recorded at the wrong label. Backfilled entries whose
window has already passed are skipped and recorded as `stale_entry`.

**Why.** Accumulated drift turns a 180-second window into an unknown window. A
skipped checkpoint is honest missing data; a late one silently corrupts every
downstream return, MFE/MAE, and backtest exit.

**Trade-off.** Coverage is lower under RPC stalls or event-loop congestion. The
`observations` table records the skip reason, so the gap is auditable instead of
being hidden.

## 4. One transaction can belong to more than one wallet

**Decision.** Key trades by `(signature, wallet)` and derive
`entry_key = signature:wallet`. Each wallet gets its own trade, entry snapshot,
observation window, position, and PnL.

**Why.** A single transaction can move balances for two watched wallets. Keying
only by signature would make one wallet's entry overwrite the other's and merge
two independent trading histories.

**Trade-off.** More rows and a schema migration for older databases, but the
identity model now matches the domain.

## 5. Gross, fee, and net SOL are separate fields

**Decision.** Record `gross_sol`, `fee_sol`, `net_sol`, and `tx_fee_sol`
independently. Cost buys at gross plus network fee; credit sells at net minus
network fee. Exclude temporary ATA rent.

**Why.** Comparing raw curve amounts on a round trip omits the buy-side fee and
understates losses. Separating the fields lets reports answer different
questions without re-deriving them from logs.

**Trade-off.** Rows written before the migration cannot recover the buy-side fee.
Those estimates fall back to the curve amount and are marked as estimates rather
than being presented as exact.

## 6. Positions use FIFO allocation, and unmatched sells are visible

**Decision.** Reconstruct positions by allocating sells FIFO across open buys.
When a sell exceeds the recorded buy, cost only the bought share and report the
excess as unmatched tokens.

**Why.** FIFO is deterministic and explainable. Silently dropping unmatched
sells would inflate win rate and hide collection gaps; guessing a cost basis
would fabricate PnL.

**Trade-off.** FIFO may not match a wallet's actual tax or intent. It is a
documented modeling choice, not a claim about the trader's strategy.

## 7. Raw transactions are evidence; parsing is replayable

**Decision.** Store every fetched transaction in `raw_transactions` with a parser
version before parsing. `python -m app.database.replay` re-parses that evidence
into a separate database and reports unchanged, changed, and new trades.

**Why.** Parsers change. Without the raw evidence, a parser fix cannot be
validated against history and past results cannot be reproduced. Replay also
makes parser regressions measurable instead of anecdotal.

**Trade-off.** Storage grows with every fetched signature. Replay only rebuilds
trades; entry state and checkpoints cannot be reconstructed from a transaction
alone, so those stay in the source database.

## 8. Pool discovery may be external; pool state is always on-chain

**Decision.** Prefer `getProgramAccounts` for PumpSwap discovery. For Raydium
(AMM v4, CPMM, CLMM), Meteora DLMM, and Orca Whirlpool, use DexScreener pair
hints to find a candidate, then verify the owner program and decode the pool
on-chain before using it.

**Why.** Discovery is a search problem where a hint is cheap and useful. State is
a correctness problem where a hint is not evidence. Separating the two keeps
external providers from becoming a source of truth.

**Trade-off.** A few venues (for example, Meteora's dynamic AMM) are still not
decoded; their market data is labeled external and converted from USD only as a
fallback.

## 9. The backtest is deterministic and read-only

**Decision.** Replay a fixed copy-entry strategy over stored entries and
checkpoints with explicit fees and slippage, first-trigger exits (take-profit,
stop-loss, holding limit), and no chain access or database writes. Entries
without a SOL basis or priced checkpoints are counted as skipped.

**Why.** A backtest is only useful if the same inputs always produce the same
output and if it cannot mutate the evidence it is measuring. Skipping is
preferable to imputing a price that never existed.

**Trade-off.** Results are limited to the observed 180-second window and to the
entries the collector recorded. The report distinguishes realized from
open/unrealized outcomes instead of presenting a single flattering number.

## 10. Backfill is budgeted globally and defers to rate limits

**Decision.** Schedule at most N signatures per cycle across all wallets, rotate
the starting wallet so none is starved, and stop scheduling while the RPC is
cooling down after a rate-limit response.

**Why.** Per-wallet polling multiplies request volume with the number of watched
wallets and punishes whichever wallet is polled last. A global budget makes cost
predictable and keeps the free tier usable.

**Trade-off.** Backfill can lag behind live traffic. Live WebSocket events are
processed immediately; backfill is explicitly the catch-up path, not the primary
source.

## 11. Analytics are read-only commands over the same schema

**Decision.** Wallet performance, positions, intelligence, post-entry
performance, and the backtest are separate CLI modules that read the collector
database and emit text or JSON. They share the repository layer and never write.

**Why.** Research questions change faster than the collector. Keeping analysis
read-only means a new report cannot corrupt collection, and JSON output makes
the same reports scriptable.

**Trade-off.** Each report re-queries SQLite rather than maintaining
materialized aggregates. At research-scale data volumes this is simpler and fast
enough; it would need revisiting for continuous large-scale reporting.

## 12. Ingestion is bounded; drops must be recoverable

**Decision.** Route live WebSocket and backfill signatures through a bounded
queue consumed by worker tasks. On overflow, drop the new signature, count it,
and leave it unseen so backfill can recover it; stop a backfill cycle when the
queue is full. Failed processing gets cooldown-aware backoff.

**Why.** A slow RPC or a trade burst should not grow memory without bound or
delay observation checkpoints. Dropping is acceptable only when a deterministic
recovery path exists, and the depth/drop counters make overload visible.

**Trade-off.** Under sustained overload some live events are processed later by
backfill instead of in real time. The queue depth gauge and drop/deferred
counters expose that gap.

## 13. RPC endpoints are interchangeable providers

**Decision.** Configure comma-separated HTTP and WebSocket endpoints. Route RPC
requests through a provider pool that fails over on errors, timeouts, and 429s;
apply per-provider cooldowns and optional request budgets; and health-check
unhealthy providers in the background. WebSocket connections fail over to the
next usable endpoint and resubscribe all wallets.

**Why.** A single endpoint makes collection depend on one provider's uptime and
rate limits. Failover keeps live subscriptions and observations running, and
provider labels keep credentialed URLs out of logs.

**Trade-off.** Multi-provider configuration adds moving parts. The default
remains one endpoint with the existing free-tier cooldown behavior, so nothing
changes until extra endpoints or budgets are configured.

## 14. Sweeps and walk-forward reuse the single-run backtest

**Decision.** Parameter sweeps and walk-forward folds call the same
deterministic `simulate_entries` path as the single-run backtest. Walk-forward
sorts entries by transaction time, expands the training window, selects the best
training configuration by total PnL, and evaluates it on the following test
segment. Every row and fold reports entry and trade counts.

**Why.** One simulation primitive keeps single-run and swept results consistent
and reproducible. Reporting sample counts prevents tiny buckets from looking
authoritative.

**Trade-off.** Selection is in-sample per fold and limited to the observed
entry and checkpoint windows. Results are research evidence, not a prediction
of future performance.

## 15. Demo reports are hermetic and use synthetic data

**Decision.** Commit a small sanitized SQLite fixture and run every report
through `python -m app.demo`, which discovers its wallets from the fixture
rather than `.env` and works on a temporary copy. The Docker image runs this
command with no RPC endpoint, API key, or `.env` file.

**Why.** A reviewer can verify every report path offline, and credentials never
enter the image or demo output. Running on a copy keeps the tracked fixture
immutable and works even when the fixture is mounted read-only.

**Trade-off.** The fixture is synthetic and only exercises report code, not
live collection. Live validation still requires a soak against real wallets.

## 16. Direct-DEX trades are inferred from wallet balance settlement

**Decision.** After Pump.fun/PumpSwap detection fails, classify direct swaps on
Raydium AMM v4/CPMM/CLMM, Meteora DLMM, and Orca Whirlpool when a supported DEX
is invoked with swap evidence and the wallet's token balance moves one non-WSOL
mint opposite its net SOL wealth change (native SOL delta plus WSOL token
delta, adding back the network fee only when that wallet was the fee payer).
Store the observed settlement as both `gross_sol` and `net_sol`, set
`fee_sol=0`, record the network fee in `tx_fee_sol`, and keep the signed token
delta. Reject failed transactions, non-swap invocations, zero-SOL settlement,
and multi-mint or token-to-token routes.

**Why.** These venues do not expose a common normalized trade event across all
instruction versions and aggregator routes, but wallet balance changes are
on-chain evidence accessible from the transaction itself. Reusing the single
`get_trade_summary` contract makes direct swaps flow through replay, entries,
positions, analytics, and backtests without a parallel pipeline.

**Trade-off.** Embedded protocol fees are inside the observed SOL settlement
and cannot be itemized, same-transaction native transfers or rent are not
separated from the swap, and there is no decoded post-trade pool state. Entry
snapshots therefore use the transaction fill price and fetch market cap and
liquidity from the first verified pool refresh; ambiguous routes are skipped
rather than guessed.

## 17. Wallet token accounts are reconstructed across owned accounts

**Decision.** Reconstruct wallet token deltas through a shared
`wallet_token_deltas` helper used by both Pump.fun/PumpSwap and direct-DEX
detection. It maps RPC `preTokenBalances`/`postTokenBalances` account indices to
full account keys (including lookup-loaded addresses), sums each mint across all
wallet-owned accounts, and treats explicit RPC owners as authoritative. When an
owner is missing, infer it from token-account initialization, associated-token-
account creation, close-account ownership, or a transfer/burn authority. If an
owned non-WSOL account is absent from the RPC balance arrays, reconstruct its
net change from parsed transfer/mint/burn flows. Skip conflicting owners/mints,
unattributed accounts, and WSOL instruction-flow fallback.

**Why.** Aggregator routes create and close temporary token accounts and some
RPC responses omit owners. Relying on a single owner-tagged entry, or falling
back to a transaction-wide single-mint guess, can misread trade direction or
amounts when pool vaults and intermediate accounts also move tokens. Ownership
inference keeps the result tied to evidence from the transaction while allowing
replay and live collection to share one deterministic implementation.

**Trade-off.** An arbitrary pre-existing account with no RPC owner and no
creation/initialization/authority signal cannot be attributed and is skipped
instead of guessed. Instruction-flow fallback is only for non-WSOL accounts
absent from RPC balances, because temporary wrapped-SOL accounts receive a
`syncNative` credit that is not a token transfer and would double-count native
SOL settlement; such routes rely on the wallet's native SOL delta.

## 18. Positions preserve venue and detect cross-venue round trips

**Decision.** Carry each trade's `program` into FIFO position reconstruction as
`entry_program` and the ordered unique `exit_programs` across allocated sells.
Expose `is_multi_venue` (any exit program differs from entry) and
`is_curve_to_pool` (`pump.fun` entry with any non-`pump.fun` exit), plus counts
in position reports and wallet intelligence. Keep one position per
`(wallet, mint)` across the venue transition rather than splitting it at
graduation.

**Why.** A wallet's curve buy and post-graduation pool sell share the same mint
and belong to one economic round trip. Preserving venue metadata makes that
transition visible without changing cost basis or FIFO allocation, and lets
reports distinguish single-venue churn from exits that crossed into a
graduated pool.

**Trade-off.** Venue labels are transaction-level program strings; an
aggregated multi-DEX route is represented as one combined label rather than
decomposed per leg. `is_curve_to_pool` is derived from the wallet's entry and
exit programs, not proof that the wallet triggered migration. When multiple
exits occur on different venues, `exit_program` joins the ordered programs
while `exit_programs` retains the list.

## 19. Observation schedules are stored per entry

**Decision.** Resolve checkpoint offsets per entry from
`OBSERVATION_HORIZON_RULES` with deterministic selector precedence (`entry`,
`signature`, `mint`, `wallet`, `program`, then global default), or from an
explicit `intervals` argument. Normalize offsets to positive sorted unique
seconds, use the maximum as the observation window, and persist the schedule as
`intervals_json` in `observations` for started and skipped-stale windows.
Performance and position reports read each entry's stored schedule; older rows
without one fall back to the global spacing filtered by their recorded duration.

**Why.** A single global window forced every token and strategy to share one
checkpoint cadence. Persisting the plan also fixes coverage and completeness
math for custom schedules, which cannot be reconstructed from duration alone
when intervals are non-uniform. Keeping the schedule with the immutable window
means later environment changes do not rewrite historical expectations.

**Trade-off.** Rules can reference wallet addresses, signatures, or mints in
local configuration; selectors are never logged, and rule resolution is
deterministic rather than dynamic. Stored legacy rows still depend on the
current global spacing at report time when no schedule was persisted. An empty
or invalid schedule is rejected during rule parsing so a typo cannot silently
disable observation collection.

## 20. API and dashboard are read-only and stdlib-only

**Decision.** Serve JSON reports and a vanilla static dashboard from a
`ThreadingHTTPServer` in `app/api/`. Reuse the existing report loaders with a
`read_only=True` path that opens SQLite via `file:…?mode=ro` plus
`PRAGMA query_only=ON` and skips repository schema creation/migrations. Expose
GET-only endpoints for wallet table, performance, intelligence, positions,
post-entry performance, backfill diagnostics, and backtest. Address report
endpoints with `wallet_1…N` labels and serve dashboard HTML/CSS/JS from the same
origin.

**Why.** A research dashboard should not add a web framework, Node build chain,
or outbound CDN dependency to a local collector, and it must not mutate the
database the collector is writing. Label-keyed reports keep joins stable while
the separate wallet directory can expose public addresses for identification.
Recomputing from existing report functions keeps API, CLI, and demo numbers
identical.

**Trade-off.** The read-only API will not migrate an older schema; users must
open the database with a writable collector/report path once after an upgrade.
Requests recompute reports rather than serving cached aggregates, which is fine
at research scale. There is no built-in authentication or TLS, so remote
exposure should sit behind a reverse proxy; the default bind is localhost and
write methods are rejected.

## 21. Dashboard supervises one collector and refreshes live

**Decision.** Acquire a cross-process `flock` lock in the system temp directory
for each resolved database path when `python -m app.main` runs. When
`python -m app.api` starts with `API_AUTO_START_COLLECTOR=1` (default), it
checks that lock; if unlocked it spawns a managed collector child with the same
database and `--backfill-on-start`, and terminates that child on normal API
shutdown. If already locked, it reports the collector as external and leaves
it untouched. The collector runs one rotating recent-history backfill pass when
periodic backfill is disabled, respecting existing limits and RPC cooldowns.
The dashboard polls `/api/collector` and active reports every five seconds,
updating wallet labels and the status badge; the backtest form is exempt.

**Why.** Starting the dashboard should produce both live and recent historical
data without requiring a second terminal or allowing two collectors to write
the same database. A lock outside the database path avoids stale PID-file
cleanup and works for read-only API directories. Bottom-up polling keeps the
dashboard zero-dependency and works against the read-only API.

**Trade-off.** One collector is supported per database path. A managed child
is stopped only on graceful API shutdown (Ctrl+C/SIGTERM); a hard kill leaves
the child running, though the lock still prevents accidental duplicates. The
dashboard is pull-based with a five-second delay rather than push-based, and
auto-start is skipped for the sanitized demo fixture or when explicitly
disabled.


## 22. Backfill diagnostics are persisted and explained in a dedicated tab

**Decision.** Record every completed or failed non-cancelled backfill cycle in
`backfill_cycles` with counts only (mode, wallets checked, queued, seen/queued/
invalid skips, queue-full/cooldown flags, next rotation index, status, error
type), retaining the newest 500 rows. Expose a read-only `/api/backfill`
endpoint with current backfill environment settings, recent cycles, and trades
recorded with `ingest_mode=backfill` aggregated/labeled without wallet addresses.
Add a separate Backfill dashboard tab that explains live WebSocket collection
versus catch-up polling, documents current limits and non-pagination, shows the
latest cycle and cycle history, and lists recent backfilled trades.

**Why.** Backfill behavior was previously visible only as log lines or as
trades appearing unexpectedly. A dedicated view makes it clear what is being
polled, why historical trades can appear, whether a cycle was blocked by a full
queue or RPC cooldown, and which trades came from catch-up rather than live
streaming. Persisting counts keeps diagnostics available to the separate
read-only API process without exposing addresses.

**Trade-off.** Backfill telemetry adds one small SQLite insert per cycle and is
pruned to a bounded history; very frequent polling still writes periodically.
The UI reports process-start environment settings and does not edit them, and
the dashboard text explicitly calls out that backfill currently checks only the
latest per-wallet signature page rather than full paginated history.


## 23. Dashboard maps labels to public wallet addresses

**Decision.** Keep report endpoints keyed by `wallet_1…N` labels, but extend
`GET /api/wallets` to return both the label list and an `addresses` map from
label to public Solana wallet address. The dashboard uses that map to show full
addresses in the wallet selector, an overview Wallet directory table, and wallet
cells in positions/backtests/backfilled trades. Raw addresses are not accepted
as selectors, static assets contain no addresses, and backfill telemetry still
stores counts only.

**Why.** Labels keep reports stable and joins simple, but researchers need to
know which real public wallet a label corresponds to. Wallet addresses are
public chain data, so showing the mapping in a local dashboard is useful and
does not reveal secrets such as `.env` values, API keys, or RPC credentials.

**Trade-off.** Anyone who can reach a remotely exposed dashboard can see which
wallets are being researched and correlate their activity. The default bind is
localhost; keep authentication/TLS in front of any remote deployment. Wallet
order changes can relabel entries when a new address sorts earlier, so the
label is a display index while the exposed address remains the stable identity.
