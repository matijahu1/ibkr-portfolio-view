"""Local HTTP presentation and composition root."""

import argparse
import csv
import io
import os
import secrets
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Flask, Response, abort, redirect, render_template, request, session, url_for

from .broker import BrokerSettings, IBPositionSource
from .service import RefreshService
from .storage import SQLiteRepository

METRIC_LABELS = {
    "reported_earnings": "Bilanzierter Gewinn",
    "adjusted_earnings": "Bereinigter Gewinn",
    "operating_cash_flow": "Operativer Cash-Flow",
}
KXV_FIELDS = (
    "my_kxv_reported_earnings_buy",
    "my_kxv_adjusted_earnings_buy",
    "my_kxv_operating_cash_flow_buy",
    "my_kxv_reported_earnings_sell",
    "my_kxv_adjusted_earnings_sell",
    "my_kxv_operating_cash_flow_sell",
)
NET_MARGIN_FIELDS = ("current_net_margin", "next_net_margin")
STABILITY_FIELDS = (
    "stability_earnings",
    "stability_reported_earnings",
    "stability_adjusted_earnings",
    "stability_operating_cash_flow",
)
ACTION_LABELS = {"BUY": "Kauf", "SELL": "Verkauf"}
ORDER_TYPE_LABELS = {
    "LMT": "Limit",
    "MKT": "Markt",
    "STP": "Stopp",
    "STP LMT": "Stop-Limit",
    "TRAIL": "Trailing-Stopp",
    "TRAIL LIMIT": "Trailing-Stop-Limit",
    "MOC": "Markt zum Schluss",
    "LOC": "Limit zum Schluss",
    "MIT": "Market-if-Touched",
    "LIT": "Limit-if-Touched",
    "REL": "Relativ",
}
TIME_IN_FORCE_LABELS = {
    "DAY": "Tag",
    "GTC": "Bis auf Widerruf",
    "IOC": "Sofort oder Storno",
    "FOK": "Alles oder Storno",
    "OPG": "Zur Eröffnung",
}
ORDER_STATUS_LABELS = {
    "Submitted": "Übermittelt",
    "PreSubmitted": "Vorgemerkt",
    "PendingSubmit": "Wird übermittelt",
    "ApiPending": "Ausstehend",
    "PendingCancel": "Storno ausstehend",
    "Inactive": "Inaktiv",
    "Cancelled": "Storniert",
    "ApiCancelled": "Storniert",
    "Filled": "Ausgeführt",
}
ORDER_LABELS = {
    "action": ACTION_LABELS,
    "order_type": ORDER_TYPE_LABELS,
    "time_in_force": TIME_IN_FORCE_LABELS,
    "status": ORDER_STATUS_LABELS,
}
STOCK_SECURITY_TYPE = "STK"
# Allowed refresh return targets; never redirect to user-supplied URLs.
REFRESH_TARGETS = {"positions": "index", "open_orders": "open_orders"}


def _csv_text_cell(value: str | None) -> str:
    value = value or ""
    if value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


def _csv_download(rows: list[dict], filename: str) -> Response:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(("quantity", "currency", "name", "symbol", "isin"))
    for row in rows:
        writer.writerow((
            row["quantity"],
            _csv_text_cell(row["currency"]),
            _csv_text_cell(row["name"]),
            _csv_text_cell(row["symbol"]),
            _csv_text_cell(row["isin"]),
        ))
    return Response(
        output.getvalue(),
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def create_app(database_path: Path | None = None, source=None) -> Flask:
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      MAX_CONTENT_LENGTH=4096)
    repository = SQLiteRepository(database_path or Path(os.getenv("PORTFOLIO_DB", "data/portfolio.sqlite3")))
    if source is None:
        source = IBPositionSource(BrokerSettings(
            host=os.getenv("IB_HOST", "127.0.0.1"),
            port=int(os.getenv("IB_PORT", "7497")),
            client_id=int(os.getenv("IB_CLIENT_ID", "17")),
        ))
    service = RefreshService(source, repository)

    @app.template_filter("number")
    def number(value):
        if value is None:
            return "—"
        return f"{value:,.4f}".rstrip("0").rstrip(".").translate(str.maketrans({",": ".", ".": ","}))

    @app.template_filter("localtime")
    def localtime(value):
        return datetime.fromisoformat(value).astimezone().strftime("%d.%m.%Y %H:%M:%S %Z")

    @app.template_filter("ibkr_date")
    def ibkr_date(value):
        """Format IBKR dates such as '20261231 23:59:59 US/Eastern' as German dates."""
        try:
            return datetime.strptime((value or "")[:8], "%Y%m%d").strftime("%d.%m.%Y")
        except ValueError:
            return value

    def snapshot_context() -> dict:
        """Snapshot and open-order state shared by pages showing open orders."""
        snapshot = repository.load()
        open_orders = snapshot.open_orders if snapshot else None
        return {
            "snapshot": snapshot,
            "open_orders": open_orders,
            "open_orders_outdated": bool(
                snapshot and open_orders
                and open_orders.fetched_at != snapshot.fetched_at
            ),
        }

    def render_page(template: str, active_tab: str, **context):
        session.setdefault("csrf_token", secrets.token_urlsafe(32))
        return render_template(
            template,
            active_tab=active_tab,
            error=session.pop("error", None),
            **snapshot_context(),
            **context,
        )

    def render_instrument_detail(instrument: dict, form_data: dict, *,
                                 error: str | None = None, success: bool = False):
        """Render the detail page; stocks also list their options and open orders."""
        is_stock = instrument["security_type"] == STOCK_SECURITY_TYPE
        contract_id = instrument["contract_id"]
        return render_template(
            "instrument_detail.html",
            instrument=instrument,
            form_data=form_data,
            metric_labels=METRIC_LABELS,
            error=error,
            success=success,
            is_stock=is_stock,
            option_positions=(
                repository.list_option_positions(contract_id) if is_stock else []
            ),
            related_orders=(
                repository.list_open_orders_for_underlying(contract_id)
                if is_stock else []
            ),
            order_labels=ORDER_LABELS,
            **snapshot_context(),
        )

    @app.get("/")
    def index():
        return render_page(
            "index.html",
            "positions",
            instruments=repository.list_instruments(),
        )

    @app.get("/orders")
    def open_orders():
        return render_page(
            "orders.html",
            "open_orders",
            orders=repository.list_open_orders(),
            order_labels=ORDER_LABELS,
        )

    @app.get("/export/stocks.csv")
    def export_stocks():
        return _csv_download(
            repository.list_stock_positions_for_export(), "aktien.csv"
        )

    @app.get("/export/options.csv")
    def export_options():
        return _csv_download(
            repository.list_option_underlyings_for_export(), "options.csv"
        )

    @app.route("/instruments/<int:contract_id>", methods=["GET", "POST"])
    def instrument_detail(contract_id: int):
        instrument = repository.load_instrument(contract_id)
        if instrument is None:
            abort(404)

        if request.method == "POST":
            expected = session.get("csrf_token")
            if not expected or not secrets.compare_digest(
                expected, request.form.get("csrf_token", "")
            ):
                abort(400)

            form_data = {
                "my_assessment_and_forecast": request.form.get(
                    "my_assessment_and_forecast", ""
                ),
                "most_reliable_metric": request.form.get("most_reliable_metric", ""),
                **{field: request.form.get(field, "") for field in KXV_FIELDS},
                "current_net_margin": request.form.get("current_net_margin", ""),
                "next_net_margin": request.form.get("next_net_margin", ""),
                "stability_earnings": request.form.get("stability_earnings", ""),
                "stability_reported_earnings": request.form.get(
                    "stability_reported_earnings", ""
                ),
                "stability_adjusted_earnings": request.form.get(
                    "stability_adjusted_earnings", ""
                ),
                "stability_operating_cash_flow": request.form.get(
                    "stability_operating_cash_flow", ""
                ),
                "earnings_date": request.form.get("earnings_date", ""),
                "remarks": request.form.get("remarks", ""),
            }
            metric = form_data["most_reliable_metric"] or None
            numeric_values = {}
            stability_values = {}
            error = None
            if metric is not None and metric not in METRIC_LABELS:
                error = "Bitte wähle eine der angezeigten Kennzahlen."
            else:
                for field in KXV_FIELDS:
                    value = form_data[field].strip().replace(",", ".")
                    if not value:
                        numeric_values[field] = None
                        continue
                    try:
                        parsed = Decimal(value)
                    except InvalidOperation:
                        error = "KxV-Werte müssen gültige Zahlen sein."
                        break
                    if not parsed.is_finite():
                        error = "KxV-Werte müssen gültige Zahlen sein."
                        break
                    numeric_values[field] = value

            if error is None:
                for field in NET_MARGIN_FIELDS:
                    value = form_data[field].strip().replace(",", ".")
                    if not value:
                        numeric_values[field] = None
                        continue
                    try:
                        parsed = Decimal(value)
                    except InvalidOperation:
                        error = "Netto-Margen müssen gültige Prozentzahlen sein."
                        break
                    if not parsed.is_finite():
                        error = "Netto-Margen müssen gültige Prozentzahlen sein."
                        break
                    numeric_values[field] = value

            if error is None:
                for field in STABILITY_FIELDS:
                    value = form_data[field].strip().replace(",", ".")
                    if not value:
                        stability_values[field] = None
                        continue
                    try:
                        parsed = Decimal(value)
                    except InvalidOperation:
                        error = "Stabilitätswerte müssen Zahlen zwischen 0 und 1 sein."
                        break
                    if not parsed.is_finite() or not Decimal("0") <= parsed <= Decimal("1"):
                        error = "Stabilitätswerte müssen Zahlen zwischen 0 und 1 sein."
                        break
                    stability_values[field] = value

            earnings_date = form_data["earnings_date"].strip()
            if error is None and earnings_date:
                try:
                    parsed_earnings_date = date.fromisoformat(earnings_date)
                except ValueError:
                    error = "Bitte gib ein gültiges Earnings-Datum ein."
                else:
                    if parsed_earnings_date.isoformat() != earnings_date:
                        error = "Bitte gib ein gültiges Earnings-Datum ein."

            if error:
                return render_instrument_detail(instrument, form_data, error=error), 400

            repository.save_instrument_assessment(
                contract_id,
                my_assessment_and_forecast=form_data["my_assessment_and_forecast"],
                most_reliable_metric=metric,
                my_kxv_reported_earnings_buy=numeric_values[
                    "my_kxv_reported_earnings_buy"
                ],
                my_kxv_adjusted_earnings_buy=numeric_values[
                    "my_kxv_adjusted_earnings_buy"
                ],
                my_kxv_operating_cash_flow_buy=numeric_values[
                    "my_kxv_operating_cash_flow_buy"
                ],
                my_kxv_reported_earnings_sell=numeric_values[
                    "my_kxv_reported_earnings_sell"
                ],
                my_kxv_adjusted_earnings_sell=numeric_values[
                    "my_kxv_adjusted_earnings_sell"
                ],
                my_kxv_operating_cash_flow_sell=numeric_values[
                    "my_kxv_operating_cash_flow_sell"
                ],
                current_net_margin=numeric_values["current_net_margin"],
                next_net_margin=numeric_values["next_net_margin"],
                stability_earnings=stability_values["stability_earnings"],
                stability_reported_earnings=stability_values[
                    "stability_reported_earnings"
                ],
                stability_adjusted_earnings=stability_values[
                    "stability_adjusted_earnings"
                ],
                stability_operating_cash_flow=stability_values[
                    "stability_operating_cash_flow"
                ],
                earnings_date=earnings_date or None,
                remarks=form_data["remarks"],
            )
            session["assessment_saved"] = True
            return redirect(url_for("instrument_detail", contract_id=contract_id), code=303)

        session.setdefault("csrf_token", secrets.token_urlsafe(32))
        form_data = {
            field: instrument[field] or ""
            for field in (
                "my_assessment_and_forecast",
                "most_reliable_metric",
                *KXV_FIELDS,
                *NET_MARGIN_FIELDS,
                *STABILITY_FIELDS,
                "earnings_date",
                "remarks",
            )
        }
        return render_instrument_detail(
            instrument, form_data, success=session.pop("assessment_saved", False),
        )

    @app.post("/refresh")
    def refresh():
        expected = session.get("csrf_token")
        if not expected or not secrets.compare_digest(expected, request.form.get("csrf_token", "")):
            abort(400)
        try:
            service.refresh()
        except Exception:
            app.logger.exception("Portfolio refresh failed")
            session["error"] = ("Der Abruf ist fehlgeschlagen. Der bisherige Datenstand bleibt erhalten. "
                                "Bitte TWS/IB Gateway, API-Port und Client-ID prüfen. Details stehen im Terminal.")
        target = REFRESH_TARGETS.get(request.form.get("return_to", ""), "index")
        return redirect(url_for(target), code=303)

    return app


def main():
    parser = argparse.ArgumentParser(description="Local IBKR portfolio overview")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    create_app().run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
