import csv
import io
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from portfolio.domain import Instrument
from portfolio.storage import SQLiteRepository
from portfolio.web import create_app
from test_snapshot import instrument, position, snapshot


class WebTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "portfolio.sqlite3"

    def test_manual_refresh_persists_and_renders_positions(self):
        class Source:
            def fetch(self):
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

    def test_refresh_requires_csrf_token(self):
        client = create_app(self.path, object()).test_client()
        self.assertEqual(client.post("/refresh").status_code, 400)
        self.assertEqual(client.get("/refresh").status_code, 405)

    def test_error_is_visible_and_old_snapshot_is_retained(self):
        class Source:
            def fetch(self):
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

    def test_unknown_instrument_detail_returns_not_found(self):
        self.assertEqual(
            create_app(self.path, object()).test_client().get("/instruments/999").status_code,
            404,
        )
