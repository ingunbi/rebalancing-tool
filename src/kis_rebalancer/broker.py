"""증권사 연동 인터페이스. CLI 는 이 인터페이스에만 의존합니다 (테스트에서는 가짜 구현 사용)."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

from .models import AccountSnapshot, OpenOrder, OrderResult, Side, Target


class Broker(Protocol):
    is_real: bool
    account_label: str

    def snapshot(self, *, cash_reference: Target | None = None) -> AccountSnapshot:
        """보유 종목과 주문 가능한 USD 현금. 빈 계좌의 현금 조회에는 목표 종목을 사용합니다."""
        ...

    def quote(self, symbol: str, exchange: str | None = None) -> tuple[Decimal, str]:
        """(현재가, 주문용 거래소 코드). exchange 가 없으면 자동 판별."""
        ...

    def best_quote(self, symbol: str, exchange: str) -> dict:
        """주문용 거래소의 매수·매도 1호가."""
        ...

    def place_order(self, side: Side, symbol: str, exchange: str, qty: int, limit_price: Decimal) -> OrderResult:
        """지정가 주문. 실패해도 예외 대신 ok=False 로 돌려줍니다."""
        ...

    def open_orders(self) -> list[OpenOrder]:
        """미체결 주문 목록."""
        ...
