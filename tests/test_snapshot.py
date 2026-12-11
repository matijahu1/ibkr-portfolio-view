import tempfile
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from portfolio.domain import Instrument, Position, Snapshot
from portfolio.storage import SQLiteRepository
from portfolio.service import RefreshService


def instrument(contract_id=1, name="Apple", symbol="AAPL", security_type="STK",
               currency="USD", isin=None):
    return Instrument(
        contract_id,
        name,
        symbol,
        security_type,
        currency,
        isin=isin,
    )


def position(contract_id=1, quantity="10"):
    return Position(contract_id, Decimal(quantity), Decimal("150"))


def snapshot(*positions, instruments=None):
    if instruments is None:
        instruments = tuple(
            instrument(
                contract_id=p.contract_id,
                name="Apple" if p.contract_id == 1 else f"Instrument {p.contract_id}",
                symbol="AAPL" if p.contract_id == 1 else f"I{p.contract_id}",
            )
            for p in positions
        )
    return Snapshot(
        "U123",
        datetime.now(timezone.utc).isoformat(),
        tuple(positions),
        tuple(instruments),
    )


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repository = SQLiteRepository(Path(self.directory.name) / "portfolio.sqlite3")

    def test_refresh_replaces_closed_positions_and_preserves_shorts(self):
        self.repository.replace(snapshot(position(), position(2)))
        updated = snapshot(position(2, "-3.5"))
        self.repository.replace(updated)
        self.repository.replace(updated)
        loaded = self.repository.load()
        self.assertEqual(
            [(p.contract_id, p.quantity) for p in loaded.positions],
            [(2, Decimal("-3.5"))],
        )

    def test_failed_fetch_preserves_previous_snapshot(self):
        previous = snapshot(position())
        self.repository.replace(previous)

        class BrokenSource:
            def fetch(self):
                raise ConnectionError("Disconnected")

        with self.assertRaises(ConnectionError):
            RefreshService(BrokenSource(), self.repository).refresh()
        self.assertEqual(self.repository.load(), previous)

    def test_duplicate_contract_rolls_back_entire_import(self):
        previous = snapshot(position())
        self.repository.replace(previous)
        with self.assertRaises(sqlite3.IntegrityError):
            self.repository.replace(snapshot(position(2), position(2)))
        self.assertEqual(self.repository.load(), previous)

    def test_positions_are_sorted_by_name(self):
        self.repository.replace(snapshot(
            position(), position(2),
            instruments=(
                instrument(name="Zurich"),
                instrument(2, name="apple", symbol="I2"),
            ),
        ))
        self.assertEqual(
            [i.name for i in self.repository.load().instruments],
            ["apple", "Zurich"],
        )

    def test_successful_empty_snapshot_clears_previous_positions(self):
        self.repository.replace(snapshot(position()))
        empty = snapshot()
        self.repository.replace(empty)
        loaded = self.repository.load()
        self.assertEqual(loaded.positions, empty.positions)
        self.assertEqual([i.contract_id for i in loaded.instruments], [1])

    def test_positions_table_contains_only_contract_and_valuation_fields(self):
        self.repository.replace(snapshot(position()))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(positions)")
            }

        self.assertEqual(
            columns,
            {
                "contract_id",
                "quantity",
                "average_cost",
                "market_price",
                "market_value",
            },
        )

    def test_instruments_are_updated_and_kept_after_positions_close(self):
        self.repository.replace(snapshot(position()))
        updated = snapshot(
            position(),
            instruments=(instrument(name="Apple Inc."),),
        )
        self.repository.replace(updated)
        self.repository.replace(snapshot())

        with closing(sqlite3.connect(self.repository.path)) as connection:
            instrument_row = connection.execute(
                "SELECT name, symbol, security_type, currency, last_updated_at "
                "FROM instruments WHERE contract_id = 1"
            ).fetchone()
        self.assertEqual(
            instrument_row,
            ("Apple Inc.", "AAPL", "STK", "USD", updated.fetched_at),
        )

    def test_isin_is_saved_to_instruments_and_missing_refresh_does_not_erase_it(self):
        with_isin = snapshot(
            position(),
            instruments=(instrument(isin="US0378331005"),),
        )
        self.repository.replace(with_isin)
        self.assertEqual(
            self.repository.load().instruments[0].isin,
            "US0378331005",
        )

        without_isin = snapshot(position())
        self.repository.replace(without_isin)

        with closing(sqlite3.connect(self.repository.path)) as connection:
            row = connection.execute(
                "SELECT isin FROM instruments WHERE contract_id = 1"
            ).fetchone()
        self.assertEqual(row, ("US0378331005",))

    def test_existing_instruments_table_is_migrated_with_isin_column(self):
        self.repository.replace(snapshot(position()))
        with closing(sqlite3.connect(self.repository.path)) as connection:
            connection.execute("DROP TABLE instruments")
            connection.execute("""
                CREATE TABLE instruments (
                    contract_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL, symbol TEXT NOT NULL,
                    security_type TEXT NOT NULL, currency TEXT NOT NULL,
                    expiry TEXT NOT NULL, right TEXT NOT NULL,
                    strike TEXT NOT NULL, multiplier TEXT NOT NULL,
                    last_updated_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT INTO instruments (
                    contract_id, name, symbol, security_type, currency,
                    expiry, right, strike, multiplier, last_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                1, "Apple", "AAPL", "STK", "USD",
                "", "", "0", "1", "2026-01-01T00:00:00+00:00",
            ))
            connection.commit()

        SQLiteRepository(self.repository.path)

        with closing(sqlite3.connect(self.repository.path)) as connection:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(instruments)")
            }
            instrument = connection.execute(
                "SELECT contract_id, isin FROM instruments WHERE contract_id = 1"
            ).fetchone()
        self.assertIn("isin", columns)
        self.assertEqual(instrument, (1, None))

    def test_existing_positions_are_backfilled_into_instruments(self):
        self.repository.replace(snapshot(position()))
        with closing(sqlite3.connect(self.repository.path)) as connection:
            connection.execute("DROP TABLE instruments")
            connection.execute("DROP TABLE positions")
            connection.execute("""
                CREATE TABLE positions (
                    contract_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL, symbol TEXT NOT NULL,
                    security_type TEXT NOT NULL, currency TEXT NOT NULL,
                    quantity TEXT NOT NULL, average_cost TEXT NOT NULL,
                    expiry TEXT NOT NULL, right TEXT NOT NULL,
                    strike TEXT NOT NULL, multiplier TEXT NOT NULL,
                    market_price TEXT, market_value TEXT
                )
            """)
            connection.execute("""
                INSERT INTO positions (
                    contract_id, name, symbol, security_type, currency,
                    quantity, average_cost, expiry, right, strike,
                    multiplier, market_price, market_value
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                1, "Apple", "AAPL", "STK", "USD",
                "10", "150", "", "", "0", "1", None, None,
            ))
            connection.commit()

        SQLiteRepository(self.repository.path)

        with closing(sqlite3.connect(self.repository.path)) as connection:
            instrument = connection.execute(
                "SELECT contract_id, name, symbol, strike, multiplier, last_updated_at "
                "FROM instruments WHERE contract_id = 1"
            ).fetchone()
        self.assertEqual(
            instrument,
            (1, "Apple", "AAPL", "0", "1", self.repository.load().fetched_at),
        )

    def test_instrument_assessment_is_preserved_when_position_closes(self):
        self.repository.replace(snapshot(position()))
        with self.repository._connect() as connection:
            connection.execute("""
                INSERT INTO instrument_assessments (
                    contract_id, my_assessment_and_forecast, most_reliable_metric,
                    my_kxv_reported_earnings_buy, my_kxv_adjusted_earnings_buy,
                    my_kxv_operating_cash_flow_buy, remarks
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                1, "Positive outlook", "adjusted_earnings",
                "18.5", "16.25", None, "Review next quarter",
            ))

        self.repository.replace(snapshot())

        with closing(sqlite3.connect(self.repository.path)) as connection:
            assessment = connection.execute(
                "SELECT my_assessment_and_forecast, most_reliable_metric, "
                "my_kxv_reported_earnings_buy, my_kxv_adjusted_earnings_buy, "
                "my_kxv_operating_cash_flow_buy, remarks "
                "FROM instrument_assessments WHERE contract_id = 1"
            ).fetchone()
        self.assertEqual(
            assessment,
            ("Positive outlook", "adjusted_earnings", "18.5", "16.25", None,
             "Review next quarter"),
        )

    def test_instrument_assessment_requires_existing_instrument_and_known_metric(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.repository._connect() as connection:
                connection.execute("""
                    INSERT INTO instrument_assessments (
                        contract_id, most_reliable_metric
                    ) VALUES (?, ?)
                """, (999, "adjusted_earnings"))

        self.repository.replace(snapshot(position()))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.repository._connect() as connection:
                connection.execute("""
                    INSERT INTO instrument_assessments (
                        contract_id, most_reliable_metric
                    ) VALUES (?, ?)
                """, (1, "unknown_metric"))

    def test_assessment_save_updates_fields_and_utc_timestamp(self):
        self.repository.replace(snapshot(position()))
        self.repository.save_instrument_assessment(
            1,
            my_assessment_and_forecast="Positive outlook",
            most_reliable_metric="adjusted_earnings",
            my_kxv_reported_earnings_buy="18.50",
            my_kxv_adjusted_earnings_buy="16.25",
            my_kxv_operating_cash_flow_buy=None,
            my_kxv_reported_earnings_sell="20.50",
            my_kxv_adjusted_earnings_sell="19.25",
            my_kxv_operating_cash_flow_sell="17.75",
            current_net_margin="12.5",
            next_net_margin="-2.25",
            stability_earnings="0.99",
            stability_reported_earnings="0.91",
            stability_adjusted_earnings="0.92",
            stability_operating_cash_flow="0.93",
            earnings_date="2026-12-10",
            remarks="Review next quarter",
        )

        instrument = self.repository.load_instrument(1)
        self.assertEqual(instrument["my_assessment_and_forecast"], "Positive outlook")
        self.assertEqual(instrument["most_reliable_metric"], "adjusted_earnings")
        self.assertEqual(instrument["my_kxv_reported_earnings_buy"], "18.50")
        self.assertEqual(instrument["my_kxv_adjusted_earnings_buy"], "16.25")
        self.assertIsNone(instrument["my_kxv_operating_cash_flow_buy"])
        self.assertEqual(instrument["my_kxv_reported_earnings_sell"], "20.50")
        self.assertEqual(instrument["my_kxv_adjusted_earnings_sell"], "19.25")
        self.assertEqual(instrument["my_kxv_operating_cash_flow_sell"], "17.75")
        self.assertEqual(instrument["current_net_margin"], "12.5")
        self.assertEqual(instrument["next_net_margin"], "-2.25")
        self.assertEqual(instrument["stability_earnings"], "0.99")
        self.assertEqual(instrument["stability_reported_earnings"], "0.91")
        self.assertEqual(instrument["stability_adjusted_earnings"], "0.92")
        self.assertEqual(instrument["stability_operating_cash_flow"], "0.93")
        self.assertEqual(instrument["earnings_date"], "2026-12-10")
        self.assertEqual(instrument["remarks"], "Review next quarter")
        updated_at = datetime.fromisoformat(instrument["update_timestamp"])
        self.assertEqual(updated_at.utcoffset().total_seconds(), 0)

    def test_assessment_table_without_new_fields_is_migrated_without_data_loss(self):
        self.repository.replace(snapshot(position()))
        with closing(sqlite3.connect(self.repository.path)) as connection:
            connection.execute("DROP TABLE instrument_assessments")
            connection.execute("""
                CREATE TABLE instrument_assessments (
                    contract_id INTEGER PRIMARY KEY,
                    my_assessment_and_forecast TEXT,
                    most_reliable_metric TEXT,
                    kxv_reported_earnings TEXT,
                    kxv_adjusted_earnings TEXT,
                    kxv_operating_cash_flow TEXT,
                    remarks TEXT,
                    update_timestamp TEXT
                )
            """)
            connection.execute(
                "INSERT INTO instrument_assessments "
                "(contract_id, kxv_reported_earnings, kxv_adjusted_earnings, "
                "kxv_operating_cash_flow, remarks, update_timestamp) "
                "VALUES (1, ?, ?, ?, ?, ?)",
                ("18.5", "16.25", "21", "Existing assessment",
                 "2026-12-01T12:00:00+00:00"),
            )
            connection.commit()

        SQLiteRepository(self.repository.path)

        with closing(sqlite3.connect(self.repository.path)) as connection:
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(instrument_assessments)"
                )
            }
            saved_values = connection.execute(
                "SELECT remarks, update_timestamp, "
                "my_kxv_reported_earnings_buy, my_kxv_adjusted_earnings_buy, "
                "my_kxv_operating_cash_flow_buy, "
                "my_kxv_reported_earnings_sell, my_kxv_adjusted_earnings_sell, "
                "my_kxv_operating_cash_flow_sell, current_net_margin, "
                "next_net_margin, stability_earnings, "
                "stability_reported_earnings, stability_adjusted_earnings, "
                "stability_operating_cash_flow, earnings_date "
                "FROM instrument_assessments WHERE contract_id = 1"
            ).fetchone()
        self.assertTrue({
            "stability_earnings",
            "stability_reported_earnings",
            "stability_adjusted_earnings",
            "stability_operating_cash_flow",
            "earnings_date",
            "my_kxv_reported_earnings_buy",
            "my_kxv_adjusted_earnings_buy",
            "my_kxv_operating_cash_flow_buy",
            "my_kxv_reported_earnings_sell",
            "my_kxv_adjusted_earnings_sell",
            "my_kxv_operating_cash_flow_sell",
            "current_net_margin",
            "next_net_margin",
        }.issubset(columns))
        self.assertEqual(
            saved_values,
            ("Existing assessment", "2026-12-01T12:00:00+00:00",
             "18.5", "16.25", "21", None, None, None, None, None,
             None, None, None, None, None),
        )

    def test_different_account_does_not_overwrite_snapshot(self):
        previous = snapshot(position())
        self.repository.replace(previous)
        with self.assertRaises(ValueError):
            self.repository.replace(Snapshot("U999", previous.fetched_at, ()))
        self.assertEqual(self.repository.load(), previous)


if __name__ == "__main__":
    unittest.main()
