"""Broker-independent snapshot values; monetary amounts retain their currency."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Instrument:
    contract_id: int  # internal IBKR ID for a financial instrument
    name: str
    symbol: str
    security_type: str    # STK (Stock), OPT (Option)
    currency: str
    expiry: str = ""
    right: str = ""
    strike: Decimal = Decimal("0")
    multiplier: Decimal = Decimal("1")
    isin: str | None = None


@dataclass(frozen=True)
class Position:
    contract_id: int
    quantity: Decimal
    average_cost: Decimal
    market_price: Decimal | None = None
    market_value: Decimal | None = None


@dataclass(frozen=True)
class Snapshot:
    account: str
    fetched_at: str
    positions: tuple[Position, ...]
    instruments: tuple[Instrument, ...] = ()
