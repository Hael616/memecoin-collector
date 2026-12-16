# Roadmap

The collector is useful today, but it is deliberately a research system rather
than a finished product. These are the next improvements that would matter most,
roughly in order, with the constraint that each one stays testable offline.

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
