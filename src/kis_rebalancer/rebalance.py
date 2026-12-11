"""리밸런싱 계산.

목표 수량을 정하는 계산은 다음과 같습니다.
    목표금액 = 총평가액 × 목표비율
    목표수량 = 반올림(목표금액 ÷ 현재가)
    거래수량 = 목표수량 − 보유수량
여기에 더해 매수 금액이 (현금 + 매도대금)을 넘으면, 목표 비중에서 가장 덜 벗어나는
종목부터 한 주씩 매수 수량을 줄여서 현금 안에서 주문이 끝나도록 맞춥니다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from .models import AccountSnapshot, Plan, PlanRow, Settings, Target

ONE = Decimal("1")
ZERO = Decimal("0")
WEIGHT_EPS = Decimal("0.000001")


class PlanError(ValueError):
    pass


def tick_size(price: Decimal) -> Decimal:
    """미국 주식 호가 단위: $1 이상은 0.01, 미만은 0.0001."""
    return Decimal("0.01") if price >= ONE else Decimal("0.0001")


def limit_price_for(price: Decimal, buy: bool, offset_pct: Decimal) -> Decimal:
    offset = offset_pct / Decimal("100")
    raw = price * (ONE + offset) if buy else price * (ONE - offset)
    tick = tick_size(raw)
    return raw.quantize(tick, rounding=ROUND_CEILING if buy else ROUND_FLOOR)


def _round_half_up(x: Decimal) -> int:
    return int(x.quantize(ONE, rounding=ROUND_HALF_UP))


def validate_targets(targets: list[Target]) -> Decimal:
    """목표 비중을 검사하고 현금 목표 비중을 돌려줍니다."""
    if not targets:
        raise PlanError("목표 종목이 하나도 없습니다.")
    seen: set[str] = set()
    for t in targets:
        symbol = t.symbol.strip().upper()
        if not symbol:
            raise PlanError("목표 종목의 종목코드가 비어 있습니다.")
        if symbol in seen:
            raise PlanError(f"목표 종목이 중복되었습니다: {t.symbol}")
        seen.add(symbol)
        if not t.weight.is_finite() or t.weight < 0:
            raise PlanError(f"{t.symbol} 비중은 0 이상의 유한한 숫자여야 합니다: {t.weight}")
    total = sum((t.weight for t in targets), ZERO)
    if total > ONE + WEIGHT_EPS:
        raise PlanError(f"목표 비중 합계가 100%를 넘습니다: {total * 100:.3f}%")
    return max(ONE - total, ZERO)


def build_plan(
    snapshot: AccountSnapshot,
    targets: list[Target],
    settings: Settings,
    *,
    prices: Mapping[str, Decimal] | None = None,
    exchanges: Mapping[str, str] | None = None,
    allow_sell: bool = True,
    buy_limit: Decimal | None = None,
    order_price: Callable[[PlanRow], Decimal] | None = None,
) -> Plan:
    """
    prices: 최신 시세 (없으면 잔고 조회의 현재가 사용). 보유하지 않은 목표 종목은 필수.
    exchanges: 보유하지 않은 목표 종목의 주문용 거래소 코드.
    allow_sell: False 이면 매수만 합니다 (예: 추가 입금분만 비중에 맞춰 넣고 싶을 때).
    order_price: 별도 가격 방식을 선택했을 때 적용할 지정가 결정 함수.
    """
    prices = prices or {}
    exchanges = exchanges or {}
    cash_weight = validate_targets(targets)
    if not snapshot.cash.is_finite() or snapshot.cash < 0:
        raise PlanError("주문가능현금은 0 이상의 유한한 금액이어야 합니다.")
    warnings: list[str] = []

    weights: dict[str, Decimal] = {t.symbol: t.weight for t in targets}
    labels: dict[str, str] = {t.symbol: t.label for t in targets}

    target_symbols = set(weights)
    ignored = [p for s, p in snapshot.positions.items() if s not in target_symbols]
    if ignored and settings.unmanaged == "require":
        raise PlanError("모든 보유 종목을 목표 목록에 포함해 주세요. 정리할 종목의 비중은 0%로 지정하세요.")
    if settings.unmanaged == "sell":
        for p in ignored:
            weights[p.symbol] = ZERO
            labels[p.symbol] = "(목표 외 종목)"
        ignored = []

    rows: list[PlanRow] = []
    for symbol, weight in weights.items():
        pos = snapshot.positions.get(symbol)
        price = prices.get(symbol) or (pos.price if pos else None)
        exchange = (pos.exchange if pos else None) or exchanges.get(symbol) or ""
        if price is None or not price.is_finite() or price <= 0:
            raise PlanError(f"{symbol} 현재가를 알 수 없습니다.")
        rows.append(
            PlanRow(
                symbol=symbol,
                label=labels.get(symbol, ""),
                exchange=exchange,
                price=price,
                qty=pos.qty if pos else 0,
                target_weight=weight,
                current_weight=ZERO,
                target_qty=0,
                trade_qty=0,
            )
        )

    total = sum((r.current_value for r in rows), ZERO) + snapshot.cash
    if total <= 0:
        raise PlanError("평가금액과 현금이 모두 0 입니다.")

    for r in rows:
        pos = snapshot.positions.get(r.symbol)
        r.current_weight = r.current_value / total
        r.target_qty = _round_half_up(total * r.target_weight / r.price)
        trade = r.target_qty - r.qty
        drift_pct = abs(r.current_weight - r.target_weight) * 100

        if trade and drift_pct < settings.band_pct:
            trade, r.note = 0, f"허용 범위({settings.band_pct}%p) 이내"
        if trade < 0 and not allow_sell:
            trade, r.note = 0, "매도 제외 모드"
        if trade < 0 and pos and -trade > pos.orderable_qty:
            trade = -pos.orderable_qty
            r.note = f"주문가능수량({pos.orderable_qty}주)으로 제한"
        if trade and abs(trade) * r.price < settings.min_trade_usd:
            trade, r.note = 0, f"최소 거래금액(${settings.min_trade_usd}) 미만"
        if trade and not r.exchange:
            trade, r.note = 0, "거래소를 알 수 없어 주문 불가"
            warnings.append(f"{r.symbol}: 거래소를 확인할 수 없습니다. targets.yaml 에 exchange 를 지정하세요.")

        r.trade_qty = trade
        if trade:
            r.limit_price = order_price(r) if order_price else limit_price_for(r.price, trade > 0, settings.limit_offset_pct)

    requested_buys = {row.symbol: row.trade_qty for row in rows if row.trade_qty > 0}
    est_cash_after = fit_buys_to_cash(rows, snapshot.cash, total, settings, warnings, buy_limit=buy_limit)
    excluded_buys = {row.symbol: requested_buys[row.symbol] - row.trade_qty
                     for row in rows if row.symbol in requested_buys and row.trade_qty < requested_buys[row.symbol]}

    return Plan(
        rows=rows,
        total_value=total,
        cash=snapshot.cash,
        cash_target_weight=cash_weight,
        est_cash_after=est_cash_after,
        ignored=ignored,
        warnings=warnings,
        cash_note=snapshot.cash_note,
        account_cash=snapshot.cash,
        buy_limit=buy_limit,
        excluded_buys=excluded_buys,
    )


def _buy_cost(r: PlanRow, fee: Decimal) -> Decimal:
    return r.limit_price * r.trade_qty * (ONE + fee) if r.trade_qty > 0 and r.limit_price else ZERO


def _sell_proceeds(r: PlanRow, fee: Decimal) -> Decimal:
    return r.limit_price * -r.trade_qty * (ONE - fee) if r.trade_qty < 0 and r.limit_price else ZERO


def affordable_buys(requests, budget, fee):
    """Allocate shared cash to whole shares within each requested quantity."""
    units = {symbol: price * (1 + fee) for symbol, (_, price) in requests.items()}
    cost = sum((qty * units[symbol] for symbol, (qty, _) in requests.items()), ZERO)
    if cost <= budget:
        return {symbol: qty for symbol, (qty, _) in requests.items()}
    quantities = {symbol: int(qty * budget / cost) for symbol, (qty, _) in requests.items()}
    remaining = budget - sum(qty * units[symbol] for symbol, qty in quantities.items())
    priority = sorted(requests, key=lambda symbol: (requests[symbol][0] - quantities[symbol]) * units[symbol], reverse=True)
    for symbol in priority:
        extra = min(requests[symbol][0] - quantities[symbol], int(remaining // units[symbol]))
        quantities[symbol] += extra
        remaining -= extra * units[symbol]
    return quantities


def _cash_trim_prefix(rows: list[PlanRow], shortfall: Decimal, total: Decimal, fee: Decimal) -> dict[str, int]:
    # Each successive trim for a row increases its marginal squared-error penalty
    # by twice its price squared. Find a prefix of the same penalty order without
    # visiting every share, then let the greedy loop finish and break any ties.
    buys = [row for row in rows if row.trade_qty > 0]
    if not buys or shortfall <= min(row.limit_price * (ONE + fee) for row in buys) * 10000:
        return {}
    steps = {}
    for row in buys:
        distance = row.price * row.post_qty - total * row.target_weight
        penalty = row.price * (row.price - 2 * distance)
        increment = 2 * row.price * row.price
        unit_cost = row.limit_price * (ONE + fee)
        steps[row.symbol] = (penalty, increment, row.trade_qty, unit_cost)
    first_trim_order = sorted(steps, key=lambda symbol: steps[symbol][0])
    if shortfall >= sum((count * unit for _, _, count, unit in steps.values()), ZERO):
        return {symbol: steps[symbol][2] for symbol in first_trim_order}

    lower = min(penalty for penalty, _, _, _ in steps.values())
    upper = max(penalty + count * increment for penalty, increment, count, _ in steps.values())
    prefix = {}
    for _ in range(144):
        threshold = (lower + upper) / 2
        if threshold == lower or threshold == upper:
            break
        counts = {
            symbol: min(count, max(0, int(((threshold - penalty) / increment).to_integral_value(rounding=ROUND_CEILING))))
            for symbol, (penalty, increment, count, _) in steps.items()
        }
        savings = sum((count * steps[symbol][3] for symbol, count in counts.items()), ZERO)
        if savings > shortfall:
            upper = threshold
        else:
            lower = threshold
            prefix = counts
            if savings == shortfall:
                break
    return {symbol: prefix[symbol] for symbol in first_trim_order if prefix.get(symbol)}


def fit_buys_to_cash(
    rows: list[PlanRow],
    cash: Decimal,
    total: Decimal,
    settings: Settings,
    warnings: list[str],
    *,
    buy_limit: Decimal | None = None,
) -> Decimal:
    """매수 총액이 쓸 수 있는 현금을 넘지 않도록 매수 수량을 줄이고, 예상 잔여 현금을 돌려줍니다.

    한 주를 줄였을 때 목표 금액과의 오차 제곱합이 가장 적게 늘어나는 종목부터 줄입니다.
    """
    if not settings.cash_buffer_usd.is_finite() or settings.cash_buffer_usd < 0:
        raise PlanError("남겨둘 최소 현금은 0 이상의 유한한 금액이어야 합니다.")
    fee = settings.fee_rate
    proceeds = sum((_sell_proceeds(r, fee) for r in rows), ZERO)
    available = cash + proceeds - settings.cash_buffer_usd
    limited = False
    trimmed: dict[str, int] = {}

    def total_cost() -> Decimal:
        return sum((_buy_cost(r, fee) for r in rows), ZERO)

    if buy_limit is not None:
        if not buy_limit.is_finite() or buy_limit < 0:
            raise PlanError("총매수 한도는 0 이상의 유한한 금액이어야 합니다.")
        if buy_limit <= available and total_cost() > buy_limit:
            available = buy_limit
            limited = True
            buys = [row for row in rows if row.trade_qty > 0]
            quantities = affordable_buys({r.symbol: (r.trade_qty, r.limit_price) for r in buys}, available, fee)
            for row in buys:
                if (reduction := row.trade_qty - quantities[row.symbol]):
                    trimmed[row.symbol] = reduction
                    row.trade_qty = quantities[row.symbol]
                    if not row.trade_qty:
                        row.limit_price = None

    prefix = _cash_trim_prefix(rows, total_cost() - available, total, fee)
    for symbol, reduction in prefix.items():
        trimmed[symbol] = trimmed.get(symbol, 0) + reduction
    for row in rows:
        if reduction := prefix.get(row.symbol, 0):
            row.trade_qty -= reduction
            if not row.trade_qty:
                row.limit_price = None

    while total_cost() > available:
        buys = [r for r in rows if r.trade_qty > 0]
        if not buys:
            break

        def penalty(r: PlanRow) -> Decimal:
            # d = 매수 후 금액 − 목표 금액. 한 주 줄이면 오차 제곱이 p(p − 2d) 만큼 늘어납니다.
            d = r.price * r.post_qty - total * r.target_weight
            return r.price * (r.price - 2 * d)

        victim = min(buys, key=penalty)
        victim.trade_qty -= 1
        trimmed[victim.symbol] = trimmed.get(victim.symbol, 0) + 1
        if victim.trade_qty == 0:
            victim.limit_price = None

    for r in rows:
        if r.symbol in trimmed:
            reason = "총매수 한도" if limited else "현금 부족"
            extra = f"{reason}로 {trimmed[r.symbol]}주 축소"
            r.note = f"{r.note}, {extra}" if r.note else extra
    if trimmed:
        warnings.append(
            ("총매수 한도에 맞춰 일부 매수 수량을 줄였습니다: " if limited else
             "현금(매도대금 포함)이 부족해서 일부 매수 수량을 줄였습니다: ")
            + ", ".join(f"{s} -{n}주" for s, n in trimmed.items())
        )

    return cash + proceeds - total_cost()
