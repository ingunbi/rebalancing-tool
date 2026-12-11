"""Review and submit a price change or cancellation of an open order."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import secrets

from .config import ConfigError
from .engine import write_log
from .kis_client import KISError
from .models import ChangeTarget

TTL = 180


@dataclass(frozen=True)
class Ticket:
    kind: str
    identity: str
    target: ChangeTarget
    action: str
    price: Decimal | None
    expires: float


class OrderChanges:
    def __init__(self, directory, clock, context, guard, on_amended=None):
        self.directory = Path(directory)
        self.clock = clock
        self.context = context
        self.guard = guard
        # 정정은 새 주문번호를 받습니다. 이 매도를 기다리는 자동 매수가 새 번호도 따라가게 알립니다.
        self.on_amended = on_amended
        self.tickets: dict[str, Ticket] = {}

    def _journal(self, identity, target):
        key = (identity, target.order_no, target.symbol, target.side, target.date, target.exchange, target.branch)
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        return self.directory / (digest + ".json")

    def _check_previous(self, identity, target):
        try:
            previous = json.loads(self._journal(identity, target).read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            raise ConfigError("정정·취소 기록을 확인하지 못했습니다.") from exc
        if (previous["qty"], Decimal(previous["price"])) != (target.qty, target.price):
            return
        if previous["state"] in ("submitting", "unknown"):
            raise ConfigError("이 주문의 이전 정정·취소 접수 여부를 한투에서 확인해 주세요.")
        if previous["state"] == "accepted":
            raise ConfigError("이 주문의 변경이 이미 접수됐습니다. 미체결 목록을 새로고침해 주세요.")

    @staticmethod
    def _order_ref(data):
        order_no, symbol = data.get("order_no"), data.get("symbol")
        if not isinstance(order_no, str) or not re.fullmatch(r"[0-9]{1,20}", order_no):
            raise ConfigError("미체결 목록에서 주문을 다시 선택해 주세요.")
        if not isinstance(symbol, str) or not symbol or len(symbol) > 24:
            raise ConfigError("미체결 목록에서 종목을 다시 선택해 주세요.")
        return order_no, symbol

    def quote(self, kind, data):
        """정정할 주문의 현재 1호가. 매도는 매수 1호가, 매수는 매도 1호가가 바로 체결되는 가격입니다."""
        order_no, symbol = self._order_ref(data)
        broker, _ = self.context(kind)
        target = broker.change_target(order_no, symbol, data.get("date"))
        raw = broker.best_quote(target.symbol, target.exchange)
        book = {}
        for side in ("bid", "ask"):
            try:
                price, qty = Decimal(str(raw.get(side))), Decimal(str(raw.get(side + "_qty") or "0"))
                valid = price.is_finite() and price > 0 and qty.is_finite() and qty >= 0
            except (InvalidOperation, ValueError):
                valid = False
            book[side] = {"price": str(price), "qty": str(int(qty))} if valid else None
        best = book["bid" if target.side == "sell" else "ask"]
        if best is None:
            raise ConfigError("상대 호가를 확인하지 못했습니다. 장중에 다시 시도해 주세요.")
        return {**book, "price": best["price"], "qty_at_price": best["qty"], "side": target.side,
                "market_order": kind != "us"}

    def prepare(self, kind, data):
        action = data.get("action")
        if action not in ("amend", "market", "cancel"):
            raise ConfigError("가격 정정, 시장가 정정 또는 취소를 선택해 주세요.")
        order_no, symbol = self._order_ref(data)
        broker, identity = self.context(kind)
        target = broker.change_target(order_no, symbol, data.get("date"))
        if str(target.qty) != str(data.get("remaining_qty")) or target.price != self._number(data.get("old_price")):
            raise ConfigError("미체결 수량 또는 가격이 바뀌었습니다. 목록을 새로고침해 주세요.")
        if action == "market":
            if kind == "us":
                raise ConfigError("미국주식은 시장가 정정을 지원하지 않습니다. 상대 1호가로 지정가를 정정해 주세요.")
            if target.order_type != "00" or target.price <= 0:
                raise ConfigError("지정가 주문만 시장가로 정정할 수 있습니다.")
        price = self._number(data.get("price")) if action == "amend" else None
        if price is not None:
            if target.order_type != "00" or target.price <= 0:
                raise ConfigError("지정가 주문만 가격을 정정할 수 있습니다.")
            unit = Decimal("1") if kind != "us" else Decimal("0.01" if price >= 1 else "0.0001")
            if price <= 0 or price % unit or price == target.price:
                raise ConfigError("현재 주문가와 다른 유효한 지정가를 입력해 주세요.")
        self.guard(kind, identity, target, action)
        self._check_previous(identity, target)
        self.tickets = {key: value for key, value in self.tickets.items() if value.expires > self.clock()}
        ticket_id = secrets.token_hex(16)
        self.tickets[ticket_id] = Ticket(kind, identity, target, action, price, self.clock() + TTL)
        return {"ticket_id": ticket_id}

    def execute(self, kind, data):
        token = data.get("ticket_id")
        if not isinstance(token, str) or data.get("confirm") is not True:
            raise ConfigError("정정·취소 내용을 확인해 주세요.")
        ticket = self.tickets.pop(token, None)
        if not ticket or ticket.kind != kind or ticket.expires <= self.clock():
            raise ConfigError("확인이 만료되었습니다. 미체결 목록에서 다시 선택해 주세요.")
        broker, identity = self.context(kind)
        if identity != ticket.identity:
            raise ConfigError("계좌가 바뀌었습니다. 미체결 목록에서 다시 선택해 주세요.")
        expected = ticket.target
        target = broker.change_target(expected.order_no, expected.symbol, expected.date)
        if target != expected:
            raise ConfigError("미체결 수량 또는 가격이 바뀌었습니다. 목록을 새로고침해 주세요.")
        self.guard(kind, identity, target, ticket.action)
        self._check_previous(identity, target)
        path = self._journal(identity, target)
        label = {"amend": "가격 정정", "market": "시장가 정정", "cancel": "취소"}[ticket.action]
        record = {"state": "submitting", "kind": kind, "symbol": target.symbol,
                  "order_no": target.order_no, "qty": target.qty, "price": str(target.price),
                  "new_price": str(ticket.price) if ticket.price is not None else None, "action": ticket.action}
        write_log(path, record, [])
        try:
            if ticket.action == "market":
                receipt = broker.change_order(target, None, market=True)
            else:
                receipt = broker.change_order(target, ticket.price)
        except KISError as exc:
            if exc.msg_cd.startswith("APBK"):
                record.update(state="rejected", message=f"한투에서 {label}을 거절했습니다 ({exc.msg_cd}).")
            else:
                record.update(state="unknown", message=f"{label} 접수 여부를 확인하지 못했습니다. 미체결 목록과 한투 주문 내역을 확인해 주세요.")
        except Exception:
            record.update(state="unknown", message=f"{label} 접수 여부를 확인하지 못했습니다. 미체결 목록과 한투 주문 내역을 확인해 주세요.")
        else:
            record.update(state="accepted", receipt=receipt, message=f"{target.symbol} {target.qty}주 {label} 접수 · 주문번호 {receipt}")
        write_log(path, record, [])
        if record["state"] == "accepted" and ticket.action != "cancel" and self.on_amended:
            self.on_amended(kind, identity, target, receipt)
        return {key: record[key] for key in ("state", "message", "qty")}

    @staticmethod
    def _number(value):
        try:
            amount = Decimal(str(value))
            if not amount.is_finite() or amount < 0 or amount > 10**9:
                raise ValueError
            return amount
        except (InvalidOperation, ValueError) as exc:
            raise ConfigError("주문 가격을 확인해 주세요.") from exc
