import sqlite3
from pathlib import Path


def get_connection(
    database_path: str, *, read_only: bool = False
) -> sqlite3.Connection:
    path = Path(database_path)
    if read_only:
        if not path.exists():
            raise FileNotFoundError(f"Database not found: {database_path}")
        uri = path.expanduser().resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        connection = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection
