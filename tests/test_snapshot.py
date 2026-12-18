import tempfile
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from portfolio.domain import Instrument, OpenOrder, OpenOrders, Position, Snapshot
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


def option(contract_id, underlying_contract_id, *, name="Apple", symbol="AAPL",
           expiry="20270115", right="C", strike="200"):
    return Instrument(
        contract_id, name, symbol, "OPT", "USD",
        expiry=expiry, right=right, strike=Decimal(strike),
        multiplier=Decimal("100"), underlying_contract_id=underlying_contract_id,
    )


def position(contract_id=1, quantity="10"):
    return Position(contract_id, Decimal(quantity), Decimal("150"))


def open_order(perm_id=1001, contract_id=1, *, action="BUY", quantity="5",
               order_type="LMT", limit_price="149.95", aux_price=None,
               time_in_force="GTC", good_till_date="", status="Submitted"):
    return OpenOrder(
        perm_id=perm_id,
        order_id=perm_id % 1000,
        contract_id=contract_id,
        action=action,
        total_quantity=Decimal(quantity),
        filled_quantity=Decimal("0"),
        remaining_quantity=Decimal(quantity),
        order_type=order_type,
        limit_price=Decimal(limit_price) if limit_price is not None else None,
        aux_price=Decimal(aux_price) if aux_price is not None else None,
        time_in_force=time_in_force,
        good_till_date=good_till_date,
        status=status,
    )


def snapshot(*positions, instruments=None, orders=None, skipped_combo_orders=0):
    """Build a snapshot; orders=None means open orders were not retrieved."""
    if instruments is None:
        instruments = tuple(
            instrument(
                contract_id=p.contract_id,
                name="Apple" if p.contract_id == 1 else f"Instrument {p.contract_id}",
                symbol="AAPL" if p.contract_id == 1 else f"I{p.contract_id}",
            )
            for p in positions
        )
    fetched_at = datetime.now(timezone.utc).isoformat()
    return Snapshot(
        "U123",
        fetched_at,
        tuple(positions),
        tuple(instruments),
        OpenOrders(fetched_at, tuple(orders), skipped_combo_orders)
        if orders is not None else None,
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
            def fetch(self, known_stock_ids=frozenset()):
                raise ConnectionError("Disconnected")

        with self.assertRaises(ConnectionError):
            RefreshService(BrokenSource(), self.repository).refresh()
        self.assertEqual(self.repository.load(), previous)

    def test_refresh_passes_saved_stock_contract_ids_to_source(self):
        self.repository.replace(snapshot(
            instruments=(
                instrument(),
                option(2, 1),
                instrument(3, name="Microsoft", symbol="MSFT"),
            ),
        ))

        class Source:
            known_stock_ids = None

            def fetch(self, known_stock_ids=frozenset()):
                self.known_stock_ids = known_stock_ids
                return snapshot()

        source = Source()
        RefreshService(source, self.repository).refresh()

        self.assertEqual(source.known_stock_ids, frozenset({1, 3}))

    def test_stock_contract_ids_exclude_options(self):
        self.repository.replace(snapshot(
            instruments=(instrument(), option(2, 1)),
        ))

        self.assertEqual(self.repository.list_stock_contract_ids(), frozenset({1}))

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

    def test_zero_quantity_options_are_removed_but_stocks_and_held_options_remain(self):
        self.repository.replace(snapshot(
            position(1, "0"),
            position(2, "0.000"),
            position(3, "-1.5"),
            instruments=(
                instrument(1),
                option(2, 1),
                option(3, 1),
            ),
            orders=(),
        ))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            instrument_ids = [
                row[0] for row in connection.execute(
                    "SELECT contract_id FROM instruments ORDER BY contract_id"
                )
            ]
            position_ids = [
                row[0] for row in connection.execute(
                    "SELECT contract_id FROM positions ORDER BY contract_id"
                )
            ]

        self.assertEqual(instrument_ids, [1, 3])
        self.assertEqual(position_ids, [1, 3])

    def test_zero_quantity_option_is_removed_on_refresh_when_no_order_exists(self):
        self.repository.replace(snapshot(
            instruments=(option(2, 1),),
            orders=(),
        ))
        self.repository.replace(snapshot(orders=()))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            instrument = connection.execute(
                "SELECT contract_id FROM instruments WHERE contract_id = 2"
            ).fetchone()

        self.assertIsNone(instrument)

    def test_zero_quantity_option_with_open_order_is_retained_until_order_closes(self):
        self.repository.replace(snapshot(
            instruments=(option(2, 1),),
            orders=(open_order(1002, 2),),
        ))
        self.repository.replace(snapshot(
            instruments=(option(2, 1),),
            orders=(open_order(1002, 2),),
        ))
        with closing(sqlite3.connect(self.repository.path)) as connection:
            retained = connection.execute(
                "SELECT contract_id FROM instruments WHERE contract_id = 2"
            ).fetchone()
        self.assertIsNotNone(retained)

        self.repository.replace(snapshot(orders=()))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            deleted = connection.execute(
                "SELECT contract_id FROM instruments WHERE contract_id = 2"
            ).fetchone()
        self.assertIsNone(deleted)

    def test_zero_quantity_option_is_retained_when_order_refresh_fails(self):
        self.repository.replace(snapshot(
            instruments=(option(2, 1),),
            orders=(open_order(1002, 2),),
        ))
        self.repository.replace(snapshot(
            instruments=(option(2, 1),),
            orders=None,
        ))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            retained = connection.execute(
                "SELECT contract_id FROM instruments WHERE contract_id = 2"
            ).fetchone()
        self.assertIsNotNone(retained)

    def test_zero_quantity_option_with_assessment_is_retained(self):
        self.repository.replace(snapshot(
            position(2, "1"),
            instruments=(option(2, 1),),
            orders=(),
        ))
        with closing(sqlite3.connect(self.repository.path)) as connection:
            connection.execute(
                "INSERT INTO instrument_assessments (contract_id, remarks) "
                "VALUES (2, 'Keep this assessment')"
            )
            connection.commit()

        self.repository.replace(snapshot(
            position(2, "0"),
            instruments=(option(2, 1),),
            orders=(),
        ))

        with closing(sqlite3.connect(self.repository.path)) as connection:
            retained = connection.execute(
                "SELECT contract_id FROM instruments WHERE contract_id = 2"
            ).fetchone()
            assessment = connection.execute(
                "SELECT remarks FROM instrument_assessments WHERE contract_id = 2"
            ).fetchone()
        self.assertIsNotNone(retained)
        self.assertEqual(assessment, ("Keep this assessment",))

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
        self.assertIn("underlying_contract_id", columns)
        self.assertEqual(instrument, (1, None))

    def test_underlying_contract_id_is_saved_and_kept_when_missing(self):
        self.repository.replace(snapshot(
            position(2, "-1"), instruments=(option(2, 1),),
        ))
        self.repository.replace(snapshot(
            position(2, "-1"), instruments=(option(2, None),),
        ))
        loaded = {i.contract_id: i for i in self.repository.load().instruments}
        self.assertEqual(loaded[2].underlying_contract_id, 1)

    def test_option_positions_are_listed_for_their_underlying(self):
        self.repository.replace(snapshot(
            position(1), position(3, "-2"), position(2, "1.5"), position(5),
            instruments=(
                instrument(),
                option(2, 1, expiry="20270115", right="P", strike="150.5"),
                option(3, 1, expiry="20261218"),
                option(4, 1),
                option(5, 9, name="Other"),
            ),
        ))
        rows = self.repository.list_option_positions(1)
        self.assertEqual([row["contract_id"] for row in rows], [3, 2])
        self.repository.replace(snapshot(
            position(6), position(7),
            instruments=(option(6, 1, strike="100"), option(7, 1, strike="95")),
        ))
        self.assertEqual(
            [row["contract_id"] for row in self.repository.list_option_positions(1)],
            [7, 6],
        )
        self.assertEqual(rows[0]["current_quantity"], Decimal("-2"))
        self.assertEqual(rows[1]["current_quantity"], Decimal("1.5"))
        self.assertEqual(rows[1]["strike"], Decimal("150.5"))
        self.assertEqual(rows[1]["multiplier"], Decimal("100"))
        self.assertEqual(rows[1]["average_cost"], Decimal("150"))
        self.assertEqual(self.repository.list_option_positions(2), [])

    def test_open_orders_are_listed_for_stock_and_its_options(self):
        self.repository.replace(snapshot(
            position(1),
            instruments=(
                instrument(),
                instrument(5, name="Microsoft", symbol="MSFT"),
                option(2, 1),
                option(3, 5, name="Microsoft", symbol="MSFT"),
            ),
            orders=(
                open_order(1001, 2, limit_price="4.2"),
                open_order(1002, 1, limit_price="199.123456789"),
                open_order(1003, 5),
                open_order(1004, 3),
            ),
        ))
        rows = self.repository.list_open_orders_for_underlying(1)
        self.assertEqual([row["perm_id"] for row in rows], [1002, 1001])
        self.assertEqual(rows[0]["limit_price"], Decimal("199.123456789"))
        self.assertEqual(rows[1]["security_type"], "OPT")
        self.assertEqual(
            [row["perm_id"] for row in self.repository.list_open_orders()],
            [1002, 1001, 1003, 1004],
        )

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

    def test_open_orders_are_saved_and_order_only_instruments_added(self):
        saved = snapshot(
            position(),
            instruments=(instrument(), instrument(5, name="Microsoft", symbol="MSFT")),
            orders=(
                open_order(1001, 1, action="SELL", quantity="2.5",
                           limit_price="199.123456789"),
                open_order(1002, 5, order_type="STP", limit_price=None,
                           aux_price="400.25", time_in_force="GTD",
                           good_till_date="20261231 23:59:59 US/Eastern"),
            ),
            skipped_combo_orders=2,
        )
        self.repository.replace(saved)

        loaded = self.repository.load()
        self.assertEqual(loaded.open_orders, saved.open_orders)
        quantities = {
            row["contract_id"]: row["current_quantity"]
            for row in self.repository.list_instruments()
        }
        self.assertEqual(quantities, {1: Decimal("10"), 5: Decimal("0")})
        rows = self.repository.list_open_orders()
        self.assertEqual([row["perm_id"] for row in rows], [1001, 1002])
        self.assertEqual(rows[1]["name"], "Microsoft")
        self.assertEqual(rows[1]["symbol"], "MSFT")
        self.assertIsNone(rows[1]["limit_price"])
        self.assertEqual(rows[0]["limit_price"], Decimal("199.123456789"))

    def test_open_orders_are_sorted_by_instrument_name(self):
        self.repository.replace(snapshot(
            instruments=(instrument(name="Zurich"), instrument(2, name="apple", symbol="I2")),
            orders=(open_order(1001, 1), open_order(1002, 2)),
        ))
        self.assertEqual(
            [row["name"] for row in self.repository.list_open_orders()],
            ["apple", "Zurich"],
        )

    def test_snapshot_without_open_orders_keeps_previous_orders(self):
        first = snapshot(position(), orders=(open_order(),))
        self.repository.replace(first)
        second = snapshot(position(quantity="3"))
        self.repository.replace(second)

        loaded = self.repository.load()
        self.assertEqual(loaded.fetched_at, second.fetched_at)
        self.assertEqual(loaded.positions[0].quantity, Decimal("3"))
        self.assertEqual(loaded.open_orders, first.open_orders)

    def test_successful_empty_open_orders_clear_previous_orders(self):
        self.repository.replace(snapshot(position(), orders=(open_order(),)))
        empty = snapshot(position(), orders=())
        self.repository.replace(empty)
        self.assertEqual(self.repository.load().open_orders, empty.open_orders)
        self.assertEqual(self.repository.list_open_orders(), [])

    def test_open_orders_are_none_before_first_retrieval(self):
        self.repository.replace(snapshot(position()))
        self.assertIsNone(self.repository.load().open_orders)

    def test_invalid_open_order_rolls_back_positions(self):
        previous = snapshot(position(), orders=(open_order(),))
        self.repository.replace(previous)
        with self.assertRaises(sqlite3.IntegrityError):
            self.repository.replace(snapshot(
                position(quantity="3"),
                orders=(open_order(1001), open_order(1001)),
            ))
        self.assertEqual(self.repository.load(), previous)

    def test_different_account_does_not_overwrite_snapshot(self):
        previous = snapshot(position())
        self.repository.replace(previous)
        with self.assertRaises(ValueError):
            self.repository.replace(Snapshot("U999", previous.fetched_at, ()))
        self.assertEqual(self.repository.load(), previous)


if __name__ == "__main__":
    unittest.main()
