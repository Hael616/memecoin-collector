# Roadmap

The collector is useful today, but it is deliberately a research system rather
than a finished product. These are the next improvements that would matter most,
roughly in order, with the constraint that each one stays testable offline.

## Longer term

All originally planned roadmap items are implemented. Possible later
extensions include live-push dashboard updates (the current dashboard fetches
reports on navigation) and authenticated shared hosting behind a reverse proxy.
Open data-coverage limitations are tracked in the [README](../README.md#limitations).

## Deliberately out of scope

The project is a collector and research tool, not a trading bot. Automated
execution, key management, and order placement stay out of this repository; the
data model is designed so a separate execution system could consume it.
