import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from portfolio.broker import BrokerSettings, IBPositionSource


class FakeIB:
    accounts = ["U123"]
    fail_details = False
    isin = "US0378331005"

    def __init__(self):
        self.disconnected = False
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
        if self.fail_details:
            raise TimeoutError("Incomplete response")
        identifiers = [NS(tag="ISIN", value="US0378331005")] if self.isin else []
        return [NS(longName="Apple Inc.", secIdList=identifiers)]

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
        self.assertTrue(fake.disconnected)

    def test_missing_isin_is_supported(self):
        fake = FakeIB()
        fake.isin = None
        with patch("ib_async.IB", return_value=fake):
            result = IBPositionSource(BrokerSettings()).fetch()
        self.assertIsNone(result.instruments[0].isin)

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

    def test_client_zero_is_rejected(self):
        with self.assertRaises(ValueError):
            BrokerSettings(client_id=0)
