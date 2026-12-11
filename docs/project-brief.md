# Project brief

> **Status:** the implementation is authoritative. Where this brief and the
> [README](../README.md) or the code disagree, follow the README and code.

## Goal

Build a Python on-chain research collector that accepts any public Solana
wallet and reconstructs its Pump.fun and graduated-DEX activity into
time-aware, auditable research data.

It should answer:

- What did the wallet do, when, and at what SOL price?
- What was the token and market state at entry?
- How quickly did the system observe the transaction?
- What happened to the token afterward: MFE, MAE, drawdown, graduation?
- How and when did the wallet exit?
- What did it ultimately realize, and how consistent is it across trades?

The collector is a **research/data-collection system, not a trading bot**. It
must remain useful even if execution is never added.

## Non-goals

- Automated trading, order placement, or key management.
- Treating calls, screenshots, or third-party signals as trade evidence.
- Fabricating missing prices, liquidity, volume, or PnL.

## Principles

1. **Blockchain first.** Trades are derived from Solana transactions. External
   sources may discover, enrich, validate, or fall back, but they are not the
   source of truth.
2. **SOL is canonical.** USD is optional enrichment and is always labeled.
3. **Preserve evidence.** Raw transactions are stored before parsing; replay is
   possible when parsers change.
4. **History is append-only.** Observations are never overwritten.
5. **Identity is deterministic.** Trades use `(signature, wallet)`; entries use
   `entry_key = signature:wallet`.
6. **Missing data stays missing.** Optional fields are nullable, never guessed.
7. **Analysis is read-only.** Reports consume the database and never mutate
   collection.
8. **Fomo is discovery, not proof.** Every trade is still verified on-chain.

## Pipeline

```text
wallet
  -> source (RPC/WebSocket)
  -> parse
  -> detect
  -> entry snapshot
  -> post-entry observation
  -> exit detection
  -> position reconstruction
  -> analytics
  -> strategy research
```

Each layer should produce a clearer representation of the previous one and
should be testable offline.

## Layers

| Layer | Responsibility |
| --- | --- |
| `config` | Environment-driven settings; no hardcoded secrets |
| `sources/` | Solana RPC/WS, Pump.fun, market data, Fomo discovery |
| `detection/` | Turn raw transactions into normalized buy/sell events |
| `snapshots/` | Freeze immutable entry state |
| `observation/` | Schedule and persist post-entry checkpoints |
| `database/` | SQLite repositories, replay, reset, watch |
| `analytics/` | Wallet PnL, positions, intelligence, performance |
| `strategy/` | Deterministic backtesting over stored evidence |

## Phases

1. **Solana source** — fetch and inspect wallet transactions.
2. **SOL/token parsing** — extract wallet-level movements.
3. **Trade detection** — classify Pump.fun and DEX buys/sells.
4. **Entry snapshot** — freeze the entry baseline.
5. **Post-entry observation** — periodic historical checkpoints.
6. **On-chain market data** — derive price, liquidity, market cap, volume.
7. **Exit detection** — identify when and how the wallet leaves.
8. **Position reconstruction** — combine entry, observations, and exits.
9. **Intelligence/analytics** — performance and behavior across wallets.
10. **Fomo admission** — discovered wallets enter the same pipeline.
11. **Strategy research** — backtest strategies on collected data.
12. **Execution** — separate future layer; out of scope here.

## Research integrity

- Never fabricate missing values.
- Never silently overwrite historical facts.
- Keep timestamps separate.
- Preserve signatures and raw transaction evidence.
- Record provenance for every external value.
- Keep on-chain facts, derived values, and enrichment distinguishable.
- Preserve every observation.
- Distinguish bonding-curve state from post-graduation pool state.
- Never treat Fomo metadata as proof of a trade.
- Keep collection independent from execution.

## Success criterion

Another researcher can take the stored data and explain exactly what the wallet
did, when it did it, how the system detected it, what the market state was,
where each value came from, what happened afterward, and how every derived
conclusion was obtained.

## Further reading

- [README](../README.md) — setup, commands, data model
- [Configuration](configuration.md) — all environment variables and semantics
- [Design decisions](design-decisions.md) — why the system works this way
- [Roadmap](roadmap.md) — what comes next
