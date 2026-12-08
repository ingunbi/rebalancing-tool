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


class DemoBroker:
    is_real = False
    is_demo = True
    account_label = "데모 계좌"

    def __init__(self, cash: str = "180.00", fill_delay: float = 4.0, clock=time.monotonic):
        self._lock = threading.RLock()
        self._clock = clock
        self.fill_delay = fill_delay
        self.cash = D(cash)
        self._pos = {s: [n, ex, q, D(a), D(p)] for s, (n, ex, q, a, p) in HOLDINGS.items()}
        self._orders: list[_Order] = []
        self._seq = 0

    # 체결 처리: 접수 후 fill_delay 초가 지나면 현재가로 체결 (지정가보다 불리하면 체결 안 함)
    def _settle(self) -> None:
        now = self._clock()
        for o in [o for o in self._orders if o.fill_at <= now]:
            pos = self._pos.get(o.symbol)
            price = pos[4] if pos else self._price(o.symbol)
            if (o.side is Side.BUY and price > o.limit) or (o.side is Side.SELL and price < o.limit):
                continue
            self._orders.remove(o)
            if o.side is Side.SELL:
                pos[2] -= o.qty
                self.cash += price * o.qty * (1 - FEE)
            else:
                cost = price * o.qty * (1 + FEE)
                self.cash += o.reserved - cost
                if pos is None:
                    ex, p = PRICES[o.symbol]
                    self._pos[o.symbol] = pos = [o.symbol, ex, 0, D(p), D(p)]
                pos[3] = (pos[3] * pos[2] + price * o.qty) / (pos[2] + o.qty)
                pos[2] += o.qty

    def _price(self, symbol: str) -> Decimal:
        if symbol in self._pos:
            return self._pos[symbol][4]
        return D(PRICES[symbol][1])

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
            if symbol in PRICES:
                ex, p = PRICES[symbol]
                return D(p), ex
            raise LookupError(f"데모 계좌에 {symbol} 시세가 없습니다.")

    def place_order(self, side: Side, symbol: str, exchange: str, qty: int, limit_price: Decimal) -> OrderResult:
        with self._lock:
            self._settle()
            reserved = D("0")
            if side is Side.BUY:
                reserved = limit_price * qty * (1 + FEE)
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
            self._orders.append(_Order(no, side, symbol, exchange, qty, limit_price, reserved, self._clock() + self.fill_delay))
            return OrderResult(symbol, side, qty, limit_price, True, order_no=no, message="데모 주문 접수")

    def open_orders(self) -> list[OpenOrder]:
        with self._lock:
            self._settle()
            return [OpenOrder(o.no, o.symbol, o.side, o.qty, 0, o.qty, o.limit, o.exchange) for o in self._orders]
