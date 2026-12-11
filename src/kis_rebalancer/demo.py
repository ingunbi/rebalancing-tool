"""API 키 없이 화면과 흐름을 확인하기 위한 가짜 계좌. 실제 주문은 나가지 않습니다.

가상 보유 수량과 시세로 리밸런싱 계획과 주문 흐름을 확인할 수 있습니다.
주문은 접수 후 몇 초 뒤에 체결된 것으로 처리해서 '체결 대기' 단계를 볼 수 있게 했습니다.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from decimal import Decimal

from .models import AccountSnapshot, OpenOrder, OrderResult, Position, Side, Target
from .rebalance import tick_size

D = Decimal
FEE = D("0.0025")

HOLDINGS = {
    # symbol: (name, exchange, qty, avg_price, price)
    "IEF": ("iShares 7-10 Year Treasury Bond ETF", "NASD", 90, "93.10", "90.24"),
    "IAU": ("iShares Gold Trust", "AMEX", 250, "51.20", "72.34"),
    "SPYM": ("SPDR Portfolio S&P 500 ETF", "AMEX", 142, "70.05", "87.10"),
    "VNQ": ("Vanguard Real Estate ETF", "AMEX", 48, "88.40", "96.23"),
    "VGSH": ("Vanguard Short-Term Treasury ETF", "NASD", 105, "58.30", "57.60"),
    "ASHR": ("Xtrackers Harvest CSI 300 China A-Shares ETF", "AMEX", 100, "26.10", "29.90"),
    "AAPL": ("Apple Inc.", "NASD", 4, "182.00", "228.50"),  # 목표에 없는 종목 예시
}
PRICES = {"QQQ": ("NASD", "512.30"), "GLD": ("AMEX", "246.10"), "VOO": ("AMEX", "548.70")}


@dataclass
class _Order:
    no: str
    side: Side
    symbol: str
    exchange: str
    qty: int
    limit: Decimal
    reserved: Decimal
    fill_at: float
    fee: Decimal = FEE
    name: str = ""


class DemoBroker:
    is_real = False
    is_demo = True
    account_label = "데모 계좌"

    def __init__(self, cash: str = "180.00", fill_delay: float = 4.0, clock=time.monotonic, *,
                 holdings=HOLDINGS, prices=PRICES, default_quote=None):
        self._lock = threading.RLock()
        self._clock = clock
        self.fill_delay = fill_delay
        self.cash = D(cash)
        self._pos = {s: [n, ex, q, D(a), D(p)] for s, (n, ex, q, a, p) in holdings.items()}
        self._prices = prices
        self._default_quote = default_quote
        self._orders: list[_Order] = []
        self._seq = 0

    # 체결 처리: 접수 후 fill_delay 초가 지나면 현재가로 체결 (지정가보다 불리하면 체결 안 함)
    def _settle(self) -> None:
        now = self._clock()
        for o in [o for o in self._orders if o.fill_at <= now]:
            pos = self._pos.get(o.symbol)
            price = pos[4] if pos else self.quote(o.symbol)[0]
            if (o.side is Side.BUY and price > o.limit) or (o.side is Side.SELL and price < o.limit):
                continue
            self._orders.remove(o)
            if o.side is Side.SELL:
                pos[2] -= o.qty
                self.cash += price * o.qty * (1 - o.fee)
            else:
                cost = price * o.qty * (1 + o.fee)
                self.cash += o.reserved - cost
                if pos is None:
                    self._pos[o.symbol] = pos = [o.name or o.symbol, o.exchange, 0, price, price]
                pos[3] = (pos[3] * pos[2] + price * o.qty) / (pos[2] + o.qty)
                pos[2] += o.qty

    def snapshot(self, *, cash_reference: Target | None = None) -> AccountSnapshot:
        with self._lock:
            self._settle()
            reserved_sell = {}
            for o in self._orders:
                if o.side is Side.SELL:
                    reserved_sell[o.symbol] = reserved_sell.get(o.symbol, 0) + o.qty
            positions = {
                s: Position(s, n, ex, q, q - reserved_sell.get(s, 0), avg, price)
                for s, (n, ex, q, avg, price) in self._pos.items()
                if q > 0
            }
            return AccountSnapshot(positions, self.cash.quantize(D("0.01")), "데모 계좌의 가짜 현금입니다.")

    def quote(self, symbol: str, exchange: str | None = None) -> tuple[Decimal, str]:
        with self._lock:
            if symbol in self._pos:
                return self._pos[symbol][4], self._pos[symbol][1]
            if symbol in self._prices:
                ex, p = self._prices[symbol]
                return D(p), ex
            if self._default_quote is not None:
                return self._default_quote
            raise LookupError(f"데모 계좌에 {symbol} 시세가 없습니다.")

    def best_quote(self, symbol: str, exchange: str) -> dict:
        price, _ = self.quote(symbol, exchange)
        tick = tick_size(price)
        return {"bid": max(tick, price - tick), "ask": price + tick}

    def place_order(self, side: Side, symbol: str, exchange: str, qty: int, limit_price: Decimal, *,
                    fee: Decimal = FEE, name: str | None = None) -> OrderResult:
        with self._lock:
            self._settle()
            reserved = D("0")
            if side is Side.BUY:
                reserved = limit_price * qty * (1 + fee)
                if reserved > self.cash:
                    return OrderResult(symbol, side, qty, limit_price, False, message="주문가능금액이 부족합니다.")
                self.cash -= reserved
            else:
                held = self._pos.get(symbol, [None, None, 0])[2]
                selling = sum(o.qty for o in self._orders if o.symbol == symbol and o.side is Side.SELL)
                if qty > held - selling:
                    return OrderResult(symbol, side, qty, limit_price, False, message="주문가능수량이 부족합니다.")
            self._seq += 1
            no = f"D{self._seq:05d}"
            self._orders.append(_Order(no, side, symbol, exchange, qty, limit_price, reserved,
                                       self._clock() + self.fill_delay, fee, name or symbol))
            return OrderResult(symbol, side, qty, limit_price, True, order_no=no, message="데모 주문 접수")

    def open_orders(self) -> list[OpenOrder]:
        with self._lock:
            self._settle()
            return [OpenOrder(o.no, o.symbol, o.side, o.qty, 0, o.qty, o.limit, o.exchange) for o in self._orders]

    def asset_balance(self):
        with self._lock:
            snapshot = self.snapshot()
            # Include reserved buy cash until the purchased shares enter the valuation.
            return snapshot, self.cash + sum(order.reserved for order in self._orders)


@dataclass(frozen=True)
class DemoAccount:
    account_no: str
    product_code: str
    env: str = "demo"
    masked_account: str = DemoBroker.account_label
    is_real: bool = False


class DemoDomesticBroker:
    """Use the demo fill engine with separate positions and cash for each KRW account."""

    def __init__(self, kind, holdings, cash, now, clock=time.monotonic):
        self.book = DemoBroker(cash, fill_delay=2.0, clock=clock, holdings=holdings, prices={},
                               default_quote=(D("10000"), "KRX"))
        self.kind = kind
        self.creds = DemoAccount(kind, "22" if kind == "pension" else "01")
        self.now = now
        self.submitted = {}

    def quote(self, symbol: str, exchange: str | None = None) -> tuple[Decimal, str]:
        return self.book.quote(symbol, exchange)

    def best_quote(self, symbol: str, exchange: str | None = None) -> dict:
        # The demo has one synthetic price, so both sides of the book sit at it.
        price = str(int(self.quote(symbol)[0]))
        return {"bid": price, "bid_qty": "1000", "ask": price, "ask_qty": "1000"}

    def market(self):
        # Synthetic prices are available at any time.
        return None

    def pending(self):
        from .config import ConfigError

        if self.open_orders():
            raise ConfigError("모의 주문이 체결될 때까지 기다린 뒤 다시 비교해 주세요.")

    def buy_capacity(self, row):
        cash = self.book.snapshot().cash
        return cash, int(cash // D(row["limit_price"]))

    def capacity(self, row):
        from .config import ConfigError

        snapshot = self.book.snapshot()
        if row["side"] == "sell":
            holding = snapshot.positions.get(row["symbol"])
            if holding is None or holding.orderable_qty < row["qty"]:
                raise ConfigError("모의 매도 가능 수량이 부족합니다.")
        elif self.buy_capacity(row)[1] < row["qty"]:
            raise ConfigError("모의 주문가능금액이 부족합니다.")

    def submit(self, row, *, fee):
        from .config import ConfigError

        symbol = row["symbol"]
        order = self.book.place_order(Side(row["side"]), symbol, "KRX", row["qty"], D(row["limit_price"]),
                                      fee=fee, name=row["name"])
        if not order.ok:
            raise ConfigError(order.message)
        when = self.now()
        self.submitted[order.order_no] = {**row, "order_no": order.order_no, "date": when.date().isoformat(),
                                          "time": when.strftime("%H%M%S"), "fill_price": str(self.quote(symbol)[0])}
        return order.order_no

    def _pending_numbers(self):
        return {order.order_no for order in self.book.open_orders()}

    def sales_filled(self, kind, sales, day):
        pending = self._pending_numbers()
        return all(row["order_no"] in self.submitted and row["order_no"] not in pending for row in sales)

    def open_orders(self):
        pending = self._pending_numbers()
        return [{**row, "filled_qty": "0", "remaining_qty": str(row["qty"]), "price": row["limit_price"]}
                for number, row in self.submitted.items() if number in pending]

    def executions(self):
        pending = self._pending_numbers()
        return [{**row, "kind": self.kind, "env": "demo", "account": self.creds.masked_account, "currency": "KRW",
                 "order_qty": str(row["qty"]), "filled_qty": str(row["qty"]),
                 "fill_amount": str(D(row["fill_price"]) * row["qty"]), "channel": "데모 주문"}
                for number, row in self.submitted.items() if number not in pending]
