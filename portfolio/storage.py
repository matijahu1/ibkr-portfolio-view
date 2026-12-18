"""Atomic replacement of the current snapshot in a single SQLite transaction."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .domain import Instrument, OpenOrder, OpenOrders, Position, Snapshot

OPEN_ORDER_DECIMAL_FIELDS = ("total_quantity", "filled_quantity", "remaining_quantity")
OPEN_ORDER_PRICE_FIELDS = ("limit_price", "aux_price")


def _optional_text(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _optional_decimal(value: str | None) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _open_order_fields(row: sqlite3.Row) -> dict:
    fields = dict(row)
    for key in OPEN_ORDER_DECIMAL_FIELDS:
        fields[key] = Decimal(fields[key])
    for key in OPEN_ORDER_PRICE_FIELDS:
        fields[key] = _optional_decimal(fields[key])
    return fields


def _instrument_with_position_fields(row: sqlite3.Row) -> dict:
    """Convert an instrument row joined with optional position values."""
    instrument = dict(row)
    instrument["current_quantity"] = Decimal(instrument["current_quantity"] or "0")
    for field in ("strike", "multiplier"):
        instrument[field] = Decimal(instrument[field])
    for field in ("average_cost", "market_price", "market_value"):
        instrument[field] = _optional_decimal(instrument[field])
    return instrument


class SQLiteRepository:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS snapshot (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    account TEXT NOT NULL, fetched_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS positions (
                    contract_id INTEGER PRIMARY KEY,
                    quantity TEXT NOT NULL, average_cost TEXT NOT NULL,
                    market_price TEXT, market_value TEXT
                );
                CREATE TABLE IF NOT EXISTS instruments (
                    contract_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL, symbol TEXT NOT NULL,
                    security_type TEXT NOT NULL, currency TEXT NOT NULL,
                    isin TEXT,
                    underlying_contract_id INTEGER,
                    expiry TEXT NOT NULL, right TEXT NOT NULL,
                    strike TEXT NOT NULL, multiplier TEXT NOT NULL,
                    last_updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS instrument_assessments (
                    contract_id INTEGER PRIMARY KEY
                        REFERENCES instruments(contract_id),
                    my_assessment_and_forecast TEXT,
                    most_reliable_metric TEXT CHECK (
                        most_reliable_metric IN (
                            'reported_earnings',
                            'adjusted_earnings',
                            'operating_cash_flow'
                        )
                    ),
                    my_kxv_reported_earnings_buy TEXT,
                    my_kxv_adjusted_earnings_buy TEXT,
                    my_kxv_operating_cash_flow_buy TEXT,
                    my_kxv_reported_earnings_sell TEXT,
                    my_kxv_adjusted_earnings_sell TEXT,
                    my_kxv_operating_cash_flow_sell TEXT,
                    current_net_margin TEXT,
                    next_net_margin TEXT,
                    remarks TEXT,
                    update_timestamp TEXT,
                    stability_earnings TEXT,
                    stability_reported_earnings TEXT,
                    stability_adjusted_earnings TEXT,
                    stability_operating_cash_flow TEXT,
                    earnings_date TEXT
                );
                CREATE TABLE IF NOT EXISTS open_orders_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    fetched_at TEXT NOT NULL,
                    skipped_combo_orders INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS open_orders (
                    perm_id INTEGER PRIMARY KEY,
                    order_id INTEGER NOT NULL,
                    contract_id INTEGER NOT NULL
                        REFERENCES instruments(contract_id),
                    action TEXT NOT NULL,
                    total_quantity TEXT NOT NULL,
                    filled_quantity TEXT NOT NULL,
                    remaining_quantity TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    limit_price TEXT, aux_price TEXT,
                    time_in_force TEXT NOT NULL,
                    good_till_date TEXT NOT NULL,
                    status TEXT NOT NULL
                );
            """)
            assessment_columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(instrument_assessments)"
                )
            }
            instrument_columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(instruments)"
                )
            }
            if "isin" not in instrument_columns:
                connection.execute("ALTER TABLE instruments ADD COLUMN isin TEXT")
            if "underlying_contract_id" not in instrument_columns:
                connection.execute(
                    "ALTER TABLE instruments ADD COLUMN underlying_contract_id INTEGER"
                )
            connection.execute("""
                CREATE INDEX IF NOT EXISTS instruments_underlying_contract_id
                ON instruments (underlying_contract_id)
            """)
            kxv_column_renames = {
                "kxv_reported_earnings": "my_kxv_reported_earnings_buy",
                "kxv_adjusted_earnings": "my_kxv_adjusted_earnings_buy",
                "kxv_operating_cash_flow": "my_kxv_operating_cash_flow_buy",
            }
            for old_column, new_column in kxv_column_renames.items():
                if old_column in assessment_columns and new_column not in assessment_columns:
                    connection.execute(
                        f"ALTER TABLE instrument_assessments "
                        f"RENAME COLUMN {old_column} TO {new_column}"
                    )
                    assessment_columns.remove(old_column)
                    assessment_columns.add(new_column)
                elif old_column in assessment_columns and new_column in assessment_columns:
                    connection.execute(
                        f"UPDATE instrument_assessments SET {new_column} = "
                        f"COALESCE({new_column}, {old_column})"
                    )
            for column in (
                "update_timestamp",
                "stability_earnings",
                "stability_reported_earnings",
                "stability_adjusted_earnings",
                "stability_operating_cash_flow",
                "earnings_date",
                "my_kxv_reported_earnings_sell",
                "my_kxv_adjusted_earnings_sell",
                "my_kxv_operating_cash_flow_sell",
                "current_net_margin",
                "next_net_margin",
            ):
                if column not in assessment_columns:
                    connection.execute(
                        f"ALTER TABLE instrument_assessments ADD COLUMN {column} TEXT"
                    )
            position_columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(positions)"
                )
            }
            redundant_position_columns = {
                "name", "symbol", "security_type", "currency",
                "expiry", "right", "strike", "multiplier",
            }
            if redundant_position_columns.issubset(position_columns):
                connection.execute("""
                    INSERT OR IGNORE INTO instruments (
                        contract_id, name, symbol, security_type, currency,
                        expiry, right, strike, multiplier, last_updated_at
                    )
                    SELECT positions.contract_id, positions.name, positions.symbol,
                           positions.security_type, positions.currency, positions.expiry,
                           positions.right, positions.strike, positions.multiplier,
                           COALESCE(snapshot.fetched_at, '')
                    FROM positions
                    LEFT JOIN snapshot ON snapshot.id = 1
                """)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS positions_migrated (
                        contract_id INTEGER PRIMARY KEY,
                        quantity TEXT NOT NULL, average_cost TEXT NOT NULL,
                        market_price TEXT, market_value TEXT
                    )
                """)
                connection.execute("DELETE FROM positions_migrated")
                connection.execute("""
                    INSERT INTO positions_migrated (
                        contract_id, quantity, average_cost, market_price, market_value
                    )
                    SELECT contract_id, quantity, average_cost,
                           market_price, market_value
                    FROM positions
                """)
                connection.execute("DROP TABLE positions")
                connection.execute(
                    "ALTER TABLE positions_migrated RENAME TO positions"
                )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def replace(self, snapshot: Snapshot) -> None:
        """Replace positions, and open orders if retrieved, in one transaction."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute("SELECT account FROM snapshot").fetchone()
            if previous and previous["account"] != snapshot.account:
                raise ValueError("The account differs from the saved account.")
            self._upsert_instruments(connection, snapshot)
            self._replace_positions(connection, snapshot.positions)
            if snapshot.open_orders is not None:
                self._replace_open_orders(connection, snapshot.open_orders)
            self._remove_closed_options(connection)
            connection.execute("INSERT OR REPLACE INTO snapshot VALUES (1, ?, ?)",
                               (snapshot.account, snapshot.fetched_at))

    @staticmethod
    def _upsert_instruments(connection, snapshot: Snapshot) -> None:
        for instrument in snapshot.instruments:
            connection.execute("""
                INSERT INTO instruments (
                    contract_id, name, symbol, security_type, currency,
                    isin, underlying_contract_id, expiry, right, strike,
                    multiplier, last_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(contract_id) DO UPDATE SET
                    name = excluded.name,
                    symbol = excluded.symbol,
                    security_type = excluded.security_type,
                    currency = excluded.currency,
                    isin = COALESCE(excluded.isin, instruments.isin),
                    underlying_contract_id = COALESCE(
                        excluded.underlying_contract_id,
                        instruments.underlying_contract_id
                    ),
                    expiry = excluded.expiry,
                    right = excluded.right,
                    strike = excluded.strike,
                    multiplier = excluded.multiplier,
                    last_updated_at = excluded.last_updated_at
            """, (
                instrument.contract_id, instrument.name, instrument.symbol,
                instrument.security_type, instrument.currency, instrument.isin,
                instrument.underlying_contract_id, instrument.expiry,
                instrument.right, str(instrument.strike),
                str(instrument.multiplier), snapshot.fetched_at,
            ))

    @staticmethod
    def _replace_positions(connection, positions: tuple[Position, ...]) -> None:
        connection.execute("DELETE FROM positions")
        for position in positions:
            connection.execute("""
                INSERT INTO positions (
                    contract_id, quantity, average_cost,
                    market_price, market_value
                ) VALUES (?, ?, ?, ?, ?)
            """, (
                position.contract_id,
                str(position.quantity),
                str(position.average_cost),
                _optional_text(position.market_price),
                _optional_text(position.market_value),
            ))

    @staticmethod
    def _replace_open_orders(connection, open_orders: OpenOrders) -> None:
        connection.execute("DELETE FROM open_orders")
        for order in open_orders.orders:
            connection.execute("""
                INSERT INTO open_orders (
                    perm_id, order_id, contract_id, action,
                    total_quantity, filled_quantity, remaining_quantity,
                    order_type, limit_price, aux_price,
                    time_in_force, good_till_date, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                order.perm_id, order.order_id, order.contract_id, order.action,
                str(order.total_quantity), str(order.filled_quantity),
                str(order.remaining_quantity), order.order_type,
                _optional_text(order.limit_price), _optional_text(order.aux_price),
                order.time_in_force, order.good_till_date, order.status,
            ))
        connection.execute(
            "INSERT OR REPLACE INTO open_orders_state VALUES (1, ?, ?)",
            (open_orders.fetched_at, open_orders.skipped_combo_orders),
        )

    @staticmethod
    def _remove_closed_options(connection) -> None:
        rows = connection.execute("""
            SELECT instruments.contract_id, positions.quantity
            FROM instruments
            LEFT JOIN positions USING (contract_id)
            WHERE instruments.security_type = 'OPT'
              AND NOT EXISTS (
                  SELECT 1 FROM open_orders
                  WHERE open_orders.contract_id = instruments.contract_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM instrument_assessments
                  WHERE instrument_assessments.contract_id =
                        instruments.contract_id
              )
        """)
        closed_option_ids = [
            row["contract_id"]
            for row in rows
            if row["quantity"] is None or Decimal(row["quantity"]) == 0
        ]
        for contract_id in closed_option_ids:
            connection.execute(
                "DELETE FROM positions WHERE contract_id = ?", (contract_id,)
            )
            connection.execute(
                "DELETE FROM instruments WHERE contract_id = ?", (contract_id,)
            )

    def load(self) -> Snapshot | None:
        with self._connect() as connection:
            connection.execute("BEGIN")
            metadata = connection.execute("SELECT * FROM snapshot").fetchone()
            if metadata is None:
                return None
            positions = []
            for row in connection.execute("""
                SELECT positions.contract_id, positions.quantity,
                       positions.average_cost, positions.market_price,
                       positions.market_value
                FROM positions
                JOIN instruments USING (contract_id)
            """):
                fields = dict(row)
                for key in ("quantity", "average_cost", "market_price", "market_value"):
                    fields[key] = Decimal(fields[key]) if fields[key] is not None else None
                positions.append(Position(**fields))
            instruments = []
            for row in connection.execute("""
                SELECT * FROM instruments
                ORDER BY lower(name), symbol, expiry, right, strike
            """):
                fields = dict(row)
                fields.pop("last_updated_at")
                fields["strike"] = Decimal(fields["strike"])
                fields["multiplier"] = Decimal(fields["multiplier"])
                instruments.append(Instrument(**fields))
            positions.sort(key=lambda p: next(
                (
                    (instrument.name.casefold(), instrument.symbol,
                     instrument.expiry, instrument.right, instrument.strike)
                    for instrument in instruments
                    if instrument.contract_id == p.contract_id
                ),
                ("", "", "", "", Decimal(0)),
            ))
            return Snapshot(
                metadata["account"],
                metadata["fetched_at"],
                tuple(positions),
                tuple(instruments),
                self._load_open_orders(connection),
            )

    @staticmethod
    def _load_open_orders(connection) -> OpenOrders | None:
        state = connection.execute("SELECT * FROM open_orders_state").fetchone()
        if state is None:
            return None
        orders = tuple(
            OpenOrder(**_open_order_fields(row))
            for row in connection.execute("SELECT * FROM open_orders ORDER BY perm_id")
        )
        return OpenOrders(state["fetched_at"], orders, state["skipped_combo_orders"])

    def list_open_orders(self) -> list[dict]:
        return self._query_open_orders("""
            ORDER BY lower(instruments.name), instruments.symbol,
                     instruments.expiry, instruments.right, instruments.strike,
                     open_orders.action, open_orders.perm_id
        """)

    def list_open_orders_for_underlying(self, contract_id: int) -> list[dict]:
        """Open orders on the instrument itself and on options it underlies."""
        return self._query_open_orders("""
            WHERE instruments.contract_id = :contract_id
               OR instruments.underlying_contract_id = :contract_id
            ORDER BY instruments.contract_id != :contract_id,
                     instruments.expiry, instruments.right,
                     CAST(instruments.strike AS REAL),
                     open_orders.action, open_orders.perm_id
        """, {"contract_id": contract_id})

    def _query_open_orders(self, filter_and_order: str,
                           parameters: dict | None = None) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT open_orders.*, instruments.name, instruments.symbol,
                       instruments.security_type, instruments.currency,
                       instruments.expiry, instruments.right,
                       instruments.strike, instruments.multiplier
                FROM open_orders
                JOIN instruments USING (contract_id)
            """ + filter_and_order, parameters or {})
            orders = []
            for row in rows:
                order = _open_order_fields(row)
                order["strike"] = Decimal(order["strike"])
                order["multiplier"] = Decimal(order["multiplier"])
                orders.append(order)
            return orders

    def list_option_positions(self, underlying_contract_id: int) -> list[dict]:
        """Current option positions whose underlying is the given instrument."""
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT instruments.*,
                       positions.quantity AS current_quantity,
                       positions.average_cost,
                       positions.market_price,
                       positions.market_value
                FROM positions
                JOIN instruments USING (contract_id)
                WHERE instruments.underlying_contract_id = ?
                  AND instruments.security_type = 'OPT'
                ORDER BY instruments.expiry, instruments.right,
                         CAST(instruments.strike AS REAL), instruments.contract_id
            """, (underlying_contract_id,))
            return [_instrument_with_position_fields(row) for row in rows]

    def list_instruments(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT instruments.*,
                       positions.quantity AS current_quantity,
                       positions.average_cost,
                       positions.market_price,
                       positions.market_value
                FROM instruments
                LEFT JOIN positions USING (contract_id)
                ORDER BY lower(instruments.name), instruments.symbol,
                         instruments.expiry, instruments.right, instruments.strike
            """)
            return [_instrument_with_position_fields(row) for row in rows]

    def list_stock_positions_for_export(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT positions.quantity, instruments.currency, instruments.name,
                       instruments.symbol, instruments.isin
                FROM positions
                JOIN instruments USING (contract_id)
                WHERE instruments.security_type = 'STK'
                ORDER BY lower(instruments.name), instruments.symbol
            """)
            return [dict(row) for row in rows]

    def list_option_underlyings_for_export(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT 1 AS quantity, stocks.currency, stocks.name,
                       stocks.symbol, stocks.isin
                FROM instruments AS stocks
                WHERE stocks.security_type = 'STK'
                  AND EXISTS (
                      SELECT 1
                      FROM positions
                      JOIN instruments AS options USING (contract_id)
                      WHERE options.security_type = 'OPT'
                        AND options.underlying_contract_id = stocks.contract_id
                        AND CAST(positions.quantity AS NUMERIC) != 0
                  )
                ORDER BY lower(stocks.name), stocks.symbol
            """)
            return [dict(row) for row in rows]

    def list_stock_contract_ids(self) -> frozenset[int]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT contract_id
                FROM instruments
                WHERE security_type = 'STK'
            """)
            return frozenset(row["contract_id"] for row in rows)

    def load_instrument(self, contract_id: int) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("""
                SELECT instruments.*, COALESCE(positions.quantity, '0') AS current_quantity,
                       positions.average_cost, positions.market_price, positions.market_value,
                       instrument_assessments.my_assessment_and_forecast,
                       instrument_assessments.most_reliable_metric,
                       instrument_assessments.my_kxv_reported_earnings_buy,
                       instrument_assessments.my_kxv_adjusted_earnings_buy,
                       instrument_assessments.my_kxv_operating_cash_flow_buy,
                       instrument_assessments.my_kxv_reported_earnings_sell,
                       instrument_assessments.my_kxv_adjusted_earnings_sell,
                       instrument_assessments.my_kxv_operating_cash_flow_sell,
                       instrument_assessments.current_net_margin,
                       instrument_assessments.next_net_margin,
                       instrument_assessments.stability_earnings,
                       instrument_assessments.stability_reported_earnings,
                       instrument_assessments.stability_adjusted_earnings,
                       instrument_assessments.stability_operating_cash_flow,
                       instrument_assessments.earnings_date,
                       instrument_assessments.remarks,
                       instrument_assessments.update_timestamp
                FROM instruments
                LEFT JOIN positions USING (contract_id)
                LEFT JOIN instrument_assessments USING (contract_id)
                WHERE instruments.contract_id = ?
            """, (contract_id,)).fetchone()
            if row is None:
                return None
            instrument = dict(row)
            instrument["current_quantity"] = Decimal(instrument["current_quantity"])
            for field in ("average_cost", "market_price", "market_value"):
                instrument[field] = (
                    Decimal(instrument[field]) if instrument[field] is not None else None
                )
            instrument["strike"] = Decimal(instrument["strike"])
            instrument["multiplier"] = Decimal(instrument["multiplier"])
            return instrument

    def save_instrument_assessment(
        self,
        contract_id: int,
        *,
        my_assessment_and_forecast: str,
        most_reliable_metric: str | None,
        my_kxv_reported_earnings_buy: str | None,
        my_kxv_adjusted_earnings_buy: str | None,
        my_kxv_operating_cash_flow_buy: str | None,
        my_kxv_reported_earnings_sell: str | None,
        my_kxv_adjusted_earnings_sell: str | None,
        my_kxv_operating_cash_flow_sell: str | None,
        current_net_margin: str | None,
        next_net_margin: str | None,
        stability_earnings: str | None,
        stability_reported_earnings: str | None,
        stability_adjusted_earnings: str | None,
        stability_operating_cash_flow: str | None,
        earnings_date: str | None,
        remarks: str,
    ) -> None:
        updated_at = datetime.now(UTC).isoformat()
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO instrument_assessments (
                    contract_id, my_assessment_and_forecast, most_reliable_metric,
                    my_kxv_reported_earnings_buy, my_kxv_adjusted_earnings_buy,
                    my_kxv_operating_cash_flow_buy, my_kxv_reported_earnings_sell,
                    my_kxv_adjusted_earnings_sell, my_kxv_operating_cash_flow_sell,
                    current_net_margin, next_net_margin, remarks, update_timestamp,
                    stability_earnings, stability_reported_earnings,
                    stability_adjusted_earnings, stability_operating_cash_flow,
                    earnings_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(contract_id) DO UPDATE SET
                    my_assessment_and_forecast = excluded.my_assessment_and_forecast,
                    most_reliable_metric = excluded.most_reliable_metric,
                    my_kxv_reported_earnings_buy = excluded.my_kxv_reported_earnings_buy,
                    my_kxv_adjusted_earnings_buy = excluded.my_kxv_adjusted_earnings_buy,
                    my_kxv_operating_cash_flow_buy = excluded.my_kxv_operating_cash_flow_buy,
                    my_kxv_reported_earnings_sell = excluded.my_kxv_reported_earnings_sell,
                    my_kxv_adjusted_earnings_sell = excluded.my_kxv_adjusted_earnings_sell,
                    my_kxv_operating_cash_flow_sell = excluded.my_kxv_operating_cash_flow_sell,
                    current_net_margin = excluded.current_net_margin,
                    next_net_margin = excluded.next_net_margin,
                    remarks = excluded.remarks,
                    update_timestamp = excluded.update_timestamp,
                    stability_earnings = excluded.stability_earnings,
                    stability_reported_earnings = excluded.stability_reported_earnings,
                    stability_adjusted_earnings = excluded.stability_adjusted_earnings,
                    stability_operating_cash_flow = excluded.stability_operating_cash_flow,
                    earnings_date = excluded.earnings_date
            """, (
                contract_id, my_assessment_and_forecast, most_reliable_metric,
                my_kxv_reported_earnings_buy, my_kxv_adjusted_earnings_buy,
                my_kxv_operating_cash_flow_buy, my_kxv_reported_earnings_sell,
                my_kxv_adjusted_earnings_sell, my_kxv_operating_cash_flow_sell,
                current_net_margin, next_net_margin, remarks, updated_at,
                stability_earnings, stability_reported_earnings,
                stability_adjusted_earnings, stability_operating_cash_flow,
                earnings_date,
            ))
