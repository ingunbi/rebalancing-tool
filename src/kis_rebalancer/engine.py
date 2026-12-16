"""CLI 와 웹 화면이 같이 쓰는 리밸런싱 실행 단계.

화면 출력이나 사용자 확인은 여기서 하지 않습니다. 각 단계의 결과만 돌려줍니다.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from .broker import Broker
from .models import CashUsage, OpenOrder, OrderResult, Plan, PlanRow, Settings, Side, Target
from .rebalance import PlanError, build_plan, fit_buys_to_cash, limit_price_for, validate_targets

NY = ZoneInfo("America/New_York")


def _cash_budget(account_cash: Decimal, usage: CashUsage | None) -> Decimal:
    if not account_cash.is_finite() or account_cash < 0:
        raise PlanError("주문가능현금은 0 이상의 유한한 금액이어야 합니다.")
    usage = usage or CashUsage()
    if usage.mode not in ("all", "amount", "percent", "simulation"):
        raise PlanError("현금 사용 방식을 확인하세요.")
    if not usage.value.is_finite() or usage.value < 0:
        raise PlanError("현금 사용 값은 0 이상의 유한한 숫자여야 합니다.")
    if usage.mode == "all":
        return account_cash
    if usage.mode == "amount" and usage.value > account_cash:
        raise PlanError(f"사용할 현금 ${usage.value:,.2f}이 주문가능현금 ${account_cash:,.2f}보다 많습니다.")
    if usage.mode == "percent" and usage.value > 100:
        raise PlanError("현금 사용 비율은 0~100% 사이여야 합니다.")
    try:
        amount = account_cash * usage.value / Decimal("100") if usage.mode == "percent" else usage.value
        return amount.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    except InvalidOperation as exc:
        raise PlanError("현금 사용 금액을 계산할 수 없습니다.") from exc


def make_plan(
    broker: Broker,
    targets: list[Target],
    settings: Settings,
    *,
    allow_sell: bool,
    cash_usage: CashUsage | None = None,
    buy_limit: Decimal | None = None,
    price_mode: str = "offset",
) -> Plan:
    """잔고와 시세를 조회해서 계획을 만듭니다. 시세 조회가 실패한 보유 종목은 잔고의 현재가로 계산합니다."""
    if price_mode not in ("offset", "current", "best"):
        raise PlanError("주문 가격 방식을 확인하세요.")
    validate_targets(targets)
    snap = broker.snapshot(cash_reference=targets[0])
    account_cash = snap.cash
    simulation = cash_usage is not None and cash_usage.mode == "simulation"
    if buy_limit == 0:
        cash_usage = CashUsage("amount", Decimal(0))
        buy_limit = None
    sale_proceeds_only = cash_usage is not None and cash_usage.mode in ("amount", "percent") and cash_usage.value == 0
    budget = _cash_budget(account_cash, cash_usage)
    snap = replace(snap, cash=budget)
    prices: dict[str, Decimal] = {}
    exchanges: dict[str, str] = {}
    quote_warnings: list[str] = []
    for t in targets:
        pos = snap.positions.get(t.symbol)
        try:
            price, exchange = broker.quote(t.symbol, (pos.exchange if pos else None) or t.exchange)
            prices[t.symbol], exchanges[t.symbol] = price, exchange
        except Exception as e:
            if pos is None:
                raise PlanError(f"{t.symbol} 시세 조회 실패: {e}") from e
            quote_warnings.append(
                f"{t.symbol} 시세 조회 실패, 잔고 조회의 현재가(${pos.price:,.2f})로 계산했습니다: {e}"
            )

    def order_price(row: PlanRow) -> Decimal:
        price = row.price
        if price_mode == "best":
            try:
                book = broker.best_quote(row.symbol, row.exchange)
                price = Decimal(str(book.get("ask" if row.trade_qty > 0 else "bid")))
                if not price.is_finite() or price <= 0:
                    raise ValueError
            except Exception:
                raise PlanError(
                    f"{row.symbol} 상대 1호가를 확인하지 못했습니다. "
                    "장중에 다시 조회하거나 주문 가격에서 현재가 지정가를 선택해 비교해 주세요."
                ) from None
        limit = limit_price_for(price, row.trade_qty > 0, Decimal(0))
        if limit <= 0:
            raise PlanError(f"{row.symbol} 지정가를 확인할 수 없습니다.")
        return limit

    plan = build_plan(snap, targets, settings, prices=prices, exchanges=exchanges, allow_sell=allow_sell,
                      buy_limit=buy_limit, order_price=None if price_mode == "offset" else order_price)
    plan.account_cash = account_cash
    plan.reserved_cash = Decimal(0) if simulation else account_cash - budget
    plan.sale_proceeds_only = sale_proceeds_only
    plan.simulation = simulation
    plan.price_mode = price_mode
    plan.warnings[:0] = quote_warnings
    return plan


def market_status_note(now: datetime | None = None) -> str | None:
    """미국 정규장(09:30~16:00 ET, 월~금) 밖이면 안내 문구. 휴장일은 판단하지 않습니다."""
    now = (now or datetime.now(NY)).astimezone(NY)
    minutes = now.hour * 60 + now.minute
    if now.weekday() < 5 and 9 * 60 + 30 <= minutes < 16 * 60:
        return None
    return (
        f"지금은 미국 정규장 시간이 아닙니다 (뉴욕 {now:%m/%d %H:%M}). "
        "장외 시간 주문은 거부되거나 체결되지 않을 수 있습니다."
    )


def blocking_orders(broker: Broker, plan: Plan) -> list[OpenOrder]:
    """리밸런싱 대상 종목에 걸린 미체결 주문. 있으면 중복 주문을 막기 위해 실행하지 않습니다."""
    managed = {r.symbol for r in plan.rows}
    return [o for o in broker.open_orders() if o.symbol in managed]


def place_one(broker: Broker, row: PlanRow) -> OrderResult:
    side = Side.BUY if row.trade_qty > 0 else Side.SELL
    return broker.place_order(side, row.symbol, row.exchange, abs(row.trade_qty), row.limit_price)


def pending_among(broker: Broker, order_nos: set[str]) -> list[OpenOrder]:
    """주문번호 중 아직 미체결로 남아 있는 주문."""
    if not order_nos:
        return []
    return [o for o in broker.open_orders() if o.order_no in order_nos]


@dataclass
class BuyChange:
    symbol: str
    before: int
    after: int


def refit_buys(broker: Broker, plan: Plan, settings: Settings) -> tuple[list[PlanRow], Decimal, list[BuyChange]]:
    """매도 후 실제 주문 가능 현금을 다시 조회해서 매수 수량을 맞춥니다.

    돌려주는 값: (주문할 매수 행, 제외 현금을 뺀 사용가능현금, 수량이 바뀐 종목)
    """
    buys = [PlanRow(**{k: getattr(r, k) for k in PlanRow.__dataclass_fields__}) for r in plan.buys]
    if not buys:
        return [], plan.cash, []
    ref = buys[0]
    account_cash = broker.snapshot(cash_reference=Target(ref.symbol, ref.target_weight, exchange=ref.exchange)).cash
    account_cash = _cash_budget(account_cash, None)
    if not plan.reserved_cash.is_finite() or plan.reserved_cash < 0:
        raise PlanError("사용하지 않을 현금은 0 이상의 유한한 금액이어야 합니다.")
    cash = max(account_cash - plan.reserved_cash, Decimal("0"))
    before = {r.symbol: r.trade_qty for r in buys}
    fit_buys_to_cash(buys, cash, plan.total_value, settings, [], buy_limit=plan.buy_limit)
    changes = [BuyChange(r.symbol, before[r.symbol], r.trade_qty) for r in buys if r.trade_qty != before[r.symbol]]
    return [r for r in buys if r.trade_qty > 0], cash, changes


def fit_partial_buys(buys: list[PlanRow], cash: Decimal, total: Decimal, settings: Settings) -> list[PlanRow]:
    """Choose a batch within the available cash and the remaining approved quantities."""
    batch = [replace(row) for row in buys]
    cash_left = fit_buys_to_cash(batch, cash, total, settings, []) - settings.cash_buffer_usd
    # Trimming a higher-priced share can leave enough to restore a cheaper share.
    for approved, row in zip(buys, batch):
        unit_cost = approved.limit_price * (1 + settings.fee_rate)
        extra = min(approved.trade_qty - row.trade_qty, int(max(Decimal(0), cash_left) // unit_cost))
        if extra:
            row.trade_qty += extra
            row.limit_price = approved.limit_price
            cash_left -= extra * unit_cost
    return [row for row in batch if row.trade_qty > 0]


# ---------------------------------------------------------------- 기록


def plan_to_dict(plan: Plan) -> dict:
    return {
        "total_value": str(plan.total_value),
        "cash": str(plan.cash),
        "account_cash": str(plan.account_cash if plan.account_cash is not None else plan.cash),
        "reserved_cash": str(plan.reserved_cash),
        "buy_limit": str(plan.buy_limit) if plan.buy_limit is not None else None,
        "sale_proceeds_only": plan.sale_proceeds_only,
        "excluded_buys": plan.excluded_buys,
        "est_cash_after": str(plan.est_cash_after),
        "rows": [
            {
                "symbol": r.symbol,
                "price": str(r.price),
                "qty": r.qty,
                "target_weight": str(r.target_weight),
                "current_weight": str(r.current_weight),
                "target_qty": r.target_qty,
                "trade_qty": r.trade_qty,
                "limit_price": str(r.limit_price) if r.limit_price else None,
                "note": r.note,
            }
            for r in plan.rows
        ],
        "warnings": plan.warnings,
    }


def result_to_dict(r: OrderResult) -> dict:
    return {**asdict(r), "side": r.side.value, "limit_price": str(r.limit_price)}


def new_log(plan: Plan, **extra) -> dict:
    return {"started_at": datetime.now().isoformat(), **extra, "plan": plan_to_dict(plan)}


def log_path(log_dir: Path | str = "logs") -> Path:
    return Path(log_dir) / f"rebalance-{datetime.now():%Y%m%d-%H%M%S-%f}-{secrets.token_hex(4)}.json"


def write_log(path: Path, log: dict, results: list[OrderResult]) -> Path:
    log["results"] = [result_to_dict(r) for r in results]
    log["updated_at"] = datetime.now().isoformat()
    if log.get("state") in ("running", "awaiting_buys"):
        log.pop("finished_at", None)
    else:
        log["finished_at"] = log["updated_at"]
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(log, ensure_ascii=False, indent=2)
    # 쓰는 도중 중단되어도 직전 기록이 남도록 같은 디렉터리의 임시 파일로 교체합니다.
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            temporary = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
