import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import patch

from portfolio.broker import BrokerSettings, IBPositionSource


UNSET_DOUBLE = sys.float_info.max


def stock(con_id, symbol, sec_type="STK"):
    return NS(conId=con_id, symbol=symbol, secType=sec_type, currency="USD",
              multiplier="", lastTradeDateOrContractMonth="", right="", strike=0.0)


def trade(contract, perm_id, *, account="U123", action="BUY", quantity=5,
          order_type="LMT", lmt_price=UNSET_DOUBLE, aux_price=UNSET_DOUBLE,
          tif="GTC", good_till_date="", filled=UNSET_DOUBLE, status="Submitted"):
    order = NS(orderId=perm_id % 1000, permId=perm_id, account=account, action=action,
               totalQuantity=quantity, orderType=order_type, lmtPrice=lmt_price,
               auxPrice=aux_price, tif=tif, goodTillDate=good_till_date,
               filledQuantity=filled)
    return NS(contract=contract, order=order, orderStatus=NS(status=status, filled=0.0))


class FakeIB:
    accounts = ["U123"]
    fail_details = False
    fail_orders = False
    isin = "US0378331005"
    under_con_id = 265598
    trades = ()

    def __init__(self):
        self.disconnected = False
        self.detail_requests = []
        self.contract = NS(conId=42, symbol="AAPL", secType="OPT", currency="USD",
                           multiplier="100", lastTradeDateOrContractMonth="20270115",
                           right="P", strike=150)

    async def connectAsync(self, *args, **kwargs):
        assert kwargs["readonly"] is True
        assert kwargs["raiseSyncErrors"] is True

    def managedAccounts(self):
        return self.accounts

    def positions(self, account):
        return [NS(contract=self.contract, position=-2, avgCost=350)]

    def portfolio(self, account):
        return [NS(contract=self.contract, marketPrice=2.5, marketValue=-500)]

    async def reqContractDetailsAsync(self, contract):
        self.detail_requests.append(contract.conId)
        if self.fail_details:
            raise TimeoutError("Incomplete response")
        identifiers = [NS(tag="ISIN", value="US0378331005")] if self.isin else []
        name = "Apple Inc." if contract.symbol == "AAPL" else f"{contract.symbol} Corp."
        return [NS(longName=name, secIdList=identifiers, underConId=self.under_con_id)]

    async def reqAllOpenOrdersAsync(self):
        if self.fail_orders:
            raise TimeoutError("Open orders incomplete")
        return list(self.trades)

    def isConnected(self):
        return True

    def disconnect(self):
        self.disconnected = True


class BrokerTests(unittest.TestCase):
    def test_short_option_cost_is_normalized_and_value_keeps_original_currency(self):
        fake = FakeIB()
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        position = result.positions[0]
        instrument = result.instruments[0]
        self.assertEqual(position.quantity, -2)
        self.assertEqual(str(position.average_cost), "3.5")
        self.assertEqual(position.market_value, -500)
        self.assertEqual(instrument.multiplier, 100)
        self.assertEqual(instrument.currency, "USD")
        self.assertEqual(instrument.name, "Apple Inc.")
        self.assertEqual(instrument.isin, "US0378331005")
        underlying = next(
            item for item in result.instruments if item.contract_id == 265598
        )
        self.assertEqual(underlying.security_type, "STK")
        self.assertEqual(underlying.symbol, "AAPL")
        self.assertEqual(underlying.name, "Apple Inc.")
        self.assertEqual(underlying.isin, "US0378331005")
        self.assertEqual(sorted(fake.detail_requests), [42, 265598])
        self.assertTrue(fake.disconnected)

    def test_multiple_option_positions_resolve_the_same_underlying_once(self):
        fake = FakeIB()
        second_option = NS(
            conId=43,
            symbol="AAPL",
            secType="OPT",
            currency="USD",
            multiplier="100",
            lastTradeDateOrContractMonth="20270115",
            right="C",
            strike=200,
        )
        fake.positions = lambda account: [
            NS(contract=fake.contract, position=-2, avgCost=350),
            NS(contract=second_option, position=1, avgCost=200),
        ]
        fake.portfolio = lambda account: []

        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()

        self.assertEqual(sorted(fake.detail_requests), [42, 43, 265598])
        self.assertEqual(
            sum(item.contract_id == 265598 for item in result.instruments), 1
        )

    def test_known_option_underlying_does_not_trigger_an_extra_details_request(self):
        fake = FakeIB()
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch(
                frozenset({fake.under_con_id})
            )

        self.assertEqual(fake.detail_requests, [42])
        self.assertNotIn(
            fake.under_con_id, {item.contract_id for item in result.instruments}
        )

    def test_missing_isin_is_supported(self):
        fake = FakeIB()
        fake.isin = None
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertIsNone(result.instruments[0].isin)

    def test_option_underlying_contract_id_is_read_from_contract_details(self):
        fake = FakeIB()
        order_only_option = NS(conId=43, symbol="AAPL", secType="OPT", currency="USD",
                               multiplier="100", lastTradeDateOrContractMonth="20270115",
                               right="C", strike=200)
        fake.trades = [
            trade(order_only_option, 1001, lmt_price=4.2),
            trade(stock(7, "MSFT"), 1002, lmt_price=380),
        ]
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        instruments = {i.contract_id: i for i in result.instruments}
        self.assertEqual(instruments[42].underlying_contract_id, 265598)
        self.assertEqual(instruments[43].underlying_contract_id, 265598)
        self.assertIsNone(instruments[7].underlying_contract_id)

    def test_missing_option_underlying_contract_id_maps_to_none(self):
        fake = FakeIB()
        fake.under_con_id = 0
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertIsNone(result.instruments[0].underlying_contract_id)
        self.assertEqual(fake.detail_requests, [42])

    def test_incomplete_fetch_fails_and_disconnects(self):
        fake = FakeIB()
        fake.fail_details = True
        with patch("ib_async.IB", return_value=fake):
            with self.assertRaises(TimeoutError):
                IBPositionSource(BrokerSettings()).fetch()
        self.assertTrue(fake.disconnected)

    def test_multiple_accounts_are_rejected(self):
        fake = FakeIB()
        fake.accounts = ["U123", "U999"]
        with patch("ib_async.IB", return_value=fake):
            with self.assertRaises(ValueError):
                IBPositionSource(BrokerSettings()).fetch()
        self.assertTrue(fake.disconnected)

    def test_open_orders_are_mapped_and_order_only_instruments_added(self):
        fake = FakeIB()
        fake.trades = [
            trade(fake.contract, 1001, action="SELL", quantity=2, lmt_price=3.15,
                  filled=1),
            trade(stock(7, "MSFT"), 1002, quantity=Decimal("0.5"), order_type="STP",
                  lmt_price=0.0, aux_price=400.25, tif="GTD",
                  good_till_date="20261231 23:59:59 US/Eastern", status="PreSubmitted"),
            trade(stock(7, "MSFT"), 1003, quantity=3, lmt_price=380),
        ]
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()

        orders = {order.perm_id: order for order in result.open_orders.orders}
        self.assertEqual(result.open_orders.fetched_at, result.fetched_at)
        self.assertEqual(result.open_orders.skipped_combo_orders, 0)
        self.assertEqual(sorted(orders), [1001, 1002, 1003])
        sell = orders[1001]
        self.assertEqual((sell.contract_id, sell.action, sell.order_type),
                         (42, "SELL", "LMT"))
        self.assertEqual(
            (sell.total_quantity, sell.filled_quantity, sell.remaining_quantity),
            (2, 1, 1),
        )
        self.assertEqual(str(sell.limit_price), "3.15")
        self.assertIsNone(sell.aux_price)
        stop = orders[1002]
        self.assertEqual(stop.total_quantity, Decimal("0.5"))
        self.assertEqual(stop.filled_quantity, 0)
        self.assertIsNone(stop.limit_price)
        self.assertEqual(str(stop.aux_price), "400.25")
        self.assertEqual((stop.time_in_force, stop.good_till_date, stop.status),
                         ("GTD", "20261231 23:59:59 US/Eastern", "PreSubmitted"))
        self.assertEqual([p.contract_id for p in result.positions], [42])
        instruments = {i.contract_id: i for i in result.instruments}
        self.assertEqual(sorted(instruments), [7, 42, 265598])
        self.assertEqual(instruments[7].name, "MSFT Corp.")
        self.assertEqual(instruments[7].multiplier, 1)
        self.assertEqual(sorted(fake.detail_requests), [7, 42, 265598])
        self.assertTrue(fake.disconnected)

    def test_combo_and_foreign_account_orders_are_skipped(self):
        fake = FakeIB()
        fake.trades = [
            trade(stock(0, "AAPL", sec_type="BAG"), 2001, lmt_price=1.5),
            trade(stock(7, "MSFT"), 2002, account="U999", lmt_price=380),
        ]
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertEqual(result.open_orders.orders, ())
        self.assertEqual(result.open_orders.skipped_combo_orders, 1)
        self.assertEqual(
            [i.contract_id for i in result.instruments], [42, 265598]
        )

    def test_failed_order_fetch_keeps_complete_positions(self):
        fake = FakeIB()
        fake.fail_orders = True
        with patch("ib_async.IB", return_value=fake), \
                self.assertLogs("portfolio.broker", level="ERROR"):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertIsNone(result.open_orders)
        self.assertEqual([p.contract_id for p in result.positions], [42])
        self.assertEqual(
            [i.contract_id for i in result.instruments], [42, 265598]
        )
        self.assertTrue(fake.disconnected)

    def test_failed_order_instrument_details_do_not_add_partial_orders(self):
        fake = FakeIB()
        fake.trades = [trade(stock(7, "MSFT"), 3001, lmt_price=380)]
        original = fake.reqContractDetailsAsync

        async def details(contract):
            if contract.conId == 7:
                raise TimeoutError("Incomplete response")
            return await original(contract)

        fake.reqContractDetailsAsync = details
        with patch("ib_async.IB", return_value=fake), \
                self.assertLogs("portfolio.broker", level="ERROR"):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertIsNone(result.open_orders)
        self.assertEqual(
            [i.contract_id for i in result.instruments], [42, 265598]
        )

    def test_client_zero_is_rejected(self):
        with self.assertRaises(ValueError):
            BrokerSettings(client_id=0)
