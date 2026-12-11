# Roadmap

The collector is useful today, but it is deliberately a research system rather
than a finished product. These are the next improvements that would matter most,
roughly in order, with the constraint that each one stays testable offline.

## Near term

### 1. Structured logging and metrics

Replace `print` calls with structured, leveled logging and add counters for
received signatures, parsed trades, skipped checkpoints, RPC retries, and
rate-limit cooldowns. A small health/metrics endpoint or periodic summary line
would make long collection runs observable.

**Acceptance:** live-run warnings carry wallet label, mint, signature, and
reason; tests assert the emitted records without capturing stdout.

**Why first:** the collector currently reports failures only by printing, so a
stale window or a rejected RPC is easy to miss over hours of running.

### 2. Raydium CLMM, Meteora, and Orca pool decoding

Decode the remaining major venues on-chain instead of relying on external USD
enrichment. Each venue needs a layout decoder, pool verification, and fixture
tests built from real accounts.

**Acceptance:** pool state is decoded and labeled `onchain`; a non-WSOL or
undecoded pool is still explicitly marked rather than silently approximated.

**Why:** this directly removes the largest labeled limitation in the README and
keeps the SOL-denominated invariant across more of the market.

### 3. Queue-based ingestion with backpressure

Move WebSocket handling, transaction fetching, and parsing onto bounded queues
with explicit drop/retry policy. Today, slow RPC calls can delay checkpoint
capture because collection and observation share the event loop.

**Acceptance:** a simulated slow RPC does not delay checkpoint scheduling beyond
the lateness budget; queue depth and dropped work are counted.

## Medium term

### 4. RPC failover and provider abstraction

Support multiple HTTP/WebSocket endpoints with health checks, failover, and
per-provider rate-limit budgets. Keep the current free-tier behavior as the
default.

**Acceptance:** a failing primary endpoint fails over without losing live
subscriptions; failover is covered by a deterministic fake transport.

### 5. Walk-forward and parameter-sweep backtesting

Add train/test splits over time, parameter sweeps, and a summary of sensitivity
to fees, slippage, and exit rules. Keep the current single-run report as the
primitive.

**Acceptance:** the same stored data plus the same config yields identical
results; swept results are reported with the number of entries per bucket so
small samples are visible.

### 6. Dockerfile and reproducible demo dataset

Ship a container image and a small, sanitized fixture database so a reviewer can
run every report without an RPC endpoint or API key.

**Acceptance:** `docker build` plus one command produces the wallet performance,
positions, intelligence, performance, and backtest reports from fixture data.

## Longer term

- Native token-account balance reconstruction for wallets whose trades route
  through temporary accounts.
- Multi-venue round-trip detection across graduation (curve fill to pool exit).
- Configurable observation horizons per entry rather than one global window.
- A read-only API layer over the reports for a dashboard.

## Deliberately out of scope

The project is a collector and research tool, not a trading bot. Automated
execution, key management, and order placement stay out of this repository; the
data model is designed so a separate execution system could consume it.
