import argparse
import sqlite3
import time

from app.config import DATABASE_PATH


def watch(database_path: str, interval: float) -> None:
    last_id = 0
    print(f"Watching {database_path} for new observations. Press Ctrl+C to stop.")
    try:
        while True:
            connection = sqlite3.connect(
                f"file:{database_path}?mode=ro",
                uri=True,
                timeout=0.2,
            )
            try:
                rows = connection.execute(
                    """
                          SELECT id, elapsed_seconds, token_mint, price, market_cap,
                              liquidity, liquidity_unit, liquidity_sol, price_sol,
                              bonding_curve_complete, volume, source
                    FROM observation_snapshots
                    WHERE id > ?
                    ORDER BY id
                    """,
                    (last_id,),
                ).fetchall()
            finally:
                connection.close()

            for row in rows:
                last_id = row[0]
                print(
                    f"id={row[0]} elapsed={row[1]}s mint={row[2]} "
                    f"price={row[3]} market_cap={row[4]} "
                    f"liquidity={row[5]} {row[6]} liquidity_sol={row[7]} "
                    f"price_sol={row[8]} curve_complete={row[9]} "
                    f"volume={row[10]} source={row[11]}",
                    flush=True,
                )
            time.sleep(interval)
    except KeyboardInterrupt:
        print("Stopped watching.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Watch new observation snapshots")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    watch(DATABASE_PATH, args.interval)


if __name__ == "__main__":
    main()
