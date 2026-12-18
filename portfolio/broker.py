"""Read-only ib_async adapter. No order submission, modification or binding is performed."""

import asyncio
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from .domain import Instrument, OpenOrder, OpenOrders, Position, Snapshot

logger = logging.getLogger(__name__)

# ib_async marks numeric order fields without a value with the largest float.
UNSET_DOUBLE = Decimal(str(sys.float_info.max))
COMBO_SECURITY_TYPE = "BAG"
OPTION_SECURITY_TYPE = "OPT"


@dataclass(frozen=True)
class BrokerSettings:
    host: str = "127.0.0.1"
    port: int = 7497
    client_id: int = 17
    timeout: float = 15

    def __post_init__(self):
        if self.client_id <= 0:
            raise ValueError("Use a positive client ID to avoid binding manual orders.")


def decimal_value(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("IBKR returned a non-finite numeric value.")
    return result


def optional_order_value(value) -> Decimal | None:
    """Return None for unset order fields instead of a sentinel value."""
    if value is None or value == "":
        return None
    result = decimal_value(value)
    return None if result >= UNSET_DOUBLE else result


def optional_price(value) -> Decimal | None:
    """IBKR reports unused price fields as unset or zero."""
    result = optional_order_value(value)
    return None if result == 0 else result


class IBPositionSource:
    def __init__(self, settings: BrokerSettings):
        self.settings = settings

    def fetch(
        self, known_stock_contract_ids: frozenset[int] = frozenset()
    ) -> Snapshot:
        return asyncio.run(self._fetch(known_stock_contract_ids))

    async def _fetch(
        self, known_stock_contract_ids: frozenset[int]
    ) -> Snapshot:
        from ib_async import IB, StartupFetch

        ib = IB()
        settings = self.settings
        try:
            await ib.connectAsync(settings.host, settings.port,
                                  clientId=settings.client_id, timeout=settings.timeout,
                                  readonly=True, raiseSyncErrors=True,
                                  fetchFields=StartupFetch.ACCOUNT_UPDATES)
            accounts = ib.managedAccounts()
            if len(accounts) != 1:
                raise ValueError("Exactly one accessible IBKR account is required.")
            account = accounts[0]
            instruments: dict[int, Instrument] = {}
            positions = await self._fetch_positions(ib, account, instruments)
            self._ensure_connected(ib)
            await self._fetch_missing_underlyings(
                ib, positions, instruments, known_stock_contract_ids
            )
            self._ensure_connected(ib)
            open_orders = await self._fetch_open_orders_or_none(ib, account, instruments)
            fetched_at = datetime.now(timezone.utc).isoformat()
            return Snapshot(
                account,
                fetched_at,
                positions,
                tuple(instruments.values()),
                OpenOrders(fetched_at, *open_orders) if open_orders is not None else None,
            )
        finally:
            ib.disconnect()

    @staticmethod
    def _ensure_connected(ib) -> None:
        if not ib.isConnected():
            raise ConnectionError("IBKR disconnected during the refresh.")

    async def _fetch_positions(self, ib, account: str,
                               instruments: dict[int, Instrument]) -> tuple[Position, ...]:
        portfolio = {item.contract.conId: item for item in ib.portfolio(account)}
        result = []
        for item in ib.positions(account):
            if not item.position:
                continue
            contract = item.contract
            instrument = await self._instrument(ib, contract, instruments)
            valuation = portfolio.get(contract.conId)
            result.append(Position(
                contract_id=contract.conId,
                quantity=decimal_value(item.position),
                average_cost=decimal_value(item.avgCost) / instrument.multiplier,
                market_price=decimal_value(valuation.marketPrice) if valuation else None,
                market_value=decimal_value(valuation.marketValue) if valuation else None,
            ))
        return tuple(result)

    async def _fetch_missing_underlyings(
        self,
        ib,
        positions: tuple[Position, ...],
        instruments: dict[int, Instrument],
        known_stock_contract_ids: frozenset[int],
    ) -> None:
        from ib_async import Contract

        options_by_underlying: dict[int, Instrument] = {}
        for position in positions:
            option = instruments[position.contract_id]
            underlying_id = option.underlying_contract_id
            if option.security_type != OPTION_SECURITY_TYPE or underlying_id is None:
                continue
            if underlying_id in known_stock_contract_ids:
                continue
            existing = instruments.get(underlying_id)
            if existing is not None:
                if existing.security_type != "STK":
                    raise ValueError(
                        f"Underlying contract {underlying_id} is not a stock."
                    )
                continue
            options_by_underlying.setdefault(underlying_id, option)

        for underlying_id, option in sorted(options_by_underlying.items()):
            contract = Contract(
                conId=underlying_id,
                secType="STK",
                symbol=option.symbol,
                exchange="SMART",
                currency=option.currency,
            )
            await self._instrument(
                ib, contract, instruments, require_details=True
            )

    async def _fetch_open_orders_or_none(
        self, ib, account: str, instruments: dict[int, Instrument]
    ) -> tuple[tuple[OpenOrder, ...], int] | None:
        """Positions stay valid when open orders fail; keep the stored orders then."""
        order_instruments = dict(instruments)
        try:
            result = await self._fetch_open_orders(ib, account, order_instruments)
            self._ensure_connected(ib)
        except Exception:
            logger.exception("Open order retrieval failed; positions are still saved.")
            return None
        instruments.update(order_instruments)
        return result

    async def _fetch_open_orders(
        self, ib, account: str, instruments: dict[int, Instrument]
    ) -> tuple[tuple[OpenOrder, ...], int]:
        # reqAllOpenOrders reads orders of all clients without binding them.
        trades = await asyncio.wait_for(ib.reqAllOpenOrdersAsync(), self.settings.timeout)
        orders = []
        skipped_combo_orders = 0
        for trade in trades:
            contract, order = trade.contract, trade.order
            if order.account and order.account != account:
                continue
            if contract.secType == COMBO_SECURITY_TYPE or not contract.conId:
                skipped_combo_orders += 1
                continue
            await self._instrument(ib, contract, instruments)
            orders.append(self._open_order(trade))
        return tuple(orders), skipped_combo_orders

    @staticmethod
    def _open_order(trade) -> OpenOrder:
        order = trade.order
        total = decimal_value(order.totalQuantity)
        filled = optional_order_value(order.filledQuantity)
        if filled is None:
            filled = decimal_value(trade.orderStatus.filled or 0)
        return OpenOrder(
            perm_id=order.permId,
            order_id=order.orderId,
            contract_id=trade.contract.conId,
            action=order.action,
            total_quantity=total,
            filled_quantity=filled,
            remaining_quantity=total - filled,
            order_type=order.orderType,
            limit_price=optional_price(order.lmtPrice),
            aux_price=optional_price(order.auxPrice),
            time_in_force=order.tif,
            good_till_date=order.goodTillDate,
            status=trade.orderStatus.status,
        )

    async def _instrument(self, ib, contract,
                          instruments: dict[int, Instrument], *,
                          require_details: bool = False) -> Instrument:
        """Request contract details once per contract and cache the result."""
        if contract.conId in instruments:
            return instruments[contract.conId]
        details = await asyncio.wait_for(
            ib.reqContractDetailsAsync(contract), self.settings.timeout)
        contract_details = details[0] if details else None
        if require_details and contract_details is None:
            raise LookupError(
                f"IBKR returned no details for underlying contract {contract.conId}."
            )
        name = contract_details.longName if contract_details else contract.symbol
        multiplier = decimal_value(contract.multiplier or 1)
        if multiplier <= 0:
            raise ValueError("Invalid contract multiplier.")
        instrument = Instrument(
            contract_id=contract.conId,
            name=name or contract.symbol,
            symbol=contract.symbol,
            security_type=contract.secType,
            currency=contract.currency,
            expiry=contract.lastTradeDateOrContractMonth,
            right=contract.right,
            strike=decimal_value(contract.strike),
            multiplier=multiplier,
            isin=self._isin(contract_details),
            underlying_contract_id=self._underlying_contract_id(contract, contract_details),
        )
        instruments[contract.conId] = instrument
        return instrument

    @staticmethod
    def _underlying_contract_id(contract, contract_details) -> int | None:
        """Link options to their underlying; IBKR reports a missing value as 0."""
        if contract.secType != OPTION_SECURITY_TYPE or not contract_details:
            return None
        return getattr(contract_details, "underConId", 0) or None

    @staticmethod
    def _isin(contract_details) -> str | None:
        if not contract_details:
            return None
        return next(
            (
                identifier.value.strip()
                for identifier in (contract_details.secIdList or [])
                if identifier.tag == "ISIN" and identifier.value.strip()
            ),
            None,
        )
