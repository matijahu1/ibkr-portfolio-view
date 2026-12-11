"""Read-only ib_async adapter. No order submission or binding is performed."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from .domain import Instrument, Position, Snapshot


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


class IBPositionSource:
    def __init__(self, settings: BrokerSettings):
        self.settings = settings

    def fetch(self) -> Snapshot:
        return asyncio.run(self._fetch())

    async def _fetch(self) -> Snapshot:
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
            positions = ib.positions(account)
            portfolio = {item.contract.conId: item for item in ib.portfolio(account)}
            result = []
            instruments = []
            for item in positions:
                if not item.position:
                    continue
                contract = item.contract
                details = await asyncio.wait_for(
                    ib.reqContractDetailsAsync(contract), settings.timeout)
                contract_details = details[0] if details else None
                name = contract_details.longName if contract_details else contract.symbol
                isin = None
                if contract_details:
                    isin = next(
                        (
                            identifier.value.strip()
                            for identifier in (contract_details.secIdList or [])
                            if identifier.tag == "ISIN" and identifier.value.strip()
                        ),
                        None,
                    )
                multiplier = decimal_value(contract.multiplier or 1)
                if multiplier <= 0:
                    raise ValueError("Invalid contract multiplier.")
                valuation = portfolio.get(contract.conId)
                instruments.append(Instrument(
                    contract_id=contract.conId,
                    name=name or contract.symbol,
                    symbol=contract.symbol,
                    security_type=contract.secType,
                    currency=contract.currency,
                    expiry=contract.lastTradeDateOrContractMonth,
                    right=contract.right,
                    strike=decimal_value(contract.strike),
                    multiplier=multiplier,
                    isin=isin,
                ))
                result.append(Position(
                    contract_id=contract.conId,
                    quantity=decimal_value(item.position),
                    average_cost=decimal_value(item.avgCost) / multiplier,
                    market_price=decimal_value(valuation.marketPrice) if valuation else None,
                    market_value=decimal_value(valuation.marketValue) if valuation else None,
                ))
            if not ib.isConnected():
                raise ConnectionError("IBKR disconnected during the refresh.")
            return Snapshot(
                account,
                datetime.now(timezone.utc).isoformat(),
                tuple(result),
                tuple(instruments),
            )
        finally:
            ib.disconnect()
