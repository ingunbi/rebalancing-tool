"""도메인 모델. 금액은 모두 Decimal(USD)로 다룹니다."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Position:
    """계좌에 보유 중인 종목."""

    symbol: str
    name: str
    exchange: str  # 주문용 거래소 코드: NASD / NYSE / AMEX
    qty: int
    orderable_qty: int
    avg_price: Decimal
    price: Decimal

    @property
    def value(self) -> Decimal:
        return self.price * self.qty


@dataclass(frozen=True)
class AccountSnapshot:
    """리밸런싱 계산에 필요한 계좌 상태."""

    positions: dict[str, Position]
    cash: Decimal  # 주문에 쓸 수 있는 USD
    cash_note: str = ""  # 현금을 어디서 읽었는지 (화면 표시용)


@dataclass(frozen=True)
class Target:
    symbol: str
    weight: Decimal  # 0.17 = 17%
    label: str = ""
    exchange: str | None = None


@dataclass(frozen=True)
class CashUsage:
    """비교에 포함할 현금: 전부, USD 금액, 백분율 또는 가상 입금액."""

    mode: str = "all"  # all | amount | percent | simulation
    value: Decimal = Decimal("0")


@dataclass(frozen=True)
class Settings:
    band_pct: Decimal = Decimal("0")
    min_trade_usd: Decimal = Decimal("0")
    cash_buffer_usd: Decimal = Decimal("0")
    fee_rate: Decimal = Decimal("0.0025")
    limit_offset_pct: Decimal = Decimal("0.5")
    unmanaged: str = "ignore"  # ignore | sell | require
    cash_source: str = "usd"  # usd | usd+krw (통합증거금 원화 환전분 포함)


@dataclass
class PlanRow:
    symbol: str
    label: str
    exchange: str
    price: Decimal
    qty: int
    target_weight: Decimal
    current_weight: Decimal
    target_qty: int
    trade_qty: int  # +매수 / -매도
    limit_price: Decimal | None = None
    note: str = ""

    @property
    def current_value(self) -> Decimal:
        return self.price * self.qty

    @property
    def post_qty(self) -> int:
        return self.qty + self.trade_qty

    @property
    def side(self) -> Side | None:
        if self.trade_qty > 0:
            return Side.BUY
        if self.trade_qty < 0:
            return Side.SELL
        return None

    @property
    def trade_amount(self) -> Decimal:
        """지정가 기준 거래 금액(수수료 제외)."""
        if not self.trade_qty or self.limit_price is None:
            return Decimal("0")
        return self.limit_price * abs(self.trade_qty)


@dataclass
class Plan:
    rows: list[PlanRow]
    total_value: Decimal  # 관리 대상 종목 평가액 + 현금
    cash: Decimal
    cash_target_weight: Decimal
    est_cash_after: Decimal
    ignored: list[Position] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cash_note: str = ""
    account_cash: Decimal | None = None  # 선택 한도를 적용하기 전 주문가능현금
    reserved_cash: Decimal = Decimal("0")  # 이번 리밸런싱에서 사용하지 않을 고정 현금
    buy_limit: Decimal | None = None  # 지정가와 예상 수수료를 합산한 총매수 한도
    sale_proceeds_only: bool = False
    excluded_buys: dict[str, int] = field(default_factory=dict)
    simulation: bool = False
    price_mode: str = "offset"

    @property
    def sells(self) -> list[PlanRow]:
        return [r for r in self.rows if r.trade_qty < 0]

    @property
    def buys(self) -> list[PlanRow]:
        return [r for r in self.rows if r.trade_qty > 0]

    @property
    def has_trades(self) -> bool:
        return any(r.trade_qty for r in self.rows)

    def post_weight(self, row: PlanRow) -> Decimal:
        if not self.total_value:
            return Decimal("0")
        return row.price * row.post_qty / self.total_value


@dataclass(frozen=True)
class OpenOrder:
    """미체결 주문."""

    order_no: str
    symbol: str
    side: Side
    qty: int
    filled_qty: int
    remaining_qty: int
    price: Decimal
    exchange: str
    date: str | None = None
    time: str = ""


@dataclass(frozen=True)
class ChangeTarget:
    order_no: str
    symbol: str
    side: str
    qty: int
    price: Decimal
    date: str | None
    exchange: str
    branch: str = ""
    order_type: str = "00"


@dataclass(frozen=True)
class OrderResult:
    symbol: str
    side: Side
    qty: int
    limit_price: Decimal
    ok: bool
    order_no: str = ""
    message: str = ""
