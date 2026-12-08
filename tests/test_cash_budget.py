"""현금 사용 범위가 계산과 매도 후 매수 재검증에서 함께 유지되는지 확인합니다."""

from decimal import Decimal as D

import pytest

from kis_rebalancer.engine import make_plan, plan_to_dict, refit_buys
from kis_rebalancer.models import AccountSnapshot, CashUsage, Position, Settings, Target
from kis_rebalancer.rebalance import PlanError, build_plan


TARGETS = [Target("AAA", D("0.5")), Target("BBB", D("0.5"))]
SETTINGS = Settings(fee_rate=D("0"), limit_offset_pct=D("0"))


class Broker:
    def __init__(self, cash="1000"):
        self.cash = D(cash)
        self.positions = {"AAA": Position("AAA", "AAA", "NASD", 10, 10, D("100"), D("100"))}
        self.snapshot_calls = 0

    def snapshot(self, *, cash_reference=None):
        self.snapshot_calls += 1
        return AccountSnapshot(self.positions, self.cash)

    def quote(self, symbol, exchange=None):
        return D("100"), "NASD"


def plan_for(broker, usage=None, settings=SETTINGS, allow_sell=True):
    return make_plan(broker, TARGETS, settings, allow_sell=allow_sell, cash_usage=usage)


def buy_cost(rows, settings=SETTINGS):
    return sum((r.limit_price * r.trade_qty * (1 + settings.fee_rate) for r in rows), D("0"))


def test_default_and_all_keep_original_calculation():
    broker = Broker("1000.1234")
    original = build_plan(
        broker.snapshot(), TARGETS, SETTINGS,
        prices={"AAA": D("100"), "BBB": D("100")}, exchanges={"BBB": "NASD"},
    )
    for usage in (None, CashUsage()):
        plan = plan_for(broker, usage)
        assert plan.cash == plan.account_cash == D("1000.1234")
        assert plan.reserved_cash == 0
        assert plan.total_value == original.total_value
        assert [(r.symbol, r.trade_qty) for r in plan.rows] == [(r.symbol, r.trade_qty) for r in original.rows]


def test_amount_budget_excludes_unused_cash_from_target_weights():
    plan = plan_for(Broker(), CashUsage("amount", D("200")))
    assert plan.account_cash == D("1000") and plan.cash == D("200")
    assert plan.reserved_cash == D("800") and plan.total_value == D("1200")
    assert [(r.symbol, r.target_qty, r.trade_qty) for r in plan.rows] == [("AAA", 6, -4), ("BBB", 6, 6)]
    assert plan.est_cash_after == 0
    logged = plan_to_dict(plan)
    assert logged["account_cash"] == "1000" and logged["reserved_cash"] == "800.00"


@pytest.mark.parametrize(
    "usage, expected",
    [(CashUsage("amount", D("200.999")), D("200.99")),
     (CashUsage("percent", D("33.333")), D("333.33")),
     (CashUsage("percent", D("100")), D("1000.01"))],
)
def test_amount_and_percent_round_down_to_cents(usage, expected):
    plan = plan_for(Broker("1000.019"), usage)
    assert plan.cash == expected
    assert plan.cash + plan.reserved_cash == plan.account_cash


def test_amount_above_available_is_rejected_even_if_rounding_would_fit():
    with pytest.raises(PlanError, match="주문가능현금"):
        plan_for(Broker("1000.001"), CashUsage("amount", D("1000.009")))


def test_zero_cash_budget_can_rebalance_using_only_sale_proceeds():
    broker = Broker()
    plan = plan_for(broker, CashUsage("amount", D("0")))
    assert plan.cash == 0 and plan.reserved_cash == D("1000")
    assert plan.total_value == D("1000")
    assert [(r.symbol, r.trade_qty) for r in plan.rows] == [("AAA", -5), ("BBB", 5)]
    broker.cash = D("1500")  # 매도 5주가 체결된 뒤의 주문가능현금
    buys, available, changes = refit_buys(broker, plan, SETTINGS)
    assert available == D("500") and buy_cost(buys) == D("500") and changes == []
    assert broker.cash - buy_cost(buys) == plan.reserved_cash


def test_buy_plan_preserves_quantities_trimmed_at_the_budget_preview():
    plan = make_plan(Broker(), TARGETS, SETTINGS, allow_sell=True, buy_limit=D("199"))
    assert [(row.symbol, row.trade_qty) for row in plan.buys] == [("BBB", 1)]
    assert plan.excluded_buys == {"BBB": 9}
    assert plan_to_dict(plan)["excluded_buys"] == {"BBB": 9}


@pytest.mark.parametrize(
    "fresh_cash, expected_available, expected_qty",
    [("1400", "600", 6), ("1200", "400", 4), ("1000", "200", 2), ("700", "0", 0), ("10000", "9200", 6)],
)
def test_buy_recheck_reserves_fixed_unused_cash(fresh_cash, expected_available, expected_qty):
    broker = Broker()
    plan = plan_for(broker, CashUsage("amount", D("200")))
    broker.cash = D(fresh_cash)
    buys, available, changes = refit_buys(broker, plan, SETTINGS)
    assert available == D(expected_available)
    assert sum(r.trade_qty for r in buys) == expected_qty
    assert buy_cost(buys) <= max(broker.cash - D("800"), D("0"))
    assert plan.buys[0].trade_qty == 6  # 확인받은 계획은 재계산으로 변경하지 않습니다.
    if expected_qty != 6:
        assert [(c.before, c.after) for c in changes] == [(6, expected_qty)]


def test_percent_reserve_is_fixed_when_sale_cash_arrives():
    broker = Broker()
    plan = plan_for(broker, CashUsage("percent", D("20")))
    broker.cash = D("1400")
    buys, available, _ = refit_buys(broker, plan, SETTINGS)
    assert plan.reserved_cash == D("800")
    assert available == D("600") and buy_cost(buys) == D("600")


def test_cash_buffer_and_fees_are_preserved_in_addition_to_reserved_cash():
    broker = Broker()
    settings = Settings(cash_buffer_usd=D("50"))
    plan = plan_for(broker, CashUsage("amount", D("200")), settings)
    proceeds = sum((r.limit_price * -r.trade_qty * (1 - settings.fee_rate) for r in plan.sells), D("0"))
    broker.cash += proceeds
    buys, available, _ = refit_buys(broker, plan, settings)
    assert available == broker.cash - D("800")
    assert broker.cash - buy_cost(buys, settings) >= D("850")


def test_no_sell_mode_spends_only_selected_cash():
    plan = plan_for(Broker(), CashUsage("amount", D("200")), allow_sell=False)
    assert not plan.sells and buy_cost(plan.buys) <= D("200")
    assert plan.reserved_cash == D("800")


@pytest.mark.parametrize(
    "usage",
    [CashUsage("other", D("1")), CashUsage("amount", D("-1")), CashUsage("percent", D("101")),
     CashUsage("amount", D("NaN")), CashUsage("percent", D("Infinity")), CashUsage("all", D("sNaN"))],
)
def test_invalid_cash_usage_is_rejected(usage):
    with pytest.raises(PlanError):
        plan_for(Broker(), usage)


@pytest.mark.parametrize("cash", ["-1", "NaN", "Infinity", "-Infinity", "sNaN"])
def test_invalid_account_cash_is_rejected_before_planning_or_buying(cash):
    broker = Broker()
    plan = plan_for(broker, CashUsage("amount", D("200")))
    broker.cash = D(cash)
    with pytest.raises(PlanError):
        plan_for(broker)
    with pytest.raises(PlanError):
        refit_buys(broker, plan, SETTINGS)


@pytest.mark.parametrize("weight", ["NaN", "Infinity", "sNaN", "-0.1"])
def test_invalid_weights_rejected_before_broker_access(weight):
    broker = Broker()
    with pytest.raises(PlanError):
        make_plan(broker, [Target("AAA", D(weight))], SETTINGS, allow_sell=True)
    assert broker.snapshot_calls == 0


def test_duplicate_target_symbols_ignore_case_and_whitespace():
    broker = Broker()
    with pytest.raises(PlanError, match="중복"):
        make_plan(broker, [Target("AAA", D("0.5")), Target(" aaa ", D("0.5"))], SETTINGS, allow_sell=True)
    assert broker.snapshot_calls == 0


@pytest.mark.parametrize("buffer", ["-1", "NaN", "Infinity"])
def test_invalid_buffer_cannot_expand_selected_cash_budget(buffer):
    with pytest.raises(PlanError):
        plan_for(Broker(), CashUsage("amount", D("200")), Settings(cash_buffer_usd=D(buffer)))
