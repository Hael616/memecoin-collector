# Roadmap

The collector is useful today, but it is deliberately a research system rather
than a finished product. These are the next improvements that would matter most,
roughly in order, with the constraint that each one stays testable offline.

## Next up

### 1. Dockerfile and reproducible demo dataset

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
