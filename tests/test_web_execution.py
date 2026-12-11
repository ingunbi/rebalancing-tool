"""가짜 증권사로 웹 주문의 중단·중복 방지·새로고침 복구를 확인합니다."""

import json
from decimal import Decimal as D

import pytest

from kis_rebalancer import web
from kis_rebalancer.kis_client import KISError
from kis_rebalancer.models import AccountSnapshot, OrderResult, Position, Side


class Broker:
    is_real = False
    account_label = "TEST-01"

    def __init__(self):
        self.qty = {"AAA": 80, "BBB": 10, "CCC": 10}
        self.cash = D("0")
        self.orders = []
        self.fail_at = None
        self.failure = None
        self.fail_cash = False
        self.fail_pending = False
        self.before_order = None

    def snapshot(self, *, cash_reference=None):
        if self.orders and self.fail_cash:
            raise KISError("TEST", "현금 조회 실패")
        positions = {s: Position(s, s, "NASD", q, q, D("100"), D("100")) for s, q in self.qty.items()}
        return AccountSnapshot(positions, self.cash)

    def quote(self, symbol, exchange=None):
        return D("100"), "NASD"

    def open_orders(self):
        if self.orders and self.fail_pending:
            raise KISError("TEST", "미체결 조회 실패")
        return []

    def place_order(self, side, symbol, exchange, qty, limit_price):
        if self.before_order:
            self.before_order(side, symbol, qty)
        self.orders.append((side, symbol, qty))
        if len(self.orders) == self.fail_at:
            if isinstance(self.failure, BaseException):
                raise self.failure
            if self.failure == "timeout":
                return OrderResult(symbol, side, qty, limit_price, False, message="응답 없음(Timeout). 접수 여부 확인 필요")
            if self.failure == "rejected":
                return OrderResult(symbol, side, qty, limit_price, False, message="주문 거부")
            if self.failure == "missing_number":
                return OrderResult(symbol, side, qty, limit_price, True)
        self.qty[symbol] += qty if side is Side.BUY else -qty
        self.cash += limit_price * qty * (-1 if side is Side.BUY else 1)
        return OrderResult(symbol, side, qty, limit_price, True, order_no=f"ORDER-{len(self.orders)}")


@pytest.fixture
def setup(tmp_path):
    targets = tmp_path / "targets.yaml"
    targets.write_text(
        "targets:\n"
        "  - {symbol: AAA, weight: 0.3}\n"
        "  - {symbol: BBB, weight: 0.35}\n"
        "  - {symbol: CCC, weight: 0.35}\n"
        "settings: {fee_rate: 0, limit_offset_pct: 0}\n",
        encoding="utf-8",
    )
    broker = Broker()
    app = web.WebApp(targets_path=targets, broker_factory=lambda _: broker, token="test", log_dir=tmp_path / "logs")
    return app, broker, tmp_path


def request(app, method, path, body=None, status=200):
    response = app.handle(method, path, {"X-Rebalancer-Token": "test"}, json.dumps(body or {}).encode())
    data = json.loads(response.body)
    assert response.status == status, data
    return data


def start(app):
    plan = request(app, "POST", "/api/plan")
    execution = request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    return plan, execution


def saved_log(tmp_path):
    paths = list((tmp_path / "logs").glob("*.json"))
    assert len(paths) == 1
    return json.loads(paths[0].read_text(encoding="utf-8"))


def test_refresh_recovers_active_plan_and_completed_results(setup):
    app, broker, _ = setup
    assert request(app, "GET", "/api/status")["active_execution"] is None
    assert request(app, "GET", "/api/status")["latest_execution"] is None
    plan, execution = start(app)
    recovered = request(app, "GET", "/api/status")["active_execution"]
    assert recovered["exec_id"] == execution["exec_id"]
    assert recovered["plan_id"] == plan["plan_id"]
    assert recovered["plan"]["rows"] == plan["rows"]
    assert recovered["account"] == "TEST-01" and recovered["env"] == "mock"
    assert recovered["state"] == "awaiting_buys" and len(recovered["results"]) == 1
    # 상태 조회만으로 매수하지 않습니다.
    status = request(app, "GET", f"/api/execute/{execution['exec_id']}")
    assert status["next"] == "buys" and status["pending"] == [] and len(broker.orders) == 1
    bought = request(app, "POST", f"/api/execute/{execution['exec_id']}/buys")
    assert len(bought["results"]) == 2 and len(bought["execution"]["results"]) == 3
    completed = request(app, "GET", f"/api/execute/{execution['exec_id']}")
    assert completed["state"] == "done" and completed["next"] == "done"
    assert len(completed["results"]) == 3
    status = request(app, "GET", "/api/status")
    assert status["active_execution"] is None and status["latest_execution"] == {k: v for k, v in completed.items() if k != "pending"}


def test_partial_buy_failure_cannot_resend_batch(setup):
    app, broker, tmp_path = setup
    plan, execution = start(app)
    broker.fail_at, broker.failure = 3, KISError("TEST", "두 번째 매수 통신 오류")
    error = request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=502)
    assert error["exec_id"] == execution["exec_id"] and error["state"] == "error"
    assert error["execution"]["next"] == "finish"
    assert len(error["execution"]["results"]) == 2
    assert saved_log(tmp_path)["pending_order"]["status"] == "unknown"
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=409)
    request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"}, status=409)
    blocked = request(app, "POST", "/api/plan", status=409)
    assert blocked["execution"]["state"] == "error" and len(broker.orders) == 3
    recovered = request(app, "GET", "/api/status")["active_execution"]
    assert recovered["exec_id"] == execution["exec_id"] and len(recovered["results"]) == 2
    request(app, "POST", f"/api/execute/{execution['exec_id']}/finish")
    assert request(app, "GET", "/api/status")["active_execution"] is None
    request(app, "POST", "/api/plan")
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=409)
    assert len(broker.orders) == 3


@pytest.mark.parametrize("failure", ["timeout", "rejected", "missing_number"])
def test_unconfirmed_order_stops_following_orders(setup, failure):
    app, broker, tmp_path = setup
    _, execution = start(app)
    broker.fail_at, broker.failure = 2, failure
    result = request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=502)
    assert len(broker.orders) == 2
    assert result["execution"]["state"] == "error"
    assert len(result["execution"]["results"]) == 2
    assert saved_log(tmp_path)["pending_order"]["status"] == "unknown"
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=409)
    assert len(broker.orders) == 2


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), KISError("TEST", "매도 결과 불명")])
def test_sell_failure_is_recoverable_without_execution_response(setup, failure):
    app, broker, tmp_path = setup
    broker.fail_at, broker.failure = 1, failure
    plan = request(app, "POST", "/api/plan")
    error = request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"}, status=502)
    recovered = request(app, "GET", "/api/status")["active_execution"]
    assert recovered["exec_id"] == error["exec_id"] and recovered["next"] == "finish"
    assert recovered["state"] == ("interrupted" if isinstance(failure, KeyboardInterrupt) else "error")
    assert recovered["pending_order"]["symbol"] == "AAA" and saved_log(tmp_path)["pending_order"]["status"] == "unknown"
    assert len(broker.orders) == 1
    request(app, "POST", f"/api/execute/{error['exec_id']}/finish")
    assert len(broker.orders) == 1


def test_each_submission_and_result_is_saved_before_next_order(setup):
    app, broker, tmp_path = setup

    def inspect_record(side, symbol, qty):
        log = saved_log(tmp_path)
        assert log["pending_order"]["symbol"] == symbol and log["pending_order"]["qty"] == qty
        assert log["pending_order"]["status"] == "submitting"
        assert len(log["results"]) == len(broker.orders)
        assert "finished_at" not in log

    broker.before_order = inspect_record
    _, execution = start(app)
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys")
    log = saved_log(tmp_path)
    assert len(log["results"]) == 3 and "pending_order" not in log and "finished_at" in log


@pytest.mark.parametrize("stage", ["cash", "pending"])
def test_read_failure_preserves_sells_and_blocks_buy_retries(setup, stage):
    app, broker, tmp_path = setup
    _, execution = start(app)
    setattr(broker, f"fail_{stage}", True)
    result = request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=502)
    assert len(result["execution"]["results"]) == 1 and len(broker.orders) == 1
    assert saved_log(tmp_path)["results"][0]["order_no"] == "ORDER-1"
    # 장애가 계속되어도 중단된 실행은 네트워크 재조회 없이 볼 수 있습니다.
    recovered = request(app, "GET", f"/api/execute/{execution['exec_id']}")
    assert recovered["next"] == "finish"
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys", status=409)
    assert len(broker.orders) == 1


def test_initial_log_failure_prevents_orders_and_retains_recovery(setup, monkeypatch):
    app, broker, _ = setup
    plan = request(app, "POST", "/api/plan")

    def unavailable(*args):
        raise OSError("기록 디렉터리에 쓸 수 없음")

    monkeypatch.setattr(web, "write_log", unavailable)
    error = request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"}, status=502)
    assert broker.orders == []
    assert request(app, "GET", "/api/status")["active_execution"]["exec_id"] == error["exec_id"]


def test_lost_sell_only_response_can_be_found_in_latest_execution(setup):
    app, broker, tmp_path = setup
    (tmp_path / "targets.yaml").write_text("targets:\n  - {symbol: AAA, weight: 0}\n", encoding="utf-8")
    _, execution = start(app)
    assert execution["state"] == "done" and len(broker.orders) == 1
    # 응답을 받지 못한 브라우저도 exec_id 없이 상태에서 완료 기록을 찾습니다.
    state = request(app, "GET", "/api/status")
    assert state["active_execution"] is None
    assert state["latest_execution"]["exec_id"] == execution["exec_id"]
    assert state["latest_execution"]["results"][0]["order_no"] == "ORDER-1"


def test_amended_us_sale_keeps_waiting_buys_on_the_new_order_number(setup):
    from kis_rebalancer.config import ConfigError
    from kis_rebalancer.models import ChangeTarget
    app, broker, tmp_path = setup
    _, execution = start(app)
    ex = app.executions[execution["exec_id"]]
    assert ex.state == "awaiting_buys" and ex.sell_order_nos == {"ORDER-1"}
    identity = app._us_broker_key(broker)
    target = ChangeTarget("ORDER-1", "AAA", "sell", 50, D("100"), None, "NASD")
    with pytest.raises(ConfigError, match="자동 매수 대기를 먼저 취소"):
        app._guard_order_change("us", identity, target, "cancel")
    app._guard_order_change("us", identity, target, "amend")
    app._link_amended_sale("us", identity, target, "ORDER-9")
    assert ex.sell_order_nos == {"ORDER-1", "ORDER-9"}
    assert saved_log(tmp_path)["amended_sell_order_nos"] == ["ORDER-9"]


def test_us_execution_fills_match_buy_order_numbers_near_the_run_date(setup):
    app, broker, _ = setup
    _, execution = start(app)
    request(app, "POST", f"/api/execute/{execution['exec_id']}/buys")
    ex = app.executions[execution["exec_id"]]
    buys = [r for r in ex.results if r.side is Side.BUY]
    today = ex.log["started_at"][:10]
    entries = [{"side": "buy", "order_no": buys[0].order_no, "date": today, "filled_qty": str(buys[0].qty)},
               {"side": "buy", "order_no": buys[1].order_no, "date": "2000-01-01", "filled_qty": "1"}]
    app.execution_history = lambda kind: {"status": "ok", "entries": entries}
    result = request(app, "GET", f"/api/execute/{execution['exec_id']}/fills")
    assert result == {"status": "ok", "fills": {buys[0].order_no: buys[0].qty, buys[1].order_no: 0}}
    app.execution_history = lambda kind: {"status": "error", "entries": []}
    assert request(app, "GET", f"/api/execute/{execution['exec_id']}/fills")["status"] == "unavailable"
    request(app, "GET", "/api/execute/missing/fills", status=404)
