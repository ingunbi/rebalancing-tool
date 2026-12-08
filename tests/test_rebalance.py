from decimal import Decimal as D

import pytest

from kis_rebalancer.models import AccountSnapshot, Position, Settings, Target
from kis_rebalancer.rebalance import PlanError, build_plan, limit_price_for

# 계산 규칙을 검증하기 위한 가상 포트폴리오
EXAMPLE = [
    # symbol, weight, price, qty, exchange
    ("IEF", "0.20", "100", 39, "NASD"),
    ("IAU", "0.25", "100", 45, "AMEX"),
    ("SPYM", "0.20", "100", 39, "AMEX"),
    ("VNQ", "0.10", "100", 19, "AMEX"),
    ("VGSH", "0.15", "100", 29, "NASD"),
    ("ASHR", "0.10", "100", 19, "AMEX"),
]
EXAMPLE_TOTAL = D("20050")


def make(cash, rows=EXAMPLE, orderable=None):
    positions = {
        s: Position(s, s, ex, q, orderable.get(s, q) if orderable else q, D(p), D(p))
        for s, _, p, q, ex in rows
    }
    targets = [Target(s, D(w)) for s, w, *_ in rows]
    return AccountSnapshot(positions, D(cash)), targets


def trades(plan):
    return {r.symbol: r.trade_qty for r in plan.rows}


def test_matches_example_allocation():
    holdings = sum(D(p) * q for _, _, p, q, _ in EXAMPLE)
    snap, targets = make(EXAMPLE_TOTAL - holdings)
    plan = build_plan(snap, targets, Settings())

    assert plan.total_value == EXAMPLE_TOTAL
    assert {r.symbol: r.target_qty for r in plan.rows} == {
        "IEF": 40, "IAU": 50, "SPYM": 40, "VNQ": 20, "VGSH": 30, "ASHR": 20,
    }
    assert trades(plan) == {"IEF": 1, "IAU": 5, "SPYM": 1, "VNQ": 1, "VGSH": 1, "ASHR": 1}
    assert plan.est_cash_after >= 0
    assert not plan.warnings


def test_trims_buys_when_cash_short():
    snap, targets = make("1000")
    plan = build_plan(snap, targets, Settings(), allow_sell=False)
    cost = sum(r.limit_price * r.trade_qty * (1 + Settings().fee_rate) for r in plan.buys)
    assert cost <= D("1000")
    assert plan.est_cash_after >= 0
    assert plan.buys
    assert any("현금" in w for w in plan.warnings)


def test_sells_fund_buys():
    # IAU 가 크게 초과된 상태 → IAU 매도, 나머지 매수
    rows = [r if r[0] != "IAU" else ("IAU", "0.25", "100", 100, "AMEX") for r in EXAMPLE]
    snap, targets = make("0", rows)
    plan = build_plan(snap, targets, Settings())
    t = trades(plan)
    assert t["IAU"] < 0
    assert all(v >= 0 for s, v in t.items() if s != "IAU")
    assert plan.est_cash_after >= 0


def test_no_sell_mode():
    rows = [r if r[0] != "IAU" else ("IAU", "0.25", "100", 100, "AMEX") for r in EXAMPLE]
    snap, targets = make("500", rows)
    plan = build_plan(snap, targets, Settings(), allow_sell=False)
    assert all(r.trade_qty >= 0 for r in plan.rows)
    assert plan.est_cash_after >= 0


def test_band_skips_small_drift():
    holdings = sum(D(p) * q for _, _, p, q, _ in EXAMPLE)
    snap, targets = make(EXAMPLE_TOTAL - holdings)
    plan = build_plan(snap, targets, Settings(band_pct=D("1")))
    # IAU만 1%p 이상 벗어납니다.
    assert {s for s, v in trades(plan).items() if v} == {"IAU"}


def test_sell_limited_to_orderable_qty():
    rows = [r if r[0] != "IAU" else ("IAU", "0.25", "100", 100, "AMEX") for r in EXAMPLE]
    snap, targets = make("0", rows, orderable={"IAU": 10})
    plan = build_plan(snap, targets, Settings())
    assert trades(plan)["IAU"] == -10


def test_unmanaged_positions():
    rows = EXAMPLE + [("TSLA", "0", "400.00", 5, "NASD")]
    snap, _ = make("100", rows)
    targets = [Target(s, D(w)) for s, w, *_ in EXAMPLE]

    ignore = build_plan(snap, targets, Settings())
    assert [p.symbol for p in ignore.ignored] == ["TSLA"]
    assert "TSLA" not in trades(ignore)

    sell = build_plan(snap, targets, Settings(unmanaged="sell"))
    assert trades(sell)["TSLA"] == -5


def test_new_symbol_needs_price_and_exchange():
    snap, targets = make("10000")
    targets = targets + [Target("BND", D("0"))]
    targets[0] = Target("IEF", D("0.12"))
    targets[-1] = Target("BND", D("0.05"))
    with pytest.raises(PlanError):
        build_plan(snap, targets, Settings())
    plan = build_plan(snap, targets, Settings(), prices={"BND": D("73.50")}, exchanges={"BND": "NASD"})
    assert trades(plan)["BND"] > 0


def test_weight_sum_over_100_rejected():
    snap, _ = make("0")
    with pytest.raises(PlanError):
        build_plan(snap, [Target("IEF", D("0.6")), Target("IAU", D("0.5"))], Settings())


def test_cash_target_weight():
    snap, _ = make("0")
    targets = [Target(s, D(w) * D("0.9")) for s, w, *_ in EXAMPLE]  # 합계 90% → 현금 10%
    plan = build_plan(snap, targets, Settings())
    assert plan.cash_target_weight == D("0.1")
    assert plan.est_cash_after > 0


def test_limit_price_ticks():
    assert limit_price_for(D("72.34"), True, D("0.5")) == D("72.71")  # 72.7017 → 올림
    assert limit_price_for(D("72.34"), False, D("0.5")) == D("71.97")  # 71.9783 → 내림
    assert limit_price_for(D("0.5"), True, D("0.5")) == D("0.5025")
