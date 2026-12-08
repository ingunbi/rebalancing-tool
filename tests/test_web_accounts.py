"""한국투자 국내 조회와 미연결 계좌는 미국주식 실행에 영향을 주지 않습니다."""

import copy
import json

import pytest
import requests

from kis_rebalancer import web
from kis_rebalancer.config import ConfigError
from kis_rebalancer.demo import DemoBroker
from kis_rebalancer.kis_client import KISError
from kis_rebalancer.models import OrderResult

HOST = "127.0.0.1:8766"
KINDS = ("domestic", "pension", "irp", "isa")


class Domestic:
    def __init__(self):
        self.reads = []
        self.failure = None

    def profiles(self):
        return [{"kind": "domestic", "title": "한국투자 국내주식", "read_only": True,
                 "configured": True, "env": "real", "account": "12****78-01",
                 "broker": "한국투자증권", "source": "kis"}]

    def snapshot(self, kind):
        self.reads.append(kind)
        assert kind == "domestic"
        if self.failure:
            raise self.failure
        return {**self.profiles()[0], "status": "ok", "currency": "KRW", "as_of": "2026-11-27T03:00:00+09:00",
                "totals": {"holdings_value": "700000", "deposit": "20000", "orderable_cash": None},
                "holdings": [{"symbol": "005930", "name": "삼성전자", "qty": "10", "price": "70000"}],
                "notes": []}


@pytest.fixture
def setup(tmp_path):
    domestic = Domestic()
    def forbidden_factory(_):
        raise AssertionError("A read-only account route accessed the US trading broker")
    app = web.WebApp(targets_path=tmp_path / "nonexistent.yaml", broker_factory=forbidden_factory,
                     account_provider=domestic, token="test", allowed_hosts={HOST})
    return app, domestic


def request(app, method, path, body=None, *, token="test", host=HOST):
    headers = {"Host": host}
    if token is not None:
        headers["X-Rebalancer-Token"] = token
    response = app.handle(method, path, headers, json.dumps(body or {}).encode())
    return response.status, json.loads(response.body)


def test_profiles_and_domestic_snapshot_are_independent_of_us_broker(setup):
    app, domestic = setup
    status, result = request(app, "GET", "/api/accounts")
    assert status == 200 and [a["kind"] for a in result["accounts"]] == list(KINDS)
    assert all(a["read_only"] and a["broker"] == "한국투자증권" for a in result["accounts"])
    assert [a["configured"] for a in result["accounts"]] == [True, False, False, False]
    assert domestic.reads == []
    status, result = request(app, "GET", "/api/accounts/domestic")
    assert status == 200 and result["configured"] and result["currency"] == "KRW"
    assert result["totals"]["orderable_cash"] is None
    assert result["holdings"][0]["symbol"] == "005930"
    assert domestic.reads == ["domestic"]
    assert app.latest is None and app.executions == {}


@pytest.mark.parametrize("kind", KINDS[1:])
def test_unconnected_account_never_uses_default_account_or_old_holdings(setup, tmp_path, kind):
    app, domestic = setup
    # 이전 버전 파일이 남아 있어도 다른 계좌 잔고로 표시하지 않습니다.
    for filename in (".isa-holdings.json", ".sheet-holdings.json"):
        (tmp_path / filename).write_text('{"holdings": [{"symbol": "069500", "qty": "99"}]}')
    status, result = request(app, "GET", f"/api/accounts/{kind}")
    assert status == 200 and not result["configured"] and result["status"] == "unconfigured"
    assert result["broker"] == "한국투자증권" and result["source"] == "kis"
    assert result["account"] is None and result["env"] is None
    assert result["totals"] is None and result["holdings"] == [] and result["as_of"] is None
    assert "연결" in result["setup_message"] and domestic.reads == []
    if kind == "irp":
        assert "API 주문은 지원하지 않습니다" in result["setup_message"]


@pytest.mark.parametrize("path", ["/api/accounts", *(f"/api/accounts/{kind}" for kind in KINDS)])
def test_account_reads_require_valid_host_and_token(setup, path):
    app, domestic = setup
    assert request(app, "GET", path, token=None)[0] == 403
    assert request(app, "GET", path, token="wrong")[0] == 403
    assert request(app, "GET", path, host="evil.test")[0] == 403
    assert domestic.reads == []


@pytest.mark.parametrize("path", [f"/api/accounts/{kind}{suffix}" for kind in KINDS
                                  for suffix in ("", "/execute", "/buys", "/manual")])
def test_no_account_mutation_endpoints(setup, path):
    app, domestic = setup
    assert request(app, "POST", path, {"confirm": "yes", "qty": 1})[0] == 404
    assert domestic.reads == [] and app.executions == {}


def test_unknown_account_does_not_call_provider(setup):
    app, domestic = setup
    assert request(app, "GET", "/api/accounts/arbitrary")[0] == 404
    assert domestic.reads == []


@pytest.mark.parametrize("failure,status,code", [
    (KISError("DENIED", "조회 권한이 없습니다"), 502, "kis"),
    (ConfigError("조회 계좌 설정이 올바르지 않습니다"), 400, "config"),
    (requests.ConnectionError("account=SECRET-ACCOUNT"), 502, "account_connection"),
])
def test_failed_domestic_lookup_never_looks_like_an_empty_account(setup, failure, status, code):
    app, domestic = setup
    domestic.failure = failure
    response_status, result = request(app, "GET", "/api/accounts/domestic")
    assert response_status == status and result["code"] == code
    assert "holdings" not in result and "SECRET-ACCOUNT" not in json.dumps(result)


def test_no_provider_is_unconfigured_not_fake_zero_balance(tmp_path):
    app = web.WebApp(targets_path=tmp_path / "missing.yaml", broker_factory=lambda _: None, token="test")
    for kind in KINDS:
        status, result = request(app, "GET", f"/api/accounts/{kind}")
        assert status == 200 and not result["configured"]
        assert result["totals"] is None and result["status"] == "unconfigured"
    assert request(app, "POST", "/api/accounts/isa/manual", {})[0] == 404


def test_account_reads_preserve_active_us_execution(setup, tmp_path):
    app, _ = setup
    targets = tmp_path / "targets.yaml"
    targets.write_text("targets:\n  - {symbol: IEF, weight: 0.5}\n  - {symbol: IAU, weight: 0.5}\n", encoding="utf-8")
    broker = DemoBroker(fill_delay=300)
    app.targets_path = targets
    app.broker_factory = lambda _: broker
    app.log_dir = tmp_path / "logs"
    status, plan = request(app, "POST", "/api/plan")
    assert status == 200
    status, execution = request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    assert status == 200 and execution["state"] == "awaiting_buys"
    before = copy.deepcopy(app.executions[execution["exec_id"]].log)
    order_count = broker._seq
    for kind in KINDS:
        assert request(app, "GET", f"/api/accounts/{kind}")[0] == 200
    assert request(app, "POST", "/api/accounts/isa/manual", {"deposit": "100", "holdings": []})[0] == 404
    assert app.executions[execution["exec_id"]].log == before
    assert app.executions[execution["exec_id"]].state == "awaiting_buys"
    assert app.latest is None and broker._seq == order_count


def test_confirmed_holiday_rejection_has_correct_phase_without_buys(setup, tmp_path):
    app, _ = setup
    targets = tmp_path / "targets.yaml"
    targets.write_text("targets:\n  - {symbol: IEF, weight: 0.5}\n  - {symbol: IAU, weight: 0.5}\n", encoding="utf-8")
    class RejectingBroker(DemoBroker):
        calls = 0
        def place_order(self, side, symbol, exchange, qty, limit_price):
            self.calls += 1
            return OrderResult(symbol, side, qty, limit_price, False, message="[APBK1664] 금일은 해외 휴장일로 주문이 불가합니다.")
    broker = RejectingBroker()
    app.targets_path, app.log_dir = targets, tmp_path / "logs"
    app.broker_factory = lambda _: broker
    status, plan = request(app, "POST", "/api/plan")
    assert status == 200  # 휴장 비교 자체를 차단하지 않습니다.
    status, error = request(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    assert status == 502 and broker.calls == 1
    execution = error["execution"]
    assert execution["phase"] == execution["failure_phase"] == "sells"
    assert execution["failure_kind"] == "rejected" and execution["pending_order"]["status"] == "rejected"
    assert "이번 실행에서 접수된 주문은 없습니다" in error["error"]
    assert request(app, "POST", f"/api/execute/{execution['exec_id']}/buys")[0] == 409
    assert broker.calls == 1


def test_demo_accounts_each_show_their_own_fake_holdings(tmp_path):
    from kis_rebalancer.domestic import AccountProvider

    def forbidden(_):
        raise AssertionError("Unexpected trading broker access")
    app = web.WebApp(targets_path=tmp_path / "unused.yaml", broker_factory=forbidden,
                     account_provider=AccountProvider(env_file=tmp_path / "absent.env", demo=True), token="test")
    status, result = request(app, "GET", "/api/accounts/domestic")
    assert status == 200 and result["env"] == "demo" and result["configured"]
    assert result["holdings"] and result["currency"] == "KRW" and result["read_only"]
    symbols = {"domestic": {row["symbol"] for row in result["holdings"]}}
    for kind in KINDS[1:]:
        status, result = request(app, "GET", f"/api/accounts/{kind}")
        assert status == 200 and result["configured"] and result["env"] == "demo"
        assert result["holdings"] and result["read_only"]
        assert any("가짜 계좌" in note for note in result["notes"])
        symbols[kind] = {row["symbol"] for row in result["holdings"]}
    # 데모에서도 다른 계좌의 보유 종목을 재사용하지 않습니다.
    assert all(not (symbols[a] & symbols[b]) for a in symbols for b in symbols if a < b)


@pytest.mark.parametrize("demo", [True, False])
def test_server_wires_only_domestic_provider_without_opening_network(tmp_path, monkeypatch, demo):
    from kis_rebalancer.domestic import AccountProvider

    captured = {}
    class Server:
        server_address = ("127.0.0.1", 8766)
        def serve_forever(self):
            pass
        def server_close(self):
            pass
    monkeypatch.setattr(web, "bind", lambda _: Server())
    monkeypatch.setattr(web, "make_handler", lambda app: captured.setdefault("app", app))
    assert web.serve(targets_path=str(tmp_path / "targets.yaml"), env_file=str(tmp_path / "absent.env"),
                     demo=demo, port=8766, open_browser=False) == 0
    app = captured["app"]
    assert isinstance(app.account_provider, AccountProvider)
    assert app.account_provider.env_file == str(tmp_path / "absent.env")
    assert app.account_provider.demo is demo
    assert not hasattr(app, "isa_ledger") and not hasattr(app, "sheet_portfolios")
