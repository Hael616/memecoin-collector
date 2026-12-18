import json
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from app.database.connection import get_connection
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.raw_transaction import RawTransaction
from app.models.trade import Trade


def _decimal_value(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _datetime_value(value: object) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value))


class TradeRepository:
    def __init__(self, database_path: str, *, read_only: bool = False):
        self.database_path = database_path
        self.read_only = read_only
        if read_only:
            if not Path(database_path).exists():
                raise FileNotFoundError(f"Database not found: {database_path}")
        else:
            self._create_tables()

    def _connection(self):
        return get_connection(self.database_path, read_only=self.read_only)

    def _create_tables(self) -> None:
        with self._connection() as connection:
            connection.executescript("""
				CREATE TABLE IF NOT EXISTS trades (
					signature TEXT NOT NULL,
					timestamp INTEGER,
					timestamp_human TEXT,
					wallet TEXT NOT NULL,
					side TEXT NOT NULL,
					mint TEXT NOT NULL,
					sol_amount TEXT NOT NULL,
					token_amount TEXT NOT NULL,
					program TEXT NOT NULL,
					latency_json TEXT NOT NULL,
					token_decimals INTEGER,
					gross_sol TEXT,
					fee_sol TEXT,
					net_sol TEXT,
					tx_fee_sol TEXT,
					PRIMARY KEY (signature, wallet)
				);
				CREATE TABLE IF NOT EXISTS raw_transactions (
					signature TEXT PRIMARY KEY,
					slot INTEGER,
					block_time INTEGER,
					fetched_at TEXT NOT NULL,
					parser_version TEXT,
					transaction_json TEXT NOT NULL
				);
				CREATE TABLE IF NOT EXISTS observations (
					id INTEGER PRIMARY KEY AUTOINCREMENT,
					entry_key TEXT NOT NULL UNIQUE,
					started_at TEXT NOT NULL,
					ends_at TEXT NOT NULL,
					status TEXT NOT NULL,
					intervals_json TEXT,
					FOREIGN KEY(entry_key) REFERENCES entry_snapshots(entry_key)
				);
                CREATE TABLE IF NOT EXISTS observation_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_snapshot_id TEXT NOT NULL,
                    wallet_address TEXT NOT NULL,
                    token_mint TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    target_at TEXT,
                    elapsed_seconds INTEGER NOT NULL,
                    price TEXT,
                    market_cap TEXT,
                    market_cap_sol TEXT,
                    liquidity TEXT,
                    liquidity_unit TEXT,
                    liquidity_sol TEXT,
                    price_sol TEXT,
                    volume TEXT,
                    buy_volume TEXT,
                    sell_volume TEXT,
                    total_volume TEXT,
                    net_flow TEXT,
                    buy_count INTEGER,
                    sell_count INTEGER,
                    bonding_curve_complete INTEGER,
                    virtual_sol_reserves INTEGER,
                    virtual_token_reserves INTEGER,
                    source TEXT NOT NULL DEFAULT 'unknown',
                    raw_reference_json TEXT,
                    UNIQUE(entry_snapshot_id, elapsed_seconds),
                    FOREIGN KEY(entry_snapshot_id)
                        REFERENCES entry_snapshots(entry_key)
                );
                CREATE TABLE IF NOT EXISTS entry_snapshots (
                    entry_key TEXT PRIMARY KEY,
                    transaction_signature TEXT NOT NULL,
                    wallet_address TEXT NOT NULL,
                    token_mint TEXT NOT NULL,
                    slot INTEGER,
                    transaction_time TEXT,
                    observed_at TEXT NOT NULL,
                    snapshot_created_at TEXT NOT NULL,
                    detection_latency_ms REAL,
                    sol_spent TEXT NOT NULL,
                    token_amount TEXT NOT NULL,
                    token_decimals INTEGER,
                    token_price_sol_at_entry TEXT,
                    gross_sol_spent TEXT,
                    fee_sol TEXT,
                    tx_fee_sol TEXT,
                    token_price_sol_at_entry_gross TEXT,
                    market_cap_sol_at_entry TEXT,
                    liquidity_sol_at_entry TEXT,
                    token_price_at_entry TEXT,
                    market_cap_at_entry TEXT,
                    liquidity_at_entry TEXT,
                    source TEXT NOT NULL,
                    raw_reference_json TEXT,
                    UNIQUE(transaction_signature, wallet_address)
                );
                CREATE TABLE IF NOT EXISTS seen_signatures (
                    signature TEXT NOT NULL,
                    wallet TEXT NOT NULL,
                    seen_at TEXT NOT NULL,
                    PRIMARY KEY (signature, wallet)
                );
                CREATE TABLE IF NOT EXISTS backfill_cycles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    wallets_checked INTEGER NOT NULL DEFAULT 0,
                    signatures_scheduled INTEGER NOT NULL DEFAULT 0,
                    signatures_seen INTEGER NOT NULL DEFAULT 0,
                    signatures_blocked INTEGER NOT NULL DEFAULT 0,
                    signatures_invalid INTEGER NOT NULL DEFAULT 0,
                    deferred_queue_full INTEGER NOT NULL DEFAULT 0,
                    cooldown_stopped INTEGER NOT NULL DEFAULT 0,
                    next_index INTEGER,
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT
                );
				""")
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(observation_snapshots)"
                )
            }
            if "volume" not in columns:
                connection.execute(
                    "ALTER TABLE observation_snapshots ADD COLUMN volume TEXT"
                )
            if "source" not in columns:
                connection.execute(
                    "ALTER TABLE observation_snapshots ADD COLUMN source TEXT NOT NULL DEFAULT 'unknown'"
                )
            for column, definition in (
                ("price", "TEXT"),
                ("market_cap", "TEXT"),
                ("liquidity", "TEXT"),
                ("liquidity_unit", "TEXT"),
                ("liquidity_sol", "TEXT"),
                ("price_sol", "TEXT"),
                ("market_cap_sol", "TEXT"),
                ("bonding_curve_complete", "INTEGER"),
                ("virtual_sol_reserves", "INTEGER"),
                ("virtual_token_reserves", "INTEGER"),
                ("target_at", "TEXT"),
                ("market_data_time", "TEXT"),
                ("market_data_age_ms", "REAL"),
                ("buy_volume", "TEXT"),
                ("sell_volume", "TEXT"),
                ("total_volume", "TEXT"),
                ("net_flow", "TEXT"),
                ("buy_count", "INTEGER"),
                ("sell_count", "INTEGER"),
                ("interval_buy_volume", "TEXT"),
                ("interval_sell_volume", "TEXT"),
                ("interval_total_volume", "TEXT"),
                ("interval_net_flow", "TEXT"),
                ("interval_buy_count", "INTEGER"),
                ("interval_sell_count", "INTEGER"),
                ("volume_basis", "TEXT"),
                ("volume_source", "TEXT"),
                ("volume_start_at", "TEXT"),
                ("volume_end_at", "TEXT"),
                ("raw_reference_json", "TEXT"),
            ):
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE observation_snapshots ADD COLUMN {column} {definition}"
                    )

            trade_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(trades)")
            }
            for column, definition in (
                ("token_decimals", "INTEGER"),
                ("gross_sol", "TEXT"),
                ("fee_sol", "TEXT"),
                ("net_sol", "TEXT"),
                ("tx_fee_sol", "TEXT"),
            ):
                if column not in trade_columns:
                    connection.execute(
                        f"ALTER TABLE trades ADD COLUMN {column} {definition}"
                    )

            self._migrate_trades_to_text(connection)

            entry_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(entry_snapshots)")
            }
            for column, definition in (
                ("token_decimals", "INTEGER"),
                ("token_price_sol_at_entry", "TEXT"),
                ("gross_sol_spent", "TEXT"),
                ("fee_sol", "TEXT"),
                ("tx_fee_sol", "TEXT"),
                ("token_price_sol_at_entry_gross", "TEXT"),
                ("market_cap_sol_at_entry", "TEXT"),
                ("liquidity_sol_at_entry", "TEXT"),
                ("token_price_at_entry", "TEXT"),
                ("market_cap_at_entry", "TEXT"),
                ("liquidity_at_entry", "TEXT"),
                ("signature_received_at", "TEXT"),
                ("retrieval_started_at", "TEXT"),
                ("retrieval_completed_at", "TEXT"),
                ("parsed_at", "TEXT"),
                ("detected_at", "TEXT"),
            ):
                if column not in entry_columns:
                    connection.execute(
                        f"ALTER TABLE entry_snapshots ADD COLUMN {column} {definition}"
                    )

            observation_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(observations)")
            }
            if "intervals_json" not in observation_columns:
                connection.execute(
                    "ALTER TABLE observations ADD COLUMN intervals_json TEXT"
                )

            self._migrate_multi_wallet_keys(connection)
            connection.execute("""
                INSERT OR IGNORE INTO seen_signatures (
                    signature, wallet, seen_at
                )
                SELECT
                    signature, wallet,
                    COALESCE(timestamp_human, datetime('now'))
                FROM trades
            """)

    @staticmethod
    def _migrate_multi_wallet_keys(connection) -> None:
        """Give trades, entries, and observation windows per-wallet identity.

        Older databases keyed everything by transaction signature, so a
        transaction involving two watched wallets could only keep the first
        attribution. The rebuild adds a composite trade key and an entry key
        derived from ``signature:wallet``.
        """
        trade_pk = [
            row["name"]
            for row in connection.execute("PRAGMA table_info(trades)")
            if row["pk"]
        ]
        if trade_pk != ["signature", "wallet"]:
            connection.executescript("""
                CREATE TABLE trades_multi (
                    signature TEXT NOT NULL,
                    timestamp INTEGER,
                    timestamp_human TEXT,
                    wallet TEXT NOT NULL,
                    side TEXT NOT NULL,
                    mint TEXT NOT NULL,
                    sol_amount TEXT NOT NULL,
                    token_amount TEXT NOT NULL,
                    program TEXT NOT NULL,
                    latency_json TEXT NOT NULL,
                    token_decimals INTEGER,
                    gross_sol TEXT,
                    fee_sol TEXT,
                    net_sol TEXT,
                    tx_fee_sol TEXT,
                    PRIMARY KEY (signature, wallet)
                );
                INSERT OR IGNORE INTO trades_multi (
                    signature, timestamp, timestamp_human, wallet, side, mint,
                    sol_amount, token_amount, program, latency_json,
                    token_decimals, gross_sol, fee_sol, net_sol, tx_fee_sol
                )
                SELECT
                    signature, timestamp, timestamp_human, wallet, side, mint,
                    sol_amount, token_amount, program, latency_json,
                    token_decimals, gross_sol, fee_sol, net_sol, tx_fee_sol
                FROM trades;
                DROP TABLE trades;
                ALTER TABLE trades_multi RENAME TO trades;
            """)

        entry_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(entry_snapshots)")
        }
        if "entry_key" in entry_columns:
            return

        connection.executescript("""
            CREATE TABLE entry_snapshots_multi (
                entry_key TEXT PRIMARY KEY,
                transaction_signature TEXT NOT NULL,
                wallet_address TEXT NOT NULL,
                token_mint TEXT NOT NULL,
                slot INTEGER,
                transaction_time TEXT,
                observed_at TEXT NOT NULL,
                snapshot_created_at TEXT NOT NULL,
                detection_latency_ms REAL,
                sol_spent TEXT NOT NULL,
                token_amount TEXT NOT NULL,
                token_decimals INTEGER,
                token_price_sol_at_entry TEXT,
                gross_sol_spent TEXT,
                fee_sol TEXT,
                tx_fee_sol TEXT,
                token_price_sol_at_entry_gross TEXT,
                market_cap_sol_at_entry TEXT,
                liquidity_sol_at_entry TEXT,
                token_price_at_entry TEXT,
                market_cap_at_entry TEXT,
                liquidity_at_entry TEXT,
                source TEXT NOT NULL,
                raw_reference_json TEXT,
                signature_received_at TEXT,
                retrieval_started_at TEXT,
                retrieval_completed_at TEXT,
                parsed_at TEXT,
                detected_at TEXT,
                UNIQUE(transaction_signature, wallet_address)
            );
            INSERT INTO entry_snapshots_multi (
                entry_key, transaction_signature, wallet_address, token_mint,
                slot, transaction_time, observed_at, snapshot_created_at,
                detection_latency_ms, sol_spent, token_amount, token_decimals,
                token_price_sol_at_entry, gross_sol_spent, fee_sol, tx_fee_sol,
                token_price_sol_at_entry_gross, market_cap_sol_at_entry,
                liquidity_sol_at_entry, token_price_at_entry,
                market_cap_at_entry, liquidity_at_entry, source,
                raw_reference_json, signature_received_at,
                retrieval_started_at, retrieval_completed_at, parsed_at,
                detected_at
            )
            SELECT
                transaction_signature || ':' || wallet_address,
                transaction_signature, wallet_address, token_mint, slot,
                transaction_time, observed_at, snapshot_created_at,
                detection_latency_ms, sol_spent, token_amount, token_decimals,
                token_price_sol_at_entry, gross_sol_spent, fee_sol, tx_fee_sol,
                token_price_sol_at_entry_gross, market_cap_sol_at_entry,
                liquidity_sol_at_entry, token_price_at_entry,
                market_cap_at_entry, liquidity_at_entry, source,
                raw_reference_json, signature_received_at,
                retrieval_started_at, retrieval_completed_at, parsed_at,
                detected_at
            FROM entry_snapshots;
        """)
        connection.execute("""
            UPDATE observation_snapshots
            SET entry_snapshot_id = entry_snapshot_id || ':' || (
                SELECT wallet_address FROM entry_snapshots
                WHERE transaction_signature = observation_snapshots.entry_snapshot_id
            )
            WHERE EXISTS (
                SELECT 1 FROM entry_snapshots
                WHERE transaction_signature = observation_snapshots.entry_snapshot_id
            )
        """)
        observation_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(observations)")
        }
        if "signature" in observation_columns:
            connection.executescript("""
                CREATE TABLE observations_multi (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_key TEXT NOT NULL UNIQUE,
                    started_at TEXT NOT NULL,
                    ends_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    intervals_json TEXT
                );
                INSERT OR IGNORE INTO observations_multi (
                    entry_key, started_at, ends_at, status, intervals_json
                )
                SELECT
                    COALESCE(
                        (
                            SELECT e.transaction_signature || ':' || e.wallet_address
                            FROM entry_snapshots e
                            WHERE e.transaction_signature = o.signature
                            LIMIT 1
                        ),
                        o.signature
                    ),
                    o.started_at, o.ends_at, o.status, o.intervals_json
                FROM observations o;
                DROP TABLE observations;
                ALTER TABLE observations_multi RENAME TO observations;
            """)
        connection.executescript("""
            DROP TABLE entry_snapshots;
            ALTER TABLE entry_snapshots_multi RENAME TO entry_snapshots;
        """)

    @staticmethod
    def _migrate_trades_to_text(connection) -> None:
        """Rewrite legacy REAL trade amounts as exact decimal TEXT.

        SQLite cannot alter a column type in place, so the table is rebuilt.
        Existing REAL values are cast to their shortest text representation.
        """
        columns = {
            row["name"]: (row["type"] or "").upper()
            for row in connection.execute("PRAGMA table_info(trades)")
        }
        if not columns or columns.get("sol_amount") == "TEXT":
            return
        connection.executescript("""
            CREATE TABLE trades_text (
                signature TEXT NOT NULL,
                timestamp INTEGER,
                timestamp_human TEXT,
                wallet TEXT NOT NULL,
                side TEXT NOT NULL,
                mint TEXT NOT NULL,
                sol_amount TEXT NOT NULL,
                token_amount TEXT NOT NULL,
                program TEXT NOT NULL,
                latency_json TEXT NOT NULL,
                token_decimals INTEGER,
                gross_sol TEXT,
                fee_sol TEXT,
                net_sol TEXT,
                tx_fee_sol TEXT,
                PRIMARY KEY (signature, wallet)
            );
            INSERT INTO trades_text (
                signature, timestamp, timestamp_human, wallet, side, mint,
                sol_amount, token_amount, program, latency_json, token_decimals,
                gross_sol, fee_sol, net_sol, tx_fee_sol
            )
            SELECT
                signature, timestamp, timestamp_human, wallet, side, mint,
                CAST(sol_amount AS TEXT), CAST(token_amount AS TEXT), program,
                COALESCE(latency_json, '{}'), token_decimals,
                CAST(gross_sol AS TEXT), CAST(fee_sol AS TEXT),
                CAST(net_sol AS TEXT), CAST(tx_fee_sol AS TEXT)
            FROM trades;
            DROP TABLE trades;
            ALTER TABLE trades_text RENAME TO trades;
        """)

    def save_trade(self, trade: Trade) -> None:
        with self._connection() as connection:
            connection.execute(
                """
				INSERT OR REPLACE INTO trades
				(signature, timestamp, timestamp_human, wallet, side, mint,
				 sol_amount, token_amount, program, latency_json, token_decimals,
				 gross_sol, fee_sol, net_sol, tx_fee_sol)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
				""",
                (
                    trade.signature,
                    trade.timestamp,
                    trade.timestamp_human,
                    trade.wallet,
                    trade.side,
                    trade.mint,
                    str(trade.sol_amount),
                    str(trade.token_amount),
                    trade.program,
                    json.dumps(trade.latency_ms),
                    trade.token_decimals,
                    (
                        str(trade.gross_sol)
                        if trade.gross_sol is not None
                        else None
                    ),
                    (
                        str(trade.fee_sol)
                        if trade.fee_sol is not None
                        else None
                    ),
                    (
                        str(trade.net_sol)
                        if trade.net_sol is not None
                        else None
                    ),
                    (
                        str(trade.tx_fee_sol)
                        if trade.tx_fee_sol is not None
                        else None
                    ),
                ),
            )

    def has_trade(self, signature: str, wallet: str | None = None) -> bool:
        query = "SELECT 1 FROM trades WHERE signature = ?"
        parameters: tuple[str, ...] = (signature,)
        if wallet is not None:
            query += " AND wallet = ?"
            parameters = (signature, wallet)
        query += " LIMIT 1"
        with self._connection() as connection:
            return (
                connection.execute(query, parameters).fetchone() is not None
            )

    def mark_signature_seen(
        self, signature: str, wallets: Sequence[str]
    ) -> None:
        """Remember that a signature was parsed for each watched wallet.

        This is separate from trade existence: a signature can be a non-trade
        for one wallet and a trade for another. Backfill uses it to avoid
        reprocessing the same signature for the same wallet.
        """
        if not wallets:
            return
        seen_at = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            connection.executemany(
                """
                INSERT OR IGNORE INTO seen_signatures (
                    signature, wallet, seen_at
                ) VALUES (?, ?, ?)
                """,
                [(signature, wallet, seen_at) for wallet in wallets],
            )

    def has_seen_signature(self, signature: str, wallet: str) -> bool:
        with self._connection() as connection:
            return (
                connection.execute(
                    """
                    SELECT 1 FROM seen_signatures
                    WHERE signature = ? AND wallet = ?
                    LIMIT 1
                    """,
                    (signature, wallet),
                ).fetchone()
                is not None
            )

    def start_observation(
        self,
        trade: Trade,
        duration_seconds: int,
        *,
        intervals: Sequence[int] | None = None,
    ) -> None:
        started = datetime.now(timezone.utc)
        ends = started.timestamp() + duration_seconds
        ends_at = datetime.fromtimestamp(ends, tz=timezone.utc)
        entry_key = f"{trade.signature}:{trade.wallet}"
        intervals_json = (
            json.dumps(list(intervals)) if intervals is not None else None
        )
        with self._connection() as connection:
            connection.execute(
                """
				INSERT OR REPLACE INTO observations
				(entry_key, started_at, ends_at, status, intervals_json)
				VALUES (?, ?, ?, ?, ?)
				""",
                (
                    entry_key,
                    started.isoformat(),
                    ends_at.isoformat(),
                    "observing",
                    intervals_json,
                ),
            )

    def finish_observation(self, entry_key: str) -> None:
        """Mark an observation as complete."""
        with self._connection() as connection:
            connection.execute(
                "UPDATE observations SET status = ? WHERE entry_key = ?",
                ("complete", entry_key),
            )

    def skip_observation(
        self,
        entry_key: str,
        *,
        reason: str,
        intervals: Sequence[int] | None = None,
    ) -> None:
        """Record that an observation window was deliberately not started.

        Backfilled entries older than the observation window must not be
        observed retroactively. Persisting the skip keeps that decision
        auditable instead of leaving only a log line.
        """
        now = datetime.now(timezone.utc)
        intervals_json = (
            json.dumps(list(intervals)) if intervals is not None else None
        )
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO observations
                (entry_key, started_at, ends_at, status, intervals_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entry_key) DO UPDATE SET
                    status = excluded.status,
                    intervals_json = COALESCE(
                        excluded.intervals_json,
                        observations.intervals_json
                    )
                """,
                (
                    entry_key,
                    now.isoformat(),
                    now.isoformat(),
                    f"skipped:{reason}",
                    intervals_json,
                ),
            )

    def get_observation_status_counts(
        self, wallet: str | None = None
    ) -> dict[str, int]:
        """Count observation lifecycle states, optionally for one wallet."""
        query = """
            SELECT o.status, COUNT(*) AS count
            FROM observations o
            JOIN entry_snapshots e
              ON e.entry_key = o.entry_key
        """
        parameters: tuple[str, ...] = ()
        if wallet is not None:
            query += " WHERE e.wallet_address = ?"
            parameters = (wallet,)
        query += " GROUP BY o.status"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return {row["status"]: row["count"] for row in rows}

    def get_activity_in_window(
        self,
        mint: str,
        wallet: str,
        start_time: float,
        end_time: float,
        *,
        include_start: bool = True,
        basis: str = "gross",
    ) -> dict[str, Decimal | int | None]:
        """Aggregate SOL activity for a mint in a time window.

        Volumes use `gross_sol` by default (wallet flow including Pump fees) or
        `net_sol` when requested. `include_start=False` makes the window
        half-open, which is used to build per-interval volumes without
        double-counting the previous checkpoint.
        """
        if basis not in {"gross", "net"}:
            raise ValueError("basis must be 'gross' or 'net'")
        column = "gross_sol" if basis == "gross" else "net_sol"
        operator = ">=" if include_start else ">"
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT side, COALESCE({column}, sol_amount) AS volume
                FROM trades
                WHERE mint = ? AND wallet = ? AND timestamp {operator} ?
                  AND timestamp <= ?
                """,
                (mint, wallet, int(start_time), int(end_time)),
            ).fetchall()

        buy_volume = Decimal(0)
        sell_volume = Decimal(0)
        buy_count = 0
        sell_count = 0

        for side, volume in rows:
            if volume is None:
                continue
            amount = Decimal(str(volume))
            if side == "buy":
                buy_volume += amount
                buy_count += 1
            elif side == "sell":
                sell_volume += amount
                sell_count += 1

        total_volume = buy_volume + sell_volume
        net_flow = buy_volume - sell_volume
        return {
            "buy_volume": buy_volume if buy_volume > 0 else None,
            "sell_volume": sell_volume if sell_volume > 0 else None,
            "total_volume": total_volume if total_volume > 0 else None,
            "net_flow": net_flow if net_flow != 0 else None,
            "buy_count": buy_count if buy_count > 0 else None,
            "sell_count": sell_count if sell_count > 0 else None,
        }

    def save_observation_snapshot(self, snapshot: ObservationSnapshot) -> bool:
        """Append one checkpoint without replacing an existing observation.
        
        Each checkpoint is persisted as an independent historical record.
        Target time and actual capture time are stored separately for scheduling accuracy.
        Activity metrics (volumes/counts) must be derived from observed trades.
        """
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO observation_snapshots (
                    entry_snapshot_id, wallet_address, token_mint, observed_at, target_at,
                    market_data_time, market_data_age_ms,
                    elapsed_seconds, price, market_cap, market_cap_sol, liquidity,
                    liquidity_unit, liquidity_sol, price_sol, bonding_curve_complete,
                    virtual_sol_reserves, virtual_token_reserves, source,
                    buy_volume, sell_volume, total_volume, net_flow,
                    buy_count, sell_count,
                    interval_buy_volume, interval_sell_volume,
                    interval_total_volume, interval_net_flow,
                    interval_buy_count, interval_sell_count,
                    volume_basis, volume_source, volume_start_at, volume_end_at,
                    raw_reference_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_snapshot_id, elapsed_seconds) DO NOTHING
                """,
                (
                    snapshot.entry_snapshot_id,
                    snapshot.wallet_address,
                    snapshot.token_mint,
                    snapshot.observed_at.isoformat(),
                    snapshot.target_at.isoformat() if snapshot.target_at is not None else None,
                    (
                        snapshot.market_data_time.isoformat()
                        if snapshot.market_data_time is not None
                        else None
                    ),
                    snapshot.market_data_age_ms,
                    snapshot.elapsed_seconds,
                    str(snapshot.price) if snapshot.price is not None else None,
                    (
                        str(snapshot.market_cap)
                        if snapshot.market_cap is not None
                        else None
                    ),
                    (
                        str(snapshot.market_cap_sol)
                        if snapshot.market_cap_sol is not None
                        else None
                    ),
                    (
                        str(snapshot.liquidity)
                        if snapshot.liquidity is not None
                        else None
                    ),
                    (
                        snapshot.liquidity_unit
                        if snapshot.liquidity_unit is not None
                        else None
                    ),
                    (
                        str(snapshot.liquidity_sol)
                        if snapshot.liquidity_sol is not None
                        else None
                    ),
                    str(snapshot.price_sol) if snapshot.price_sol is not None else None,
                    (
                        int(snapshot.bonding_curve_complete)
                        if snapshot.bonding_curve_complete is not None
                        else None
                    ),
                    snapshot.virtual_sol_reserves,
                    snapshot.virtual_token_reserves,
                    snapshot.source,
                    str(snapshot.buy_volume) if snapshot.buy_volume is not None else None,
                    str(snapshot.sell_volume) if snapshot.sell_volume is not None else None,
                    str(snapshot.total_volume) if snapshot.total_volume is not None else None,
                    str(snapshot.net_flow) if snapshot.net_flow is not None else None,
                    snapshot.buy_count,
                    snapshot.sell_count,
                    (
                        str(snapshot.interval_buy_volume)
                        if snapshot.interval_buy_volume is not None
                        else None
                    ),
                    (
                        str(snapshot.interval_sell_volume)
                        if snapshot.interval_sell_volume is not None
                        else None
                    ),
                    (
                        str(snapshot.interval_total_volume)
                        if snapshot.interval_total_volume is not None
                        else None
                    ),
                    (
                        str(snapshot.interval_net_flow)
                        if snapshot.interval_net_flow is not None
                        else None
                    ),
                    snapshot.interval_buy_count,
                    snapshot.interval_sell_count,
                    snapshot.volume_basis,
                    snapshot.volume_source,
                    (
                        snapshot.volume_start_at.isoformat()
                        if snapshot.volume_start_at is not None
                        else None
                    ),
                    (
                        snapshot.volume_end_at.isoformat()
                        if snapshot.volume_end_at is not None
                        else None
                    ),
                    (
                        json.dumps(snapshot.raw_reference)
                        if snapshot.raw_reference is not None
                        else None
                    ),
                ),
            )
            return cursor.rowcount == 1

    def save_entry_snapshot(self, snapshot: EntrySnapshot) -> bool:
        """Persist an entry once without overwriting its historical facts."""
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO entry_snapshots (
                    entry_key, transaction_signature, wallet_address,
                    token_mint, slot,
                    transaction_time, observed_at, snapshot_created_at,
                    detection_latency_ms,
                    signature_received_at, retrieval_started_at,
                    retrieval_completed_at, parsed_at, detected_at,
                    sol_spent, token_amount,
                    token_decimals, token_price_sol_at_entry,
                    gross_sol_spent, fee_sol, tx_fee_sol,
                    token_price_sol_at_entry_gross,
                    market_cap_sol_at_entry, liquidity_sol_at_entry,
                    token_price_at_entry, market_cap_at_entry,
                    liquidity_at_entry, source, raw_reference_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_key) DO NOTHING
                """,
                (
                    snapshot.entry_key,
                    snapshot.transaction_signature,
                    snapshot.wallet_address,
                    snapshot.token_mint,
                    snapshot.slot,
                    (
                        snapshot.transaction_time.isoformat()
                        if snapshot.transaction_time
                        else None
                    ),
                    snapshot.observed_at.isoformat(),
                    snapshot.snapshot_created_at.isoformat(),
                    snapshot.detection_latency_ms,
                    (
                        snapshot.signature_received_at.isoformat()
                        if snapshot.signature_received_at is not None
                        else None
                    ),
                    (
                        snapshot.retrieval_started_at.isoformat()
                        if snapshot.retrieval_started_at is not None
                        else None
                    ),
                    (
                        snapshot.retrieval_completed_at.isoformat()
                        if snapshot.retrieval_completed_at is not None
                        else None
                    ),
                    (
                        snapshot.parsed_at.isoformat()
                        if snapshot.parsed_at is not None
                        else None
                    ),
                    (
                        snapshot.detected_at.isoformat()
                        if snapshot.detected_at is not None
                        else None
                    ),
                    str(snapshot.sol_spent),
                    str(snapshot.token_amount),
                    snapshot.token_decimals,
                    (
                        str(snapshot.token_price_sol_at_entry)
                        if snapshot.token_price_sol_at_entry is not None
                        else None
                    ),
                    (
                        str(snapshot.gross_sol_spent)
                        if snapshot.gross_sol_spent is not None
                        else None
                    ),
                    str(snapshot.fee_sol) if snapshot.fee_sol is not None else None,
                    (
                        str(snapshot.tx_fee_sol)
                        if snapshot.tx_fee_sol is not None
                        else None
                    ),
                    (
                        str(snapshot.token_price_sol_at_entry_gross)
                        if snapshot.token_price_sol_at_entry_gross is not None
                        else None
                    ),
                    (
                        str(snapshot.market_cap_sol_at_entry)
                        if snapshot.market_cap_sol_at_entry is not None
                        else None
                    ),
                    (
                        str(snapshot.liquidity_sol_at_entry)
                        if snapshot.liquidity_sol_at_entry is not None
                        else None
                    ),
                    (
                        str(snapshot.token_price_at_entry)
                        if snapshot.token_price_at_entry is not None
                        else None
                    ),
                    (
                        str(snapshot.market_cap_at_entry)
                        if snapshot.market_cap_at_entry is not None
                        else None
                    ),
                    (
                        str(snapshot.liquidity_at_entry)
                        if snapshot.liquidity_at_entry is not None
                        else None
                    ),
                    snapshot.source,
                    (
                        json.dumps(snapshot.raw_reference)
                        if snapshot.raw_reference is not None
                        else None
                    ),
                ),
            )
            return cursor.rowcount == 1

    def save_raw_transaction(
        self,
        signature: str,
        transaction: dict,
        *,
        parser_version: str | None = None,
    ) -> bool:
        """Persist raw RPC evidence once, keyed by transaction signature."""
        fetched_at = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO raw_transactions (
                    signature, slot, block_time, fetched_at,
                    parser_version, transaction_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(signature) DO NOTHING
                """,
                (
                    signature,
                    transaction.get("slot"),
                    transaction.get("blockTime"),
                    fetched_at,
                    parser_version,
                    json.dumps(transaction),
                ),
            )
            return cursor.rowcount == 1

    @staticmethod
    def _raw_transaction_from_row(row) -> RawTransaction | None:
        try:
            transaction = json.loads(row["transaction_json"])
        except (TypeError, ValueError):
            return None
        fetched_at = _datetime_value(row["fetched_at"])
        if fetched_at is None:
            return None
        return RawTransaction(
            signature=row["signature"],
            slot=row["slot"],
            block_time=row["block_time"],
            fetched_at=fetched_at,
            transaction=transaction,
            parser_version=row["parser_version"],
        )

    def get_raw_transaction(self, signature: str) -> RawTransaction | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM raw_transactions WHERE signature = ?",
                (signature,),
            ).fetchone()
        return self._raw_transaction_from_row(row) if row is not None else None

    def get_raw_transactions(
        self, *, since: int | None = None, limit: int | None = None
    ) -> list[RawTransaction]:
        query = "SELECT * FROM raw_transactions"
        parameters: list[object] = []
        if since is not None:
            query += " WHERE block_time >= ?"
            parameters.append(since)
        query += " ORDER BY COALESCE(block_time, 0), COALESCE(slot, 0), signature"
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)

        with self._connection() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()

        transactions: list[RawTransaction] = []
        for row in rows:
            raw = self._raw_transaction_from_row(row)
            if raw is not None:
                transactions.append(raw)
        return transactions

    def count_raw_transactions(self) -> int:
        with self._connection() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM raw_transactions"
            ).fetchone()[0]

    @staticmethod
    def _trade_from_row(row) -> Trade:
        try:
            latency_ms = json.loads(row["latency_json"])
        except (TypeError, ValueError):
            latency_ms = {}
        return Trade(
            signature=row["signature"],
            timestamp=row["timestamp"],
            wallet=row["wallet"],
            side=row["side"],
            mint=row["mint"],
            sol_amount=_decimal_value(row["sol_amount"]) or Decimal(0),
            token_amount=_decimal_value(row["token_amount"]) or Decimal(0),
            program=row["program"],
            latency_ms=latency_ms,
            token_decimals=row["token_decimals"],
            gross_sol=_decimal_value(row["gross_sol"]),
            fee_sol=_decimal_value(row["fee_sol"]),
            net_sol=_decimal_value(row["net_sol"]),
            tx_fee_sol=_decimal_value(row["tx_fee_sol"]),
        )

    def get_trade(self, signature: str, wallet: str) -> Trade | None:
        """Return one stored trade for a wallet, or None when absent."""
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT signature, timestamp, wallet, side, mint, sol_amount,
                       token_amount, program, latency_json, token_decimals,
                       gross_sol, fee_sol, net_sol, tx_fee_sol
                FROM trades
                WHERE signature = ? AND wallet = ?
                LIMIT 1
                """,
                (signature, wallet),
            ).fetchone()
        if row is None:
            return None
        return self._trade_from_row(row)

    def get_trades(self, wallet: str | None = None) -> list[Trade]:
        """Return trades ordered by time, optionally filtered to one wallet."""
        query = """
            SELECT signature, timestamp, wallet, side, mint, sol_amount,
                   token_amount, program, latency_json, token_decimals,
                   gross_sol, fee_sol, net_sol, tx_fee_sol
            FROM trades
        """
        parameters: tuple[str, ...] = ()
        if wallet is not None:
            query += " WHERE wallet = ?"
            parameters = (wallet,)
        query += " ORDER BY timestamp, signature"

        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._trade_from_row(row) for row in rows]

    def get_entry_snapshots(
        self, wallet: str | None = None
    ) -> list[EntrySnapshot]:
        """Return buy entry snapshots ordered by transaction time."""
        query = """
            SELECT transaction_signature, wallet_address, token_mint, slot,
                   transaction_time, observed_at, snapshot_created_at,
                   detection_latency_ms,
                   signature_received_at, retrieval_started_at,
                   retrieval_completed_at, parsed_at, detected_at,
                   sol_spent, token_amount,
                   token_decimals, token_price_sol_at_entry,
                   gross_sol_spent, fee_sol, tx_fee_sol,
                   token_price_sol_at_entry_gross,
                   market_cap_sol_at_entry, liquidity_sol_at_entry,
                   token_price_at_entry, market_cap_at_entry,
                   liquidity_at_entry, source, raw_reference_json
            FROM entry_snapshots
        """
        parameters: tuple[str, ...] = ()
        if wallet is not None:
            query += " WHERE wallet_address = ?"
            parameters = (wallet,)
        query += " ORDER BY transaction_time, transaction_signature, wallet_address"

        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()

        entries: list[EntrySnapshot] = []
        for row in rows:
            try:
                raw_reference = (
                    json.loads(row["raw_reference_json"])
                    if row["raw_reference_json"]
                    else None
                )
            except (TypeError, ValueError):
                raw_reference = None
            entries.append(
                EntrySnapshot(
                    wallet_address=row["wallet_address"],
                    token_mint=row["token_mint"],
                    transaction_signature=row["transaction_signature"],
                    slot=row["slot"],
                    transaction_time=_datetime_value(row["transaction_time"]),
                    observed_at=_datetime_value(row["observed_at"]),
                    snapshot_created_at=_datetime_value(
                        row["snapshot_created_at"]
                    ),
                    detection_latency_ms=row["detection_latency_ms"],
                    signature_received_at=_datetime_value(
                        row["signature_received_at"]
                    ),
                    retrieval_started_at=_datetime_value(
                        row["retrieval_started_at"]
                    ),
                    retrieval_completed_at=_datetime_value(
                        row["retrieval_completed_at"]
                    ),
                    parsed_at=_datetime_value(row["parsed_at"]),
                    detected_at=_datetime_value(row["detected_at"]),
                    sol_spent=_decimal_value(row["sol_spent"]) or Decimal(0),
                    token_amount=_decimal_value(row["token_amount"])
                    or Decimal(0),
                    token_decimals=row["token_decimals"],
                    token_price_sol_at_entry=_decimal_value(
                        row["token_price_sol_at_entry"]
                    ),
                    gross_sol_spent=_decimal_value(row["gross_sol_spent"]),
                    fee_sol=_decimal_value(row["fee_sol"]),
                    tx_fee_sol=_decimal_value(row["tx_fee_sol"]),
                    token_price_sol_at_entry_gross=_decimal_value(
                        row["token_price_sol_at_entry_gross"]
                    ),
                    market_cap_sol_at_entry=_decimal_value(
                        row["market_cap_sol_at_entry"]
                    ),
                    liquidity_sol_at_entry=_decimal_value(
                        row["liquidity_sol_at_entry"]
                    ),
                    token_price_at_entry=_decimal_value(
                        row["token_price_at_entry"]
                    ),
                    market_cap_at_entry=_decimal_value(
                        row["market_cap_at_entry"]
                    ),
                    liquidity_at_entry=_decimal_value(
                        row["liquidity_at_entry"]
                    ),
                    source=row["source"],
                    raw_reference=raw_reference,
                )
            )
        return entries

    def get_observation_snapshots(
        self,
        wallet: str | None = None,
        entry_snapshot_id: str | None = None,
    ) -> list[ObservationSnapshot]:
        """Return checkpoint snapshots ordered by entry and elapsed time."""
        query = """
            SELECT entry_snapshot_id, wallet_address, token_mint, observed_at,
                   target_at, market_data_time, market_data_age_ms,
                   elapsed_seconds, price, market_cap,
                   market_cap_sol, liquidity, liquidity_unit, liquidity_sol,
                   price_sol, buy_volume, sell_volume, total_volume, net_flow,
                   buy_count, sell_count,
                   interval_buy_volume, interval_sell_volume,
                   interval_total_volume, interval_net_flow,
                   interval_buy_count, interval_sell_count,
                   volume_basis, volume_source, volume_start_at, volume_end_at,
                   bonding_curve_complete,
                   virtual_sol_reserves, virtual_token_reserves, source,
                   raw_reference_json
            FROM observation_snapshots
        """
        clauses: list[str] = []
        parameters: list[str] = []
        if wallet is not None:
            clauses.append("wallet_address = ?")
            parameters.append(wallet)
        if entry_snapshot_id is not None:
            clauses.append("entry_snapshot_id = ?")
            parameters.append(entry_snapshot_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY entry_snapshot_id, elapsed_seconds"

        with self._connection() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()

        snapshots: list[ObservationSnapshot] = []
        for row in rows:
            try:
                raw_reference = (
                    json.loads(row["raw_reference_json"])
                    if row["raw_reference_json"]
                    else None
                )
            except (TypeError, ValueError):
                raw_reference = None
            bonding_curve_complete = row["bonding_curve_complete"]
            snapshots.append(
                ObservationSnapshot(
                    entry_snapshot_id=row["entry_snapshot_id"],
                    wallet_address=row["wallet_address"],
                    token_mint=row["token_mint"],
                    observed_at=_datetime_value(row["observed_at"]),
                    target_at=_datetime_value(row["target_at"]),
                    market_data_time=_datetime_value(row["market_data_time"]),
                    market_data_age_ms=row["market_data_age_ms"],
                    elapsed_seconds=row["elapsed_seconds"],
                    price=_decimal_value(row["price"]),
                    market_cap=_decimal_value(row["market_cap"]),
                    market_cap_sol=_decimal_value(row["market_cap_sol"]),
                    liquidity=_decimal_value(row["liquidity"]),
                    liquidity_unit=row["liquidity_unit"],
                    liquidity_sol=_decimal_value(row["liquidity_sol"]),
                    price_sol=_decimal_value(row["price_sol"]),
                    buy_volume=_decimal_value(row["buy_volume"]),
                    sell_volume=_decimal_value(row["sell_volume"]),
                    total_volume=_decimal_value(row["total_volume"]),
                    net_flow=_decimal_value(row["net_flow"]),
                    buy_count=row["buy_count"],
                    sell_count=row["sell_count"],
                    interval_buy_volume=_decimal_value(
                        row["interval_buy_volume"]
                    ),
                    interval_sell_volume=_decimal_value(
                        row["interval_sell_volume"]
                    ),
                    interval_total_volume=_decimal_value(
                        row["interval_total_volume"]
                    ),
                    interval_net_flow=_decimal_value(
                        row["interval_net_flow"]
                    ),
                    interval_buy_count=row["interval_buy_count"],
                    interval_sell_count=row["interval_sell_count"],
                    volume_basis=row["volume_basis"],
                    volume_source=row["volume_source"],
                    volume_start_at=_datetime_value(row["volume_start_at"]),
                    volume_end_at=_datetime_value(row["volume_end_at"]),
                    bonding_curve_complete=(
                        bool(bonding_curve_complete)
                        if bonding_curve_complete is not None
                        else None
                    ),
                    virtual_sol_reserves=row["virtual_sol_reserves"],
                    virtual_token_reserves=row["virtual_token_reserves"],
                    source=row["source"] or "unknown",
                    raw_reference=raw_reference,
                )
            )
        return snapshots

    def save_backfill_cycle(
        self,
        *,
        started_at: datetime,
        finished_at: datetime,
        mode: str,
        wallets_checked: int = 0,
        signatures_scheduled: int = 0,
        signatures_seen: int = 0,
        signatures_blocked: int = 0,
        signatures_invalid: int = 0,
        deferred_queue_full: bool = False,
        cooldown_stopped: bool = False,
        next_index: int | None = None,
        status: str = "ok",
        error: str | None = None,
    ) -> None:
        """Persist one bounded backfill cycle for dashboard diagnostics."""
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO backfill_cycles (
                    started_at, finished_at, mode, wallets_checked,
                    signatures_scheduled, signatures_seen,
                    signatures_blocked, signatures_invalid,
                    deferred_queue_full, cooldown_stopped,
                    next_index, status, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    started_at.isoformat(),
                    finished_at.isoformat(),
                    mode,
                    int(wallets_checked),
                    int(signatures_scheduled),
                    int(signatures_seen),
                    int(signatures_blocked),
                    int(signatures_invalid),
                    int(bool(deferred_queue_full)),
                    int(bool(cooldown_stopped)),
                    next_index,
                    status,
                    error,
                ),
            )
            connection.execute(
                """
                DELETE FROM backfill_cycles
                WHERE id <= (
                    SELECT id FROM backfill_cycles
                    ORDER BY id DESC
                    LIMIT 1 OFFSET 500
                )
                """
            )

    def get_backfill_cycles(self, *, limit: int = 30) -> list[dict]:
        """Return recent backfill cycles newest first without wallet addresses."""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT id, started_at, finished_at, mode, wallets_checked,
                       signatures_scheduled, signatures_seen,
                       signatures_blocked, signatures_invalid,
                       deferred_queue_full, cooldown_stopped,
                       next_index, status, error
                FROM backfill_cycles
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        cycles: list[dict] = []
        for row in rows:
            cycles.append(
                {
                    "id": row["id"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "mode": row["mode"],
                    "wallets_checked": row["wallets_checked"],
                    "signatures_scheduled": row["signatures_scheduled"],
                    "signatures_seen": row["signatures_seen"],
                    "signatures_blocked": row["signatures_blocked"],
                    "signatures_invalid": row["signatures_invalid"],
                    "deferred_queue_full": bool(row["deferred_queue_full"]),
                    "cooldown_stopped": bool(row["cooldown_stopped"]),
                    "next_index": row["next_index"],
                    "status": row["status"],
                    "error": row["error"],
                }
            )
        return cycles

    def get_observation_durations(
        self, wallet: str | None = None
    ) -> dict[str, int]:
        """Return planned observation window seconds keyed by entry signature."""
        query = """
            SELECT o.entry_key, o.started_at, o.ends_at
            FROM observations o
            JOIN entry_snapshots e
              ON e.entry_key = o.entry_key
            WHERE o.status NOT LIKE 'skipped:%'
        """
        parameters: tuple[str, ...] = ()
        if wallet is not None:
            query += " AND e.wallet_address = ?"
            parameters = (wallet,)
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()

        durations: dict[str, int] = {}
        for row in rows:
            started = _datetime_value(row["started_at"])
            ends = _datetime_value(row["ends_at"])
            if started is None or ends is None:
                continue
            durations[row["entry_key"]] = round((ends - started).total_seconds())
        return durations

    def get_observation_intervals(
        self, wallet: str | None = None
    ) -> dict[str, tuple[int, ...]]:
        """Return stored planned checkpoint offsets keyed by entry_key."""
        query = """
            SELECT o.entry_key, o.intervals_json
            FROM observations o
            JOIN entry_snapshots e
              ON e.entry_key = o.entry_key
            WHERE o.intervals_json IS NOT NULL
        """
        parameters: tuple[str, ...] = ()
        if wallet is not None:
            query += " AND e.wallet_address = ?"
            parameters = (wallet,)
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()

        intervals: dict[str, tuple[int, ...]] = {}
        for row in rows:
            try:
                payload = json.loads(row["intervals_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, list) or not payload:
                continue
            values: list[int] = []
            valid = True
            for item in payload:
                if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                    valid = False
                    break
                values.append(item)
            if valid:
                intervals[row["entry_key"]] = tuple(sorted(set(values)))
        return intervals
