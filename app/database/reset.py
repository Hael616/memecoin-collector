import argparse
import sqlite3

from app.config import DATABASE_PATH


def clear_database(database_path: str) -> dict[str, int]:
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in tables:
            connection.execute(f'DELETE FROM "{table}"')
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'"
        ).fetchone():
            connection.execute("DELETE FROM sqlite_sequence")
        connection.commit()
    finally:
        connection.close()

    connection = sqlite3.connect(database_path)
    try:
        return {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Clear the collector database contents"
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="confirm deletion without an interactive prompt",
    )
    args = parser.parse_args()

    if not args.yes:
        answer = input(
            f"Clear all rows from {DATABASE_PATH} while preserving its schema? [y/N] "
        )
        if answer.strip().lower() not in {"y", "yes"}:
            print("Database unchanged.")
            return

    remaining = clear_database(DATABASE_PATH)
    print(f"Cleared {DATABASE_PATH}")
    print("Remaining rows:", remaining)


if __name__ == "__main__":
    main()
