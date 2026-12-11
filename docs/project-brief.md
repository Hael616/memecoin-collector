> **Status:** This is the original design brief for the project, kept for
> context. The implementation consolidated `monitoring/` into `observation/`
> and `analysis/` into `analytics/`, and made some sources described here
> optional. Where this document and the [README](../README.md) disagree, the
> README and the code are authoritative.

---

**description: Load these instructions when implementing, modifying, reviewing, testing, or extending any part of the Pump.fun Wallet Intelligence & Meme-Coin Research Collector. These instructions define the project's overall goal, architecture, data-flow strategy, source-of-truth rules, timing model, boundaries between collection, detection, snapshotting, monitoring, analysis, and future strategy/execution layers.**

**# applyTo: '**/**.py'**

---

# Pump.fun Wallet Intelligence & Meme-Coin Research Collector

## Project Goal

Build a Python-based **on-chain research and intelligence collector** that accepts any public Solana wallet address and reconstructs that wallet's activity on Pump.fun and relevant Solana DEXs.

The system should transform raw Solana blockchain activity into structured, time-aware research data that can answer questions such as:

- Which Pump.fun tokens did this wallet enter?
- When exactly did it enter?
- How much SOL did it spend?
- How many tokens did it receive?
- What was the token's state at entry?
- What was the market state at entry?
- How quickly did the collector observe the transaction?
- What happened to the token after entry?
- Did the token remain on the Pump.fun bonding curve or graduate?
- What was the liquidity at each observation?
- What was the volume at each observation?
- How and when did the wallet exit?
- What return did the wallet realize?
- What was the maximum opportunity available after entry?
- How consistently does the wallet perform across trades?

The project is a **research/data-collection system**, not a trading bot.

The architecture should, however, be designed so that the collected data can later support:

- wallet intelligence
- Fomo.family wallet tracking
- strategy research
- backtesting
- paper trading
- automated trading execution

The research collector must remain independently useful even if trading functionality is never added.

---

# Core Strategy

## 1. Start from the blockchain

The collector must derive its primary trade information from **Solana on-chain data**.

The architecture should not depend on:

- Discord calls
- Telegram calls
- screenshots
- manually supplied token information
- third-party trading signals

External APIs may be used for discovery, enrichment, validation, or fallback when appropriate, but the blockchain remains the primary source of truth.

The fundamental principle is:

```text
Blockchain
↓
Collect
↓
Parse
↓
Detect
↓
Snapshot
↓
Monitor
↓
Reconstruct
↓
Analyze
```

The system should progressively derive more market information directly from on-chain state rather than requiring an API for every observation.

---

## 2. Wallet discovery and Fomo.family support

The core collector must treat a wallet address as the fundamental identity of a monitored trader.

Wallets may originate from:

- direct user input
- Pump.fun research
- Fomo.family
- other public research sources
- future wallet-discovery systems

Fomo.family should be treated as a **wallet discovery and enrichment source**, not as the primary source of truth for trades.

The preferred flow is:

```text
Fomo.family
↓
Wallet Address
↓
Existing Wallet Monitor
↓
Solana Blockchain
↓
Existing Parser
↓
Existing Trade Detection
```

Fomo-specific information may be stored as metadata, but the actual trade must still be verified using public blockchain activity.

The architecture should therefore allow Fomo wallets to be added later **without creating a separate trading-data pipeline**.

---

# System Architecture

The project should be organized into independent layers with clear responsibilities.

```text

```

            ┌────────────────────┐

            │   Public Wallet    │

            │      Address       │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │   Wallet Monitor   │

            │ Pump.fun / Fomo    │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │   Solana Source    │

            │    RPC / WS        │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │    SOL / Token     │

            │      Parsing       │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │  Trade Detection   │

            │ Pump.fun / DEX     │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │  Entry Snapshot    │

            │ Immutable Baseline │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │ Post-Entry Monitor │

            │  Market / State    │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │ Market Data Layer  │

            │ On-chain / API     │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │   Exit Detection   │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │  Trade / Position  │

            │   Reconstruction   │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │ Performance /      │

            │ Intelligence       │

            └─────────┬──────────┘

                      │

                      ▼

            ┌────────────────────┐

            │ Future Strategy /  │

            │ Trading Execution  │

            └────────────────────┘

```

```

Each layer should have one primary responsibility.

The future trading layer must consume normalized research data rather than bypassing the collector and querying raw blockchain data independently.

---

# Layer Responsibilities

## `config`

Contains project configuration such as:

- monitored wallet(s)
- Solana RPC endpoint
- WebSocket endpoint
- Pump.fun program identifiers
- relevant DEX program identifiers
- polling intervals
- observation intervals
- maximum observation duration
- logging configuration
- environment variables

Secrets must not be hardcoded.

---

## `sources/`

Responsible for interacting with external data sources.

Example:

```text
sources/
├── solana.py
├── pumpfun.py
├── bitquery.py
├── dexscreener.py
└── fomo.py
```

### `solana.py`

Should handle:

- transaction retrieval
- signatures
- slots
- block timestamps
- account information
- account state
- RPC communication
- WebSocket communication

### `pumpfun.py`

Should handle Pump.fun-specific source interactions and protocol information.

### `bitquery.py`

Should handle Bitquery data access where external real-time market or transaction information is required.

### `dexscreener.py`

Should handle DexScreener enrichment and fallback market information.

### `fomo.py`

Should handle Fomo-specific wallet discovery or metadata where required.

Fomo should not become the primary source for validating whether an on-chain trade occurred.

Source modules should return raw or minimally normalized data.

They should not contain business logic for deciding whether a transaction represents a trade.

---

# `detection/`

Responsible for turning raw blockchain information into meaningful events.

Example:

```text
detection/
├── sol_parser.py
├── token_parser.py
├── trade_detector.py
└── protocol detectors
```

The parser should extract facts such as:

```text
SOL balance changes
token balance changes
inner instructions
transaction timestamp
slot
signature
accounts
program interactions
account state
```

The trade detector should then determine whether those facts represent actions such as:

```text
BUY / ENTRY
SELL / EXIT
PARTIAL SELL
NOT A TRADE
```

Pump.fun-specific detection should remain separate from generic transaction parsing.

Post-graduation DEX activity should be detected using protocol-specific logic rather than assuming the token is still on Pump.fun.

Do not mix raw RPC parsing with high-level trading classification.

---

# `snapshots/`

Responsible for freezing historical state.

Example:

```text
snapshots/
└── entry_snapshot.py
```

A snapshot represents what was known about an event at a particular point in time.

Entry snapshots should contain the baseline required for later analysis.

The snapshot may include:

```text
wallet
token
signature
transaction time
detection time
SOL amount
token amount
entry price
market cap
liquidity
volume
bonding-curve state
graduation state
market-data provenance
```

The snapshot should remain stable even as the token's state changes.

---

# `monitoring/`

Responsible for observing what happens **after the entry**.

Observation means **periodic historical snapshots**, not simply watching a token continuously.

The observation lifecycle should be:

```text
ENTRY SNAPSHOT
│
▼
wait
│
▼
OBSERVATION SNAPSHOT
│
▼
wait
│
▼
OBSERVATION SNAPSHOT
│
▼
...
│
▼
maximum observation window
```

The current observation strategy is:

- approximately 10-second cadence
- maximum observation duration of 3 minutes
- every observation is historical
- previous observations must never be overwritten

Potential responsibilities include:

```text
price monitoring
market-cap monitoring
liquidity monitoring
volume monitoring
bonding-curve state
graduation state
DEX pool state
token transfers
wallet balance changes
exit detection
```

Monitoring must append new observations rather than rewriting historical state.

---

# Market Data Architecture

Market data should be collected using a source hierarchy.

The preferred order is:

```text
On-chain state
↓
On-chain transaction-derived data
↓
Bitquery
↓
DexScreener
↓
NULL
```

The goal is to derive as much market information as possible directly from Solana.

External APIs should be used when:

- the relevant on-chain state has not yet been implemented
- direct derivation is temporarily unavailable
- an external source provides useful real-time enrichment
- the value can be independently validated

The observation system should avoid unnecessarily querying external APIs every 10 seconds when the required state can be derived locally or from already-collected blockchain information.

---

## On-chain market-data derivation

For Pump.fun tokens that have not graduated, the system should use the Pump.fun bonding-curve state whenever possible.

Potential derived values include:

```text
virtual SOL reserves
virtual token reserves
token supply
price
market capitalization
bonding-curve progress
liquidity
trading activity
```

The exact calculations must be protocol-specific and deterministic.

For graduated tokens, the collector should eventually derive market state from the relevant DEX pool.

Conceptually:

```text
DEX pool account
↓
Pool decoder
↓
Token reserves
+
Quote reserves
↓
Price / Liquidity
↓
Market state
```

This should eventually allow most observations to be derived without repeatedly depending on market-data APIs.

---

# Graduated and Non-Graduated Tokens

The collector must distinguish between:

```text
Bonding Curve
Graduated
Unknown
```

Observation logic must adapt based on lifecycle state.

For non-graduated tokens:

```text
Pump.fun bonding curve
↓
on-chain state
↓
derived market data
```

For graduated tokens:

```text
DEX pool
↓
on-chain pool state
↓
derived market data
```

Bitquery and DexScreener may remain fallbacks until the required DEX pool decoders are implemented.

The system must not continue applying bonding-curve assumptions after graduation.

Current implementation limitation:

The implemented on-chain decoder currently covers Pump.fun bonding-curve accounts.

Post-graduation Raydium/DEX pool reserve decoding still requires a separate pool-layout decoder.

Until then:

```text
Pump.fun bonding curve
↓
On-chain derivation

Graduated token
↓
Bitquery / DexScreener fallback
```

---

# Liquidity

Liquidity should not be assumed to come from an API.

Where possible, liquidity must be derived from protocol state.

For bonding-curve tokens:

```text
bonding-curve reserves
↓
liquidity calculation
```

For graduated tokens:

```text
DEX pool reserves
↓
liquidity calculation
```

If direct derivation is unavailable, Bitquery or DexScreener may be used as fallback.

Unavailable liquidity should remain:

```text
NULL
```

rather than being replaced with:

```text
0
```

or a guessed value.

---

# Volume

Volume should preferably be derived from on-chain trading activity.

The system should distinguish between:

```text
interval volume
cumulative volume
external reported volume
```

Where possible:

```text
transactions
↓
identify trades
↓
extract quote/token amounts
↓
aggregate
↓
observation volume
```

External API values must retain their source and timestamp.

Do not treat a cumulative API volume value as interval volume unless its semantics are known.

---

# API Usage Strategy

The objective is not:

```text
Every token
↓
Every 10 seconds
↓
Every API
```

Instead:

```text
Every observation interval
↓
Check locally available state
↓
Derive on-chain values
↓
Use external source only where required
```

Bitquery should be used strategically to take advantage of useful real-time data while minimizing unnecessary request/stream usage.

DexScreener should primarily provide enrichment, fallback, or validation rather than being required for every observation.

The collector should avoid hammering external APIs when the required value can be reconstructed from on-chain information already available to the system.

---

# External Data Provenance

Every externally sourced market value must be explicitly identified.

Example:

```text
liquidity
source = onchain
method = pumpfun_bonding_curve
```

or:

```text
liquidity
source = bitquery
```

or:

```text
liquidity
source = dexscreener
```

Market data should retain, where practical:

```text
source
source timestamp
observed timestamp
derivation method
```

The system must be capable of distinguishing:

```text
on-chain fact
derived value
external enrichment
```

---

# `analysis/`

Responsible for converting collected observations into research metrics.

Possible outputs include:

```text
entry price
exit price
realized PnL
ROI
multiple
holding duration
maximum multiple
time to peak
drawdown
entry-to-detection latency
trade frequency
win rate
average return
```

Analysis should operate on collected data rather than directly querying the blockchain whenever possible.

This separation makes results reproducible.

The analysis layer should also support wallet-level intelligence such as:

```text
wallet profitability
average multiple
win rate
entry timing
holding duration
exit timing
consistency
preferred token ranges
graduation behavior
```

---

# Data Flow Principle

Every trade should progress through a predictable pipeline:

```text
Raw Transaction

↓

Parsed Transaction Data

↓

Detected Pump.fun / DEX Event

↓

Normalized Trade Event

↓

Entry / Exit Snapshot

↓

Post-Event Observations

↓

Historical Trade / Position Record

↓

Performance Analysis
```

Each stage should produce a clearer representation of the previous stage.

Avoid passing raw RPC responses through the entire application.

---

# Source of Truth

The project must distinguish between three types of information.

## On-chain facts

Directly derived from Solana:

```text
signature
slot
block time
SOL movement
token movement
token mint
wallet address
transaction accounts
instructions
program interaction
pool state
bonding-curve state
```

These are the strongest evidence.

## Parsed/inferred facts

Derived from interpreting on-chain data:

```text
wallet bought token
wallet sold token
SOL spent
tokens received
trade direction
Pump.fun interaction
DEX interaction
graduation state
price
liquidity
volume
```

These must be produced by deterministic parsing/detection logic.

## External enrichment

Obtained from external services:

```text
market capitalization
price feeds
token metadata
liquidity estimates
social information
Fomo metadata
```

These must be explicitly identified as external data.

Do not present enrichment as if it were directly proven by the transaction.

---

# Time Architecture

Time is a first-class part of the project.

The collector should distinguish between:

```text
transaction_time
retrieval_started_at
retrieval_completed_at
observed_at
parsed_at
detected_at
snapshot_created_at
market_data_time
```

The project should ultimately be capable of measuring:

```text
transaction → retrieval
retrieval → parsing
parsing → detection
detection → snapshot
```

This is important because the collector is intended to support research where the difference between **when something happened** and **when the system noticed it** matters.

Use UTC internally.

---

# Real-Time vs Historical Collection

The project should support two complementary modes.

## Historical reconstruction

Given a wallet address:

```text
wallet
↓
transaction history
↓
identify relevant transactions
↓
reconstruct trades
```

This mode is useful for research and backtesting.

## Real-time monitoring

Given a wallet address:

```text
wallet
↓
new transaction/event
↓
parse immediately
↓
detect trade
↓
snapshot immediately
↓
begin observation
```

This mode is useful for measuring current wallet behavior and collector latency.

The architecture should allow both modes to use the same parsing and detection logic.

---

# Idempotency

Blockchain data may be encountered repeatedly.

Duplicates can occur because of:

- polling
- WebSocket reconnects
- RPC retries
- historical backfills
- application restarts
- repeated transaction requests

Every meaningful event should therefore have a deterministic identity.

Transaction signatures should be used wherever possible.

The same transaction must not silently become multiple trades.

Observation records should also have deterministic identity based on the relevant trade/token and observation point.

---

# Persistence Strategy

The collector should preserve raw evidence separately from normalized research records.

Conceptually:

```text
data/
├── raw/
│   └── transactions/
│
├── normalized/
│   ├── wallets/
│   ├── trades/
│   ├── snapshots/
│   ├── observations/
│   └── market_data/
│
└── analysis/
```

Raw transaction data allows the parser to be re-run when detection or market-data derivation logic improves.

Normalized data provides an easier interface for analysis.

The architecture should avoid throwing away raw information prematurely.

---

# Error Handling

The failure of an enrichment source must not automatically invalidate an on-chain event.

For example:

```text
transaction       ✓
trade detection   ✓
SOL spent         ✓
token amount      ✓
market cap        ✗
liquidity         ✗
volume            ✗
```

should still produce a valid trade record.

Optional information should be nullable rather than fabricated.

Never silently substitute guessed values for unavailable blockchain or market data.

---

# Logging

Logs should make it possible to understand the complete lifecycle of an event.

Useful information includes:

```text
wallet
signature
token mint
protocol
transaction time
observed time
latency
trade direction
SOL amount
token amount
market-data source
market-data time
processing stage
error state
```

Example conceptual log:

```text
[2026-09-11T05:20:31Z]

ENTRY detected

wallet=...
protocol=pumpfun
token=...
signature=...

transaction_time=...
observed_at=...
latency_ms=...

sol_spent=...
token_amount=...

liquidity_source=onchain
```

Logging should help diagnose both correctness and latency problems.

---

# Testing Strategy

Testing should occur at multiple levels.

## Unit tests

Test individual parsers and calculations with deterministic fixtures.

Example:

```text
lamports_to_sol()
get_sol_movements()
parse_token_balances()
decode_bonding_curve()
calculate_price()
calculate_liquidity()
calculate_market_cap()
```

## Detection tests

Feed known transaction structures into the detection layer and verify:

```text
BUY
SELL
PARTIAL_SELL
NOT_A_TRADE
```

are classified correctly.

## Snapshot tests

Verify that a normalized trade creates the expected immutable baseline.

## Observation tests

Verify that observations are created at the expected cadence and that historical snapshots are never overwritten.

Example:

```text
ENTRY
↓
T+10s
↓
T+20s
↓
T+30s
```

must produce separate historical records.

## Market-data tests

Verify deterministic derivation from known:

```text
bonding-curve state
pool reserves
token supply
transactions
```

produces the expected:

```text
price
liquidity
market cap
volume
```

## Integration tests

Verify the complete path:

```text
RPC response

↓
parser

↓
detector

↓
snapshot

↓
observation
```

Live RPC tests should be limited because network responses are less deterministic.

---

# Development Principles

## Build vertically

Do not build every module completely before connecting them.

Instead, make the system work end-to-end in thin slices.

Recommended progression:

```text
Solana transaction

```

↓

```

SOL parser

```

↓

```

token parser

```

↓

```

Pump.fun detection

```

↓

```

entry snapshot

```

↓

```

real-time monitoring

```

↓

```

on-chain market-data derivation

```

↓

```

graduation / DEX state handling

```

↓

```

exit detection

```

↓

```

trade reconstruction

```

↓

```

performance analysis

```

↓

```

Fomo wallet integration

```

↓

```

strategy research

```

↓

```

trading execution
```

Each phase should produce something observable and testable.

---

# Phase Boundaries

The project should evolve through explicit phases.

### Phase 1 — Solana Source

Fetch and inspect transactions for a wallet.

### Phase 2 — SOL / Token Parsing

Extract wallet-level SOL and token movements.

### Phase 3 — Pump.fun Trade Detection

Determine which parsed transactions represent Pump.fun entries/exits.

### Phase 4 — Entry Snapshot

Freeze the state of an entry at the moment it is detected.

### Phase 5 — Post-entry Monitoring

Track token state after entry using periodic snapshots.

### Phase 6 — On-chain Market Data

Derive price, liquidity, market cap, volume, bonding-curve state, and relevant DEX pool state directly from on-chain data where possible.

External services should remain available as fallback/enrichment.

### Phase 7 — Exit Detection

Identify when and how the wallet leaves the position.

### Phase 8 — Trade Reconstruction

Combine entry, observations, and exit into a complete trade/position history.

### Phase 9 — Intelligence / Analytics

Calculate performance and behavioral metrics across trades and wallets.

### Phase 10 — Fomo.family Wallet Integration

Allow wallets discovered through Fomo to enter the same monitoring, parsing, detection, snapshotting, observation, and analysis pipeline.

### Phase 11 — Strategy Research

Use the collected historical data to develop and backtest trading strategies.

### Phase 12 — Trading Execution

Add a separate execution layer capable of consuming strategy decisions and submitting Solana transactions.

The architecture should preserve these boundaries so later phases can be improved without rewriting earlier ones.

---

# Research Integrity

The project is intended to generate data that can later support meaningful analysis.

Therefore:

- Never fabricate missing values.
- Never silently overwrite historical facts.
- Keep timestamps separate.
- Preserve transaction signatures.
- Preserve raw transaction evidence where practical.
- Record data provenance.
- Make derived calculations reproducible.
- Keep external enrichment distinguishable from on-chain facts.
- Preserve every observation as historical data.
- Distinguish bonding-curve state from post-graduation DEX state.
- Never treat Fomo metadata as proof of an on-chain trade.
- Keep research collection independent from trade execution.

The collector's value depends more on **trustworthy data** than on the number of features.

---

# Future Trading Bot Boundary

The future trading bot must consume the research collector rather than replacing it.

The preferred architecture is:

```text
Collection
↓
Parsing
↓
Detection
↓
Snapshot
↓
Observation
↓
Analysis
↓
Strategy
↓
Risk Management
↓
Execution
```

Trading execution should be responsible for:

```text
order construction
wallet signing
slippage
priority fees
transaction submission
confirmation
risk limits
position sizing
```

Research components should not be responsible for executing trades.

A future trading bot must never alter historical research records in order to make execution easier.

---

# Primary Design Principle

The project should behave as a **pipeline for reconstructing reality from on-chain evidence**.

Every component should answer one question:

```text
What happened?
When did it happen?
How do we know?
When did we observe it?
What was the market state?
What happened afterward?
What did the wallet ultimately do?
```

The architecture should make it possible to move from:

```text
wallet address
```

to:

```text
raw transaction
→ parsed movements
→ Pump.fun / DEX trade
→ entry snapshot
→ post-entry history
→ market-state observations
→ graduation / lifecycle changes
→ exit
→ complete trade / position
→ performance analysis
→ wallet intelligence
→ future strategy
→ future execution
```

without losing the evidence or timing information required to verify each step.

The collector is successful when another researcher can take its stored data and understand **exactly what the wallet did, when it did it, how the system detected it, what the token's market state was, where each piece of data came from, what happened afterward, and how every derived conclusion was obtained**.

The architecture must remain extensible so that a wallet discovered through **Fomo.family**, a wallet supplied directly, or a wallet discovered through future research tooling can all pass through the same underlying collection and intelligence pipeline.

The system should therefore be designed first as a **research-grade on-chain intelligence engine**, with Fomo tracking and automated trading treated as future capabilities built on top of that foundation.
