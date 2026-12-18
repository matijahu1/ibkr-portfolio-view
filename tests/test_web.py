import csv
import io
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from portfolio.domain import Instrument, Position
from portfolio.storage import SQLiteRepository
from portfolio.web import create_app
from test_snapshot import instrument, open_order, option, position, snapshot


class WebTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "portfolio.sqlite3"

    def csrf_client(self, source):
        client = create_app(self.path, source).test_client()
        client.get("/")
        with client.session_transaction() as session:
            return client, session["csrf_token"]

    def test_single_refresh_button_updates_positions_and_open_orders(self):
        class Source:
            def fetch(self, known_stock_ids=frozenset()):
                return snapshot(
                    position(),
                    instruments=(instrument(), instrument(5, name="Microsoft", symbol="MSFT")),
                    orders=(open_order(1001, 5),),
                )

        client, token = self.csrf_client(Source())
        for page in ("/", "/orders"):
            text = client.get(page).text
            self.assertEqual(text.count("<button"), 1)
            self.assertIn(">Daten aktualisieren</button>", text)
            self.assertNotIn("Daten einlesen", text)

        response = client.post(
            "/refresh",
            data={"csrf_token": token, "return_to": "open_orders"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["Location"].endswith("/orders"))
        orders = client.get("/orders").text
        self.assertIn("Microsoft", orders)
        self.assertIn('href="/instruments/5"', orders)
        self.assertIn("Offene Orders (1)", client.get("/").text)
        self.assertIn("Microsoft", client.get("/").text)

    def test_refresh_redirect_ignores_unknown_targets(self):
        class Source:
            def fetch(self, known_stock_ids=frozenset()):
                return snapshot(position(), orders=())

        client, token = self.csrf_client(Source())
        for target in ("https://example.com", "", "instrument_detail"):
            response = client.post(
                "/refresh", data={"csrf_token": token, "return_to": target},
            )
            self.assertTrue(response.headers["Location"].endswith("/"))

    def test_open_orders_page_renders_german_labels_and_escapes_names(self):
        SQLiteRepository(self.path).replace(snapshot(
            instruments=(instrument(name="<b>Apple</b>"),),
            orders=(
                open_order(1001, 1, action="SELL", quantity="2.5",
                           limit_price="149.95"),
                open_order(1002, 1, order_type="STP", limit_price=None,
                           aux_price="120.5", time_in_force="GTD",
                           good_till_date="20261231 23:59:59 US/Eastern",
                           status="PreSubmitted"),
            ),
        ))
        text = create_app(self.path, object()).test_client().get("/orders").text

        self.assertNotIn("<b>Apple</b>", text)
        self.assertIn("&lt;b&gt;Apple&lt;/b&gt;", text)
        for label in ("Verkauf", "Kauf", "Limit", "Stopp", "149,95", "120,5",
                      "2,5", "Bis auf Widerruf", "Bis 31.12.2026", "Übermittelt",
                      "Vorgemerkt", "Offene Orders (2)"):
            self.assertIn(label, text)
        self.assertNotIn("Aktien exportieren", text)
        self.assertNotIn("konnten bei der letzten Aktualisierung", text)

    def test_empty_open_orders_and_skipped_combo_orders_are_explained(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(), orders=(), skipped_combo_orders=2,
        ))
        text = create_app(self.path, object()).test_client().get("/orders").text
        self.assertIn("Keine offenen Orders", text)
        self.assertIn("2 Kombi-Orders", text)

    def test_outdated_open_orders_show_warning_with_both_timestamps(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(position(), orders=(open_order(),)))
        repository.replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        for page in ("/", "/orders"):
            text = client.get(page).text
            self.assertIn("Offene Orders konnten bei der letzten Aktualisierung", text)
            self.assertIn("Stand der Bestände", text)
            self.assertIn("Stand der offenen Orders", text)
        self.assertIn("AAPL", client.get("/orders").text)

    def test_open_orders_page_before_first_refresh(self):
        text = create_app(self.path, object()).test_client().get("/orders").text
        self.assertIn("Dein erster Überblick beginnt hier.", text)

    def test_manual_refresh_persists_and_renders_positions(self):
        class Source:
            def fetch(self, known_stock_ids=frozenset()):
                return snapshot(position(quantity="-2"))

        client = create_app(self.path, Source()).test_client()
        self.assertIn("Noch keine Bestände", client.get("/").text)
        with client.session_transaction() as session:
            token = session["csrf_token"]
        response = client.post("/refresh", data={"csrf_token": token}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("AAPL", response.text)
        self.assertIn("-2", response.text)
        self.assertIn("USD", response.text)
        self.assertEqual(SQLiteRepository(self.path).load().positions[0].quantity, -2)

    def test_position_labels_and_detail_values_are_rendered(self):
        position_value = Position(
            1,
            Decimal("10"),
            Decimal("150"),
            Decimal("155.25"),
            Decimal("1552.5"),
        )
        SQLiteRepository(self.path).replace(snapshot(position_value))

        overview = create_app(self.path, object()).test_client().get("/")
        detail = create_app(self.path, object()).test_client().get("/instruments/1")

        for label in (
            "Einstandspreis / Stück",
            "Letzter Kurs",
        ):
            self.assertIn(label, overview.text)
        self.assertNotIn("Einstand je Einheit", overview.text)
        self.assertNotIn("IBKR-Bewertungskurs", overview.text)
        for label in (
            "Bestand",
            "Einstandspreis / Stück",
            "Letzter Kurs",
            "Positionswert",
            "Währung",
        ):
            self.assertIn(label, detail.text)
        self.assertIn("155,25", detail.text)
        self.assertIn("1.552,5", detail.text)

    def test_refresh_requires_csrf_token(self):
        client = create_app(self.path, object()).test_client()
        self.assertEqual(client.post("/refresh").status_code, 400)
        self.assertEqual(client.get("/refresh").status_code, 405)

    def test_error_is_visible_and_old_snapshot_is_retained(self):
        class Source:
            def fetch(self, known_stock_ids=frozenset()):
                raise ConnectionError("Offline")

        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(position()))
        app = create_app(self.path, Source())
        app.logger.disabled = True
        client = app.test_client()
        client.get("/")
        with client.session_transaction() as session:
            token = session["csrf_token"]
        response = client.post("/refresh", data={"csrf_token": token}, follow_redirects=True)
        self.assertIn("fehlgeschlagen", response.text)
        self.assertIn("AAPL", response.text)

    def test_contract_names_are_html_escaped(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(),
            instruments=(instrument(name="<script>alert(1)</script>"),),
        ))
        response = create_app(self.path, object()).test_client().get("/")
        self.assertNotIn("<script>", response.text)
        self.assertIn("&lt;script&gt;", response.text)

    def test_option_strike_and_multiplier_render_as_numbers(self):
        option = instrument(
            1,
            name="Apple Option",
            symbol="AAPL",
            security_type="OPT",
        )
        option = Instrument(
            1,
            "Apple Option",
            "AAPL",
            "OPT",
            "USD",
            expiry="20270115",
            right="C",
            strike=Decimal("150.5"),
            multiplier=Decimal("100"),
        )
        SQLiteRepository(self.path).replace(snapshot(
            position(),
            instruments=(option,),
        ))

        response = create_app(self.path, object()).test_client().get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("150,5", response.text)
        self.assertIn("100", response.text)

    def test_stability_precedes_assessment_and_uses_three_column_grid(self):
        SQLiteRepository(self.path).replace(snapshot(position()))
        response = create_app(self.path, object()).test_client().get("/instruments/1")

        self.assertLess(
            response.text.index("Earnings (Datum)"),
            response.text.index("Stabilität (0 bis 1)"),
        )
        self.assertLess(
            response.text.index("Stabilität (0 bis 1)"),
            response.text.index("<h2>Meine Bewertung</h2>"),
        )
        self.assertLess(
            response.text.index("<h2>Meine Bewertung</h2>"),
            response.text.index("Meine Bewertung, Prognose und Plan"),
        )
        self.assertLess(
            response.text.index("Meine Bewertung, Prognose und Plan"),
            response.text.index("Bemerkungen"),
        )
        stability_grid = response.text[
            response.text.index('<fieldset class="stability-grid">'):
            response.text.index('<label for="most_reliable_metric">')
        ]
        self.assertIn('class="stability-kxv"', stability_grid)
        self.assertIn('for="stability_reported_earnings"', stability_grid)
        self.assertIn('for="stability_adjusted_earnings"', stability_grid)
        self.assertIn('for="stability_operating_cash_flow"', stability_grid)
        self.assertIn('<fieldset class="net-margin-grid">', response.text)
        self.assertLess(
            response.text.index("Bewertung speichern"),
            response.text.index("Noch nicht gespeichert."),
        )

    def test_overview_links_current_and_previously_held_instruments(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(position(), position(2)))
        repository.replace(snapshot(position()))

        response = create_app(self.path, object()).test_client().get("/")

        self.assertIn('href="/instruments/1"', response.text)
        self.assertIn('href="/instruments/2"', response.text)
        self.assertIn("Nicht im aktuellen Bestand", response.text)
        self.assertIn("Bestand 0", response.text)

    def test_stock_export_download_contains_only_stocks_and_requested_columns(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(
            position(quantity="-2"),
            position(2),
            instruments=(
                instrument(name="Apple, Inc.", isin="US0378331005"),
                instrument(2, name="Apple Option", symbol="AAPL", security_type="OPT"),
            ),
        ))
        client = create_app(self.path, object()).test_client()

        overview = client.get("/")
        response = client.get("/export/stocks.csv")
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))

        self.assertIn("Aktien exportieren", overview.text)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(
            rows,
            [
                ["quantity", "currency", "name", "symbol", "isin"],
                ["-2", "USD", "Apple, Inc.", "AAPL", "US0378331005"],
            ],
        )

    def test_options_export_uses_dummy_quantity_without_changing_positions(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(
            position(2, "-1"),
            position(3, "2"),
            position(4, "0"),
            position(5, "0"),
            position(6, "-4.5"),
            position(7, "-2"),
            orders=(open_order(1004, 4), open_order(1005, 5)),
            instruments=(
                instrument(name="Apple, Inc.", isin="US0378331005"),
                option(2, 1, name="Apple Put", right="P"),
                option(3, 1, name="Apple Call"),
                option(4, 1, name="Closed Apple Option"),
                instrument(9, name="Zero Quantity Underlying", symbol="ZERO"),
                option(5, 9, name="Zero Quantity Option", symbol="ZERO"),
                instrument(6, name="Microsoft", symbol="MSFT"),
                option(7, 6, name="Microsoft Call", symbol="MSFT"),
            ),
        ))
        client = create_app(self.path, object()).test_client()

        overview = client.get("/")
        response = client.get("/export/options.csv")
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))

        self.assertIn("Aktien mit Optionen exportieren", overview.text)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertEqual(
            response.headers["Content-Disposition"],
            'attachment; filename="options.csv"',
        )
        self.assertEqual(
            rows,
            [
                ["quantity", "currency", "name", "symbol", "isin"],
                ["1", "USD", "Apple, Inc.", "AAPL", "US0378331005"],
                ["1", "USD", "Microsoft", "MSFT", ""],
            ],
        )
        instruments = {
            row["contract_id"]: row for row in repository.list_instruments()
        }
        self.assertEqual(instruments[1]["current_quantity"], Decimal("0"))
        self.assertEqual(instruments[6]["current_quantity"], Decimal("-4.5"))
        self.assertEqual(
            {position.contract_id for position in repository.load().positions},
            {2, 3, 4, 5, 6, 7},
        )

    def test_overview_filter_controls_mark_stock_and_option_rows(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(),
            position(2),
            instruments=(
                instrument(name="Apple", symbol="AAPL"),
                option(2, 1, name="Apple Call", symbol="AAPL"),
            ),
        ))

        text = create_app(self.path, object()).test_client().get("/").text

        self.assertIn('class="instrument-filter"', text)
        self.assertIn('data-filter="all"', text)
        self.assertIn('data-filter="STK"', text)
        self.assertIn('data-filter="OPT"', text)
        self.assertIn('data-security-type="STK"', text)
        self.assertIn('data-security-type="OPT"', text)
        self.assertIn('aria-pressed="true"', text)

    def test_stock_export_protects_text_cells_from_spreadsheet_formulas(self):
        SQLiteRepository(self.path).replace(
            snapshot(
                position(),
                instruments=(instrument(name="=1+1"),),
            )
        )
        response = create_app(self.path, object()).test_client().get(
            "/export/stocks.csv"
        )
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))

        self.assertEqual(rows[1][2], "'=1+1")

    def test_instrument_assessment_can_be_saved_with_csrf_and_timestamp(self):
        SQLiteRepository(self.path).replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        detail = client.get("/instruments/1")
        self.assertEqual(detail.status_code, 200)
        with client.session_transaction() as session:
            token = session["csrf_token"]

        response = client.post(
            "/instruments/1",
            data={
                "csrf_token": token,
                "my_assessment_and_forecast": "Positive outlook",
                "most_reliable_metric": "adjusted_earnings",
                "my_kxv_reported_earnings_buy": "18,50",
                "my_kxv_adjusted_earnings_buy": "16.25",
                "my_kxv_operating_cash_flow_buy": "",
                "my_kxv_reported_earnings_sell": "22",
                "my_kxv_adjusted_earnings_sell": "24,5",
                "my_kxv_operating_cash_flow_sell": "20",
                "current_net_margin": "12,5",
                "next_net_margin": "-2.25",
                "stability_earnings": "0,99",
                "stability_reported_earnings": "0.91",
                "stability_adjusted_earnings": "0.92",
                "stability_operating_cash_flow": "1",
                "earnings_date": "2026-12-10",
                "remarks": "Review next quarter",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("Deine Bewertung wurde gespeichert.", response.text)
        self.assertIn("Zuletzt geändert", response.text)
        self.assertIn("Positive outlook", response.text)
        self.assertIn('value="18.50"', response.text)
        self.assertIn('value="16.25"', response.text)
        self.assertIn('value="0.99"', response.text)
        self.assertIn('value="2026-12-10"', response.text)
        self.assertIn('value="12.5"', response.text)
        self.assertIn('value="-2.25"', response.text)
        self.assertIn('<span>%</span>', response.text)
        assessment = SQLiteRepository(self.path).load_instrument(1)
        self.assertEqual(assessment["my_assessment_and_forecast"], "Positive outlook")
        self.assertEqual(assessment["most_reliable_metric"], "adjusted_earnings")
        self.assertEqual(assessment["my_kxv_reported_earnings_buy"], "18.50")
        self.assertEqual(assessment["my_kxv_adjusted_earnings_buy"], "16.25")
        self.assertIsNone(assessment["my_kxv_operating_cash_flow_buy"])
        self.assertEqual(assessment["my_kxv_reported_earnings_sell"], "22")
        self.assertEqual(assessment["my_kxv_adjusted_earnings_sell"], "24.5")
        self.assertEqual(assessment["my_kxv_operating_cash_flow_sell"], "20")
        self.assertEqual(assessment["current_net_margin"], "12.5")
        self.assertEqual(assessment["next_net_margin"], "-2.25")
        self.assertEqual(assessment["stability_earnings"], "0.99")
        self.assertEqual(assessment["stability_reported_earnings"], "0.91")
        self.assertEqual(assessment["stability_adjusted_earnings"], "0.92")
        self.assertEqual(assessment["stability_operating_cash_flow"], "1")
        self.assertEqual(assessment["earnings_date"], "2026-12-10")
        self.assertEqual(assessment["remarks"], "Review next quarter")
        self.assertIsNotNone(assessment["update_timestamp"])
        displayed_timestamp = datetime.fromisoformat(
            assessment["update_timestamp"]
        ).astimezone().strftime("%d.%m.%Y %H:%M:%S")
        self.assertIn(displayed_timestamp, response.text)

    def test_instrument_assessment_rejects_invalid_values_and_missing_csrf(self):
        SQLiteRepository(self.path).replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        client.get("/instruments/1")
        self.assertEqual(client.post("/instruments/1").status_code, 400)
        with client.session_transaction() as session:
            token = session["csrf_token"]

        response = client.post(
            "/instruments/1",
            data={
                "csrf_token": token,
                "my_kxv_reported_earnings_buy": "NaN",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("KxV-Werte müssen gültige Zahlen sein.", response.text)
        self.assertIsNone(
            SQLiteRepository(self.path).load_instrument(1)["update_timestamp"]
        )

    def test_instrument_assessment_rejects_invalid_net_margins(self):
        SQLiteRepository(self.path).replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        client.get("/instruments/1")
        with client.session_transaction() as session:
            token = session["csrf_token"]

        for invalid_value in ("not-a-number", "NaN", "Infinity"):
            with self.subTest(value=invalid_value):
                response = client.post(
                    "/instruments/1",
                    data={
                        "csrf_token": token,
                        "current_net_margin": invalid_value,
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(
                    "Netto-Margen müssen gültige Prozentzahlen sein.",
                    response.text,
                )

        self.assertIsNone(
            SQLiteRepository(self.path).load_instrument(1)["update_timestamp"]
        )

    def test_instrument_assessment_validates_stability_and_earnings_date(self):
        SQLiteRepository(self.path).replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        client.get("/instruments/1")
        with client.session_transaction() as session:
            token = session["csrf_token"]

        invalid_submissions = [
            {"stability_earnings": "1.01"},
            {"stability_reported_earnings": "-0.01"},
            {"stability_adjusted_earnings": "not-a-number"},
            {"stability_operating_cash_flow": "NaN"},
            {"earnings_date": "2026-02-30"},
        ]
        for invalid_data in invalid_submissions:
            with self.subTest(data=invalid_data):
                response = client.post(
                    "/instruments/1",
                    data={"csrf_token": token, **invalid_data},
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn('role="alert"', response.text)

        assessment = SQLiteRepository(self.path).load_instrument(1)
        self.assertIsNone(assessment["update_timestamp"])

    def test_stock_detail_lists_option_positions_and_related_open_orders(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(1), position(2, "-3"), position(6),
            instruments=(
                instrument(name="<b>Apple</b>"),
                option(2, 1, name="<i>Apple Put</i>", right="P", strike="150.5"),
                option(3, 1, name="Apple Call"),
                instrument(5, name="Microsoft", symbol="MSFT"),
                option(6, 5, name="Microsoft Call"),
            ),
            orders=(
                open_order(1001, 1, action="SELL", limit_price="199.95"),
                open_order(1002, 3, limit_price="4.25"),
                open_order(1003, 5, limit_price="377.77"),
                open_order(1004, 6, limit_price="8.88"),
            ),
        ))
        text = create_app(self.path, object()).test_client().get("/instruments/1").text

        self.assertNotIn("<i>Apple Put</i>", text)
        self.assertIn("&lt;i&gt;Apple Put&lt;/i&gt;", text)
        self.assertIn("Optionen im Bestand", text)
        self.assertIn('href="/instruments/2"', text)
        self.assertIn("150,5", text)
        self.assertIn("-3", text)
        self.assertNotIn("Microsoft Call", text)
        self.assertIn("Offene Orders", text)
        for label in ("Verkauf", "199,95", "4,25", 'href="/instruments/3"'):
            self.assertIn(label, text)
        for foreign in ("377,77", "8,88"):
            self.assertNotIn(foreign, text)
        self.assertLess(text.index("Bewertung speichern"), text.index("Optionen im Bestand"))
        self.assertLess(text.index("Optionen im Bestand"), text.index("Offene Orders bei IBKR"))

    def test_stock_detail_explains_missing_options_and_orders(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(position()))
        client = create_app(self.path, object()).test_client()
        text = client.get("/instruments/1").text
        self.assertIn("Keine Optionen auf diese Aktie im Bestand.", text)
        self.assertIn("Offene Orders wurden noch nicht abgerufen.", text)

        repository.replace(snapshot(position(), orders=(), skipped_combo_orders=2))
        text = client.get("/instruments/1").text
        self.assertIn("Keine offenen Orders zu dieser Aktie.", text)
        self.assertIn("2 Kombi-Orders", text)

    def test_stock_detail_warns_about_outdated_open_orders(self):
        repository = SQLiteRepository(self.path)
        repository.replace(snapshot(position(), orders=(open_order(),)))
        repository.replace(snapshot(position()))
        text = create_app(self.path, object()).test_client().get("/instruments/1").text
        self.assertIn("Stand der offenen Orders", text)
        self.assertIn("149,95", text)

    def test_option_detail_has_no_option_and_order_sections(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(2), instruments=(instrument(), option(2, 1)),
            orders=(open_order(1001, 2),),
        ))
        text = create_app(self.path, object()).test_client().get("/instruments/2").text
        self.assertNotIn("Optionen im Bestand", text)
        self.assertNotIn("Offene Orders bei IBKR", text)

    def test_invalid_assessment_still_shows_options_and_orders(self):
        SQLiteRepository(self.path).replace(snapshot(
            position(1), position(2),
            instruments=(instrument(), option(2, 1)),
            orders=(open_order(1001, 2, limit_price="4.25"),),
        ))
        client = create_app(self.path, object()).test_client()
        client.get("/instruments/1")
        with client.session_transaction() as session:
            token = session["csrf_token"]
        response = client.post(
            "/instruments/1",
            data={"csrf_token": token, "my_kxv_reported_earnings_buy": "abc"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Optionen im Bestand", response.text)
        self.assertIn("4,25", response.text)

    def test_unknown_instrument_detail_returns_not_found(self):
        self.assertEqual(
            create_app(self.path, object()).test_client().get("/instruments/999").status_code,
            404,
        )
