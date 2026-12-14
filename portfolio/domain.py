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
    # IBKR contract ID of the underlying; set for options only.
    underlying_contract_id: int | None = None


@dataclass(frozen=True)
class Position:
    contract_id: int
    quantity: Decimal
    average_cost: Decimal
    market_price: Decimal | None = None
    market_value: Decimal | None = None


@dataclass(frozen=True)
class OpenOrder:
    perm_id: int  # stable IBKR order ID across clients and sessions
    order_id: int
    contract_id: int
    action: str  # BUY, SELL
    total_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    order_type: str  # LMT, STP, STP LMT, MKT, TRAIL, ...
    limit_price: Decimal | None
    aux_price: Decimal | None  # stop or trigger price
    time_in_force: str  # DAY, GTC, GTD, ...
    good_till_date: str
    status: str


@dataclass(frozen=True)
class OpenOrders:
    fetched_at: str
    orders: tuple[OpenOrder, ...]
    skipped_combo_orders: int = 0


@dataclass(frozen=True)
class Snapshot:
    account: str
    fetched_at: str
    positions: tuple[Position, ...]
    instruments: tuple[Instrument, ...] = ()
    # None means the open orders could not be retrieved; keep the stored ones.
    open_orders: OpenOrders | None = None
