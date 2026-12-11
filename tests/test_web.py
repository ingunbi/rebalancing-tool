"""브라우저 화면용 서버: 보안 검사, 주문 단계 순서, 데모 계좌로 끝까지 흐름 확인."""

import json
import threading
from decimal import Decimal as D
from http.server import ThreadingHTTPServer

import pytest
import requests

from kis_rebalancer import cli, kis, web
from kis_rebalancer.config import ConfigError, Credentials, load_targets
from kis_rebalancer.demo import DemoBroker, _Order
from kis_rebalancer.engine import make_plan
from kis_rebalancer.kis_client import KISError
from kis_rebalancer.models import Side

HOST = "127.0.0.1:8765"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "targets.yaml").write_text(
        "name: 테스트 포트폴리오\ntargets:\n"
        + "".join(
            f"  - {{symbol: {s}, weight: {w}}}\n"
            for s, w in [("IEF", 0.18), ("IAU", 0.25), ("SPYM", 0.24), ("VNQ", 0.10), ("VGSH", 0.15), ("ASHR", 0.08)]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(web, "market_status_note", lambda now=None: None)
    clock = Clock()
    broker = DemoBroker(fill_delay=5, clock=clock)
    app = web.WebApp(
        targets_path=tmp_path / "targets.yaml",
        broker_factory=lambda settings: broker,
        token="tok",
        allowed_hosts={HOST},
        clock=clock,
        log_dir=tmp_path / "logs",
    )
    return app, broker, clock, tmp_path


def call(app, method, path, body=None, *, token="tok", host=HOST):
    headers = {"Host": host}
    if token is not None:
        headers["X-Rebalancer-Token"] = token
    raw = json.dumps(body).encode() if body is not None else b""
    resp = app.handle(method, path, headers, raw)
    data = json.loads(resp.body) if resp.content_type.startswith("application/json") else resp.body
    return resp.status, data


def ok(app, method, path, body=None):
    status, data = call(app, method, path, body)
    assert status == 200, data
    return data


def orders_placed(broker):
    return broker._seq


# ---------------------------------------------------------------- 보안


def test_index_has_token_and_security_headers(env):
    app, *_ = env
    resp = app.handle("GET", "/", {"Host": HOST})
    assert resp.status == 200
    assert b'content="tok"' in resp.body and b"__TOKEN__" not in resp.body
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]
    assert resp.headers["X-Frame-Options"] == "DENY"


def test_rejects_other_hosts(env):
    # DNS rebinding 으로 다른 도메인에서 접속하면 화면조차 주지 않음
    app, *_ = env
    assert app.handle("GET", "/", {"Host": "evil.example:8765"}).status == 403
    status, _ = call(app, "POST", "/api/plan", {}, host="evil.example:8765")
    assert status == 403


def test_api_requires_token(env):
    app, broker, *_ = env
    assert call(app, "GET", "/api/status", token=None)[0] == 403
    assert call(app, "POST", "/api/plan", {}, token="wrong")[0] == 403
    assert orders_placed(broker) == 0


def test_unknown_paths(env):
    app, *_ = env
    assert app.handle("GET", "/../pyproject.toml", {"Host": HOST}).status == 404
    assert call(app, "GET", "/api/nope")[0] == 404


# ---------------------------------------------------------------- 상태 · 계획


def test_status_and_plan(env):
    app, *_ = env
    s = ok(app, "GET", "/api/status")
    assert s["env"] == "demo" and s["setup_error"] is None
    assert s["portfolio_name"] == "테스트 포트폴리오"

    p = ok(app, "POST", "/api/plan", {})
    assert p["has_trades"] and p["sell_count"] == 1 and p["buy_count"] >= 1
    iau = next(r for r in p["rows"] if r["symbol"] == "IAU")
    assert iau["side"] == "sell" and iau["trade_qty"] < 0
    assert [x["symbol"] for x in p["ignored"]] == ["AAPL"]  # 목표에 없는 종목
    assert p["blocking_orders"] == []


def test_reconnect_signal_is_limited_to_balance_lookup(env, monkeypatch):
    app, broker, *_ = env

    def rejected_orders():
        raise KISError("EGW00103", "synthetic authentication failure during order lookup")

    monkeypatch.setattr(broker, "open_orders", rejected_orders)
    status, response = call(app, "POST", "/api/plan", {})
    assert status == 502 and response["code"] == "kis"


def test_setup_error_is_reported(tmp_path):
    (tmp_path / "targets.yaml").write_text("targets:\n  - {symbol: IEF, weight: 1}\n", encoding="utf-8")

    def factory(settings):
        raise ConfigError(".env 파일이 없습니다")

    app = web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=factory, token="tok", allowed_hosts={HOST})
    s = ok(app, "GET", "/api/status")
    assert s["setup_error"] == ".env 파일이 없습니다" and s["env"] is None
    status, data = call(app, "POST", "/api/plan", {})
    assert status == 400 and data["code"] == "config"


@pytest.fixture
def empty_kis_account(tmp_path, monkeypatch):
    """실제 KIS broker·웹 factory를 가짜 API 응답에 연결합니다. 네트워크는 쓰지 않습니다."""
    class Client:
        price = "100.00"
        with_krw = "1000.00"

        def __init__(self):
            self.cash_queries = []
            self.orders = []

        def get_all(self, path, tr_id, params, **kwargs):
            assert path.endswith(("inquire-balance", "inquire-nccs"))
            return [], {}

        def request(self, method, path, tr_id, *, params=None, body=None):
            if path.endswith("/price"):
                assert method == "GET" and params["SYMB"] == "AAA" and params["EXCD"] == "NAS"
                return {"output": {"last": self.price}}, {}
            if path.endswith("inquire-psamount"):
                assert method == "GET"
                self.cash_queries.append(params)
                return {"output": {"ord_psbl_frcr_amt": "0", "echm_af_ord_psbl_amt": self.with_krw}}, {}
            if path.endswith("/order"):
                assert method == "POST"
                self.orders.append(body)
                return {"output": {"ODNO": "FAKE-1"}}, {}
            raise AssertionError(path)

    client = Client()
    monkeypatch.setattr(kis, "KISClient", lambda credentials: client)
    monkeypatch.setattr(web, "load_credentials", lambda _: Credentials("mock", "FAKE", "FAKE", "00000000", "01"))
    targets = tmp_path / "targets.yaml"
    targets.write_text(
        "targets:\n  - {symbol: AAA, weight: 1, exchange: NASD}\nsettings:\n  cash_source: usd+krw\n",
        encoding="utf-8",
    )
    app = web.WebApp(
        targets_path=targets, broker_factory=web.kis_factory("unused.env"),
        token="tok", allowed_hosts={HOST}, log_dir=tmp_path / "logs",
    )
    return app, client


def test_kis_web_recalculation_refreshes_prices(empty_kis_account):
    app, client = empty_kis_account
    first = ok(app, "POST", "/api/plan", {})
    assert first["rows"][0]["price"] == 100
    assert first["rows"][0]["target_qty"] == 10
    assert first["rows"][0]["limit_price"] == 100.5

    client.price = "200.00"
    second = ok(app, "POST", "/api/plan", {})
    assert second["plan_id"] != first["plan_id"]
    assert second["rows"][0]["price"] == 200
    assert second["rows"][0]["target_qty"] == 5
    assert second["rows"][0]["limit_price"] == 201
    assert client.orders == []


def test_empty_kis_account_uses_krw_for_plan_and_buy_recheck(empty_kis_account):
    app, client = empty_kis_account
    plan = ok(app, "POST", "/api/plan", {})
    assert plan["cash"] == 1000 and plan["rows"][0]["qty"] == 0
    assert plan["rows"][0]["trade_qty"] == 9
    execution = ok(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    assert execution["next"] == "buys"

    client.with_krw = "250.00"
    result = ok(app, "POST", f"/api/execute/{execution['exec_id']}/buys", {})
    assert result["cash"] == 250
    assert result["changes"] == [{"symbol": "AAA", "before": 9, "after": 2}]
    assert len(client.orders) == 1 and client.orders[0]["ORD_QTY"] == "2"
    assert len(client.cash_queries) == 2
    assert all(p["ITEM_CD"] == "AAA" and p["OVRS_EXCG_CD"] == "NASD" for p in client.cash_queries)


# ---------------------------------------------------------------- 주문 단계


def test_full_flow_sells_wait_then_buys(env):
    app, broker, clock, tmp_path = env
    p = ok(app, "POST", "/api/plan", {})

    r = ok(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert r["next"] == "wait"
    assert [x["side"] for x in r["results"]] == ["sell"]
    exec_id = r["exec_id"]

    # 매도 체결 전에는 매수를 막음
    s = ok(app, "GET", f"/api/execute/{exec_id}")
    assert len(s["pending"]) == 1
    status, data = call(app, "POST", f"/api/execute/{exec_id}/buys", {})
    assert status == 409 and data["code"] == "unfilled" and len(data["pending"]) == 1
    assert orders_placed(broker) == 1

    clock.t += 6  # 매도 체결
    assert ok(app, "GET", f"/api/execute/{exec_id}")["pending"] == []
    b = ok(app, "POST", f"/api/execute/{exec_id}/buys", {})
    assert b["results"] and all(x["side"] == "buy" and x["ok"] for x in b["results"])
    assert b["cash"] > 1000  # 매도대금이 들어온 현금으로 다시 계산

    # 끝난 실행은 다시 매수할 수 없음
    assert call(app, "POST", f"/api/execute/{exec_id}/buys", {})[0] == 409

    clock.t += 6  # 매수 체결
    plan = make_plan(broker, *load_targets(tmp_path / "targets.yaml"), allow_sell=True)
    assert all(abs(r.current_weight - r.target_weight) < D("0.003") for r in plan.rows)
    assert broker.cash >= 0

    log = json.loads(next((tmp_path / "logs").glob("rebalance-*.json")).read_text(encoding="utf-8"))
    assert log["state"] == "done" and log["interface"] == "web" and len(log["results"]) == len(b["results"]) + 1


def test_requires_yes(env):
    app, broker, *_ = env
    p = ok(app, "POST", "/api/plan", {})
    status, data = call(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "y"})
    assert status == 400 and data["code"] == "confirm"
    assert orders_placed(broker) == 0


def test_rejects_old_or_unknown_plan(env):
    app, broker, clock, _ = env
    p = ok(app, "POST", "/api/plan", {})
    status, data = call(app, "POST", "/api/execute", {"plan_id": "other", "confirm": "yes"})
    assert status == 409 and data["code"] == "stale_plan"

    clock.t += web.PLAN_TTL + 1
    status, data = call(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert status == 409 and data["code"] == "stale_plan"
    assert orders_placed(broker) == 0


def test_same_plan_cannot_run_twice(env):
    app, broker, clock, _ = env
    p = ok(app, "POST", "/api/plan", {})
    r = ok(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert call(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})[0] == 409
    assert call(app, "POST", "/api/plan", {})[0] == 409  # 진행 중에는 다시 계산 불가
    ok(app, "POST", f"/api/execute/{r['exec_id']}/finish")
    status, data = call(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert status == 409 and data["code"] == "stale_plan"
    assert orders_placed(broker) == 1


def test_open_orders_block_execution(env):
    app, broker, *_ = env
    p = ok(app, "POST", "/api/plan", {})
    broker._orders.append(_Order("X1", Side.SELL, "IAU", "AMEX", 1, D("1"), D("0"), 1e12))  # 체결 안 되는 주문
    status, data = call(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert status == 409 and data["code"] == "open_orders" and data["orders"][0]["symbol"] == "IAU"
    assert orders_placed(broker) == 0
    # 계획 화면에도 미리 표시
    assert ok(app, "POST", "/api/plan", {})["blocking_orders"][0]["order_no"] == "X1"


def test_no_sell_goes_straight_to_buys(env):
    app, broker, *_ = env
    broker.cash = D("5000")
    p = ok(app, "POST", "/api/plan", {"no_sell": True})
    assert p["sell_count"] == 0 and not p["allow_sell"]
    r = ok(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    assert r["next"] == "buys" and r["results"] == []
    b = ok(app, "POST", f"/api/execute/{r['exec_id']}/buys", {})
    assert b["results"] and all(x["side"] == "buy" for x in b["results"])


def test_buy_with_unfilled_sells_when_confirmed(env):
    app, broker, *_ = env
    p = ok(app, "POST", "/api/plan", {})
    r = ok(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    b = ok(app, "POST", f"/api/execute/{r['exec_id']}/buys", {"proceed_unfilled": True})
    # 매도대금이 아직 없으니 기존 현금($180) 안에서만 매수
    spent = sum(x["limit_price"] * x["qty"] for x in b["results"] if x["ok"])
    assert spent <= 180
    assert broker.cash >= 0


def test_finish_without_buys(env):
    app, broker, _, tmp_path = env
    p = ok(app, "POST", "/api/plan", {})
    r = ok(app, "POST", "/api/execute", {"plan_id": p["plan_id"], "confirm": "yes"})
    ok(app, "POST", f"/api/execute/{r['exec_id']}/finish")
    assert call(app, "POST", f"/api/execute/{r['exec_id']}/buys", {})[0] == 409
    assert orders_placed(broker) == 1
    log = json.loads(next((tmp_path / "logs").glob("rebalance-*.json")).read_text(encoding="utf-8"))
    assert log["buys_skipped"] is True


# ---------------------------------------------------------------- 실제 HTTP 서버


def test_real_http_server(env):
    app, *_ = env
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    port = server.server_address[1]
    app.allowed_hosts = {f"127.0.0.1:{port}"}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        page = requests.get(base + "/", timeout=5)
        assert page.status_code == 200 and "리밸런싱" in page.text
        assert requests.get(base + "/app.js", timeout=5).headers["Content-Type"].startswith("text/javascript")
        r = requests.post(base + "/api/plan", json={}, headers={"X-Rebalancer-Token": "tok"}, timeout=5)
        assert r.status_code == 200 and r.json()["has_trades"]
        assert requests.post(base + "/api/plan", json={}, timeout=5).status_code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_cli_demo_plan(env, capsys):
    _, _, _, tmp_path = env
    assert cli.main(["plan", "--demo"]) == 0
    assert "IAU" in capsys.readouterr().out


def start_us_auto(env, monkeypatch, *, reuse_sale_proceeds=False, buy_limit=None):
    from types import SimpleNamespace
    from datetime import datetime
    app, broker, _, _ = env
    monkeypatch.setattr(web, 'env_of', lambda _: 'mock')
    broker.client = SimpleNamespace(creds=Credentials('mock', 'fake', 'fake', '12345678', '01'))
    if not hasattr(broker, 'overseas_buying_power_usd'):
        monkeypatch.setattr(broker, 'overseas_buying_power_usd', lambda *args: broker.snapshot().cash, raising=False)
    plan = ok(app, 'POST', '/api/plan', {'buy_limit': buy_limit})
    result = ok(app, 'POST', '/api/execute', {'plan_id': plan['plan_id'], 'confirm': 'yes', 'auto_buy': True,
                                                  'reuse_sale_proceeds': reuse_sale_proceeds})
    ex = app.executions[result['exec_id']]
    assert result['auto_buy'] and ex.record.plan.buys
    now = datetime.fromisoformat(ex.log['auto_day']).replace(hour=10, tzinfo=web.NY)
    return ex, now


@pytest.mark.parametrize("reuse_sale_proceeds", [False, True])
def test_us_auto_buy_waits_for_exact_sale_and_spendable_cash_then_resumes_after_restart(env, monkeypatch, reuse_sale_proceeds):
    from dataclasses import replace
    app, broker, clock, tmp_path = env
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=reuse_sale_proceeds)
    orders_before = orders_placed(broker)
    assert call(app, 'POST', f'/api/execute/{ex.id}/buys', {'proceed_unfilled': True})[0] == 409
    clock.t += 10
    fills = [{'date': now.date().isoformat(), 'side': 'sell', 'symbol': r.symbol,
              'filled_qty': str(r.qty), 'order_no': r.order_no} for r in ex.results]
    broker_rows = [dict(r, filled_qty='0') for r in fills]
    monkeypatch.setattr(web.fills, 'fetch', lambda *args, **kwargs: (broker_rows, '', ''))
    restarted = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir)
    restarted.restore_auto_execution()
    restored = restarted.executions[ex.id]
    assert restored.state == 'awaiting_buys'
    restarted.process_us_auto_buy(now)
    assert orders_placed(broker) == orders_before
    assert not restarted.execution_status(ex.id)['auto_sell_filled']
    broker_rows[:] = fills
    overseas_cash = D('0')
    broker.overseas_buying_power_usd = lambda *args: overseas_cash
    original = broker.snapshot
    monkeypatch.setattr(broker, 'snapshot', lambda **kwargs: replace(original(**kwargs), cash=D('0')))
    restarted.process_us_auto_buy(now)
    assert '매도대금이 주문가능금액에 반영되기' in restored.log['auto_status']
    status = restarted.execution_status(ex.id)
    assert status['auto_sell_filled'] and D(status['auto_cash']['shortfall']) > 0
    if reuse_sale_proceeds:
        overseas_cash = D('1000000')
    else:
        monkeypatch.setattr(broker, 'snapshot', lambda **kwargs: replace(original(**kwargs), cash=D('1000000')))
    restarted.process_us_auto_buy(now)
    restarted.process_us_auto_buy(now)
    assert restored.state == 'done'
    assert orders_placed(broker) == orders_before + len(ex.record.plan.buys)
    assert [(r.symbol,r.qty,r.limit_price) for r in restored.results if r.side == Side.BUY] == [
        (r.symbol,r.trade_qty,r.limit_price) for r in ex.record.plan.buys]


@pytest.mark.parametrize('stop', ['cancel', 'deadline', 'interrupted'])
def test_us_auto_buy_stays_stopped(env, monkeypatch, stop):
    app, broker, _, _ = env
    ex, now = start_us_auto(env, monkeypatch)
    orders_before = orders_placed(broker)
    if stop == 'cancel':
        ok(app, 'POST', f'/api/execute/{ex.id}/finish')
    elif stop == 'deadline':
        app.process_us_auto_buy(now.replace(hour=16))
    else:
        ex.state = 'running'
        ex.log['phase'] = 'buys'
        app._save(ex)
        app.executions.clear()
        app.restore_auto_execution()
        assert app.executions[ex.id].state == 'interrupted'
    app.process_us_auto_buy(now)
    assert orders_placed(broker) == orders_before


def test_us_auto_buy_at_zero_limit_uses_only_new_sale_proceeds(env, monkeypatch):
    app, broker, clock, _ = env
    cash = D('5000')
    broker.overseas_buying_power_usd = lambda *args: cash
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=True, buy_limit='0')
    plan = ex.record.plan
    assert plan.sale_proceeds_only and plan.buy_limit is None and plan.cash == 0
    assert D(ex.log['auto_cash_reserve']) == cash
    clock.t += 10
    monkeypatch.setattr(web.WebApp, '_us_sales_filled', staticmethod(lambda *_: True))
    restarted = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir)
    restarted.restore_auto_execution()
    restored = restarted.executions[ex.id]
    assert restored.record.plan.sale_proceeds_only
    restarted.process_us_auto_buy(now)
    assert all(row.side is Side.SELL for row in restored.results)
    unit = min(row.limit_price for row in plan.buys) * (1 + ex.record.settings.fee_rate)
    cash += ex.record.settings.cash_buffer_usd + unit
    restarted.process_us_auto_buy(now)
    buys = [row for row in restored.results if row.side is Side.BUY]
    assert len(buys) == 1 and buys[0].qty == 1
    completed = restarted.execution_status(ex.id)
    assert completed['state'] == 'done' and completed['auto_remaining'] == []
    assert sum(row['qty'] for row in completed['excluded_buys']) == (
        sum(plan.excluded_buys.values()) + sum(row.trade_qty for row in plan.buys) - 1)
    cash += D('1000000')
    restarted.restore_auto_execution()
    restarted.process_us_auto_buy(now)
    assert restarted.execution_status(ex.id) == completed


def test_us_auto_buy_finishes_without_buys_when_credited_cash_cannot_buy_one_share(env, monkeypatch):
    app, broker, clock, _ = env
    cash = D('0')
    broker.overseas_buying_power_usd = lambda *args: cash
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=True)
    clock.t += 10
    monkeypatch.setattr(web.WebApp, '_us_sales_filled', staticmethod(lambda *_: True))
    app.process_us_auto_buy(now)
    assert ex.state == 'awaiting_buys'
    cash = D('1')
    app.process_us_auto_buy(now)
    assert ex.state == 'done' and all(row.side is Side.SELL for row in ex.results)
    assert app.execution_status(ex.id)['excluded_buys']
    assert '1주' in ex.log['auto_status']


def test_us_restart_keeps_the_durably_selected_batch_at_its_original_size(env, monkeypatch):
    app, broker, clock, _ = env
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=True)
    buy = ex.record.plan.buys[0]
    ex.log['selected_buys'] = {buy.symbol: 1}
    app._save(ex)
    clock.t += 10
    monkeypatch.setattr(web.WebApp, '_us_sales_filled', staticmethod(lambda *_: True))
    monkeypatch.setattr(broker, 'overseas_buying_power_usd', lambda *args: D('1000000'))
    restarted = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir)
    restarted.restore_auto_execution()
    restarted.process_us_auto_buy(now)
    result = restarted.execution_status(ex.id)
    assert result['state'] == 'done'
    assert [(row['symbol'], row['qty']) for row in result['results'] if row['side'] == 'buy'] == [(buy.symbol, 1)]


@pytest.mark.parametrize('buy_limit', [None, '300.00'])
def test_legacy_us_auto_buy_resumes_only_unsubmitted_shares_after_partial_batch(env, monkeypatch, buy_limit):
    from collections import Counter
    from dataclasses import replace

    app, broker, clock, _ = env
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=True, buy_limit=buy_limit)
    ex.log.pop('auto_one_batch')
    ex.log.pop('auto_cash_before_sales')
    app._save(ex)
    clock.t += 10
    monkeypatch.setattr(web.WebApp, '_us_sales_filled', staticmethod(lambda *_: True))
    plan = ex.record.plan
    fee = 1 + ex.record.settings.fee_rate
    cheapest = min(row.limit_price * fee for row in plan.buys)
    cash = plan.reserved_cash + ex.record.settings.cash_buffer_usd + cheapest
    broker.overseas_buying_power_usd = lambda *args: cash

    app.process_us_auto_buy(now)
    first, = [r for r in ex.results if r.side is Side.BUY]
    assert first.qty == 1 and first.limit_price * fee == cheapest
    assert ex.state == 'awaiting_buys'
    assert sum(r['qty'] for r in app.execution_status(ex.id)['auto_remaining']) == sum(r.trade_qty for r in plan.buys) - 1

    restarted = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir)
    restarted.restore_auto_execution()
    restored = restarted.executions[ex.id]
    assert restored.record.plan.buy_limit == (D(buy_limit) if buy_limit is not None else None)
    cash = plan.reserved_cash
    restarted.process_us_auto_buy(now)
    assert restored.results == ex.results

    cash = plan.reserved_cash + sum(r.trade_amount for r in plan.buys) * fee
    open_orders = broker.open_orders
    own_order, = open_orders()
    with monkeypatch.context() as blocker:
        blocker.setattr(broker, 'open_orders', lambda: [own_order, replace(own_order, order_no='external')])
        restarted.process_us_auto_buy(now)
        assert restored.results == ex.results
    restarted.process_us_auto_buy(now)
    restarted.process_us_auto_buy(now)

    assert restored.state == 'done' and restarted.execution_status(ex.id)['auto_remaining'] == []
    quantities = Counter()
    for result in restored.results:
        if result.side is Side.BUY:
            assert result.ok and result.order_no
            quantities[result.symbol, result.limit_price] += result.qty
    assert quantities == {(row.symbol, row.limit_price): row.trade_qty for row in plan.buys}
    assert len({r.order_no for r in restored.results}) == len(restored.results)
    if buy_limit is not None:
        assert sum(qty * price * fee for (_, price), qty in quantities.items()) <= D(buy_limit)


def test_us_auto_buy_restart_stops_when_partial_order_response_is_unresolved(env, monkeypatch):
    app, broker, _, _ = env
    ex, now = start_us_auto(env, monkeypatch, reuse_sale_proceeds=True)
    row = ex.record.plan.buys[0]
    ex.log['phase'] = 'buys'
    ex.log['pending_order'] = {'symbol': row.symbol, 'side': 'buy', 'qty': 1, 'status': 'submitting'}
    app._save(ex)
    before = orders_placed(broker)

    restarted = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir)
    restarted.restore_auto_execution()
    restarted.process_us_auto_buy(now)

    assert restarted.executions[ex.id].state == 'interrupted'
    assert orders_placed(broker) == before


def test_legacy_waiting_buy_reuses_sale_proceeds_after_explicit_confirmation(env, monkeypatch):
    from dataclasses import replace
    app, broker, clock, _ = env
    ex, now = start_us_auto(env, monkeypatch)
    ex.log.pop('auto_one_batch')
    ex.log.pop('auto_cash_before_sales')
    app._save(ex)
    sales = orders_placed(broker)
    path = f'/api/execute/{ex.id}/reuse-sale-proceeds'
    assert call(app, 'POST', path, {'confirm': True})[0] == 409
    clock.t += 10
    monkeypatch.setattr(app, '_us_sales_filled', lambda *args: True)
    snapshot = broker.snapshot
    monkeypatch.setattr(broker, 'snapshot', lambda **kwargs: replace(snapshot(**kwargs), cash=D('0')))
    app.process_us_auto_buy(now)
    assert app.execution_status(ex.id)['can_reuse_sale_proceeds']
    assert call(app, 'POST', path, {'confirm': 'true'})[0] == 400
    assert call(app, 'POST', path, {'confirm': True}, token=None)[0] == 403
    status = ok(app, 'POST', path, {'confirm': True})
    assert status['exec_id'] == ex.id and not status['can_reuse_sale_proceeds']
    assert orders_placed(broker) == sales
    assert call(app, 'POST', path, {'confirm': True})[0] == 409
    restored = web.WebApp(targets_path=app.targets_path, broker_factory=app.broker_factory, log_dir=app.log_dir, token="tok")
    restored.restore_auto_execution()
    monkeypatch.setattr(restored, '_us_sales_filled', lambda *args: True)
    broker.overseas_buying_power_usd = lambda *args: D('1000000')
    restored.process_us_auto_buy(now)
    restored.process_us_auto_buy(now)
    assert orders_placed(broker) == sales + len(ex.record.plan.buys)
    assert [(r.symbol, r.qty, r.limit_price) for r in restored.executions[ex.id].results if r.side == Side.BUY] == [
        (r.symbol, r.trade_qty, r.limit_price) for r in ex.record.plan.buys]
    assert call(restored, 'POST', path, {'confirm': True})[0] == 409
