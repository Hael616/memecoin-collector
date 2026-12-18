import argparse
import asyncio
import sys

from app.collector_lock import CollectorAlreadyRunning, CollectorLock
from app.config import DATABASE_PATH
from app.sources.pumpfun import monitor_wallet


async def main(
    database_path: str | None = None, *, backfill_on_start: bool = False
) -> None:
    path = database_path or DATABASE_PATH
    lock = CollectorLock(path)
    if not lock.acquire():
        raise CollectorAlreadyRunning("Collector is already running for this database")
    try:
        await monitor_wallet(path, backfill_on_start=backfill_on_start)
    finally:
        lock.release()


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Monitor configured wallets and collect Solana trades."
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Collector SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--backfill-on-start",
        action="store_true",
        help=(
            "Run one bounded recent-history backfill pass on startup when "
            "periodic backfill is disabled."
        ),
    )
    args = parser.parse_args(argv)
    try:
        asyncio.run(
            main(args.database, backfill_on_start=args.backfill_on_start)
        )
    except CollectorAlreadyRunning as error:
        print(str(error), file=sys.stderr)
        return 0
    except ValueError as error:
        print(f"Collector failed to start: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
