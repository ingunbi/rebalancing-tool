"""웹 목표 비중·현금 예산 편집. 가짜 계좌만 사용하며 외부 API는 호출하지 않습니다."""

import json
from decimal import Decimal as D

import pytest

from kis_rebalancer import preferences, web
from kis_rebalancer.models import AccountSnapshot, Position


HOST = "127.0.0.1:8765"
HEADERS = {"Host": HOST, "X-Rebalancer-Token": "test-token"}
YAML = """# 원본 주석 보존
name: 테스트
targets:
  - {symbol: AAA, weight: 0.4, label: 첫 종목, exchange: NASD}
  - {symbol: BBB, weight: 0.6, label: 둘째 종목, exchange: NYSE}
settings:
  fee_rate: 0.001
  cash_buffer_usd: 15
"""


class FakeBroker:
    is_real = False
    account_label = "가짜 계좌"

    def __init__(self):
        self.reads = 0
        self.positions = {
            "AAA": Position("AAA", "첫 종목", "NASD", 10, 10, D("10"), D("10")),
            "BBB": Position("BBB", "둘째 종목", "NYSE", 20, 20, D("20"), D("20")),
        }

    def snapshot(self, *, cash_reference=None):
        self.reads += 1
        return AccountSnapshot(self.positions, D("1000"))

    def quote(self, symbol, exchange=None):
        p = self.positions[symbol]
        return p.price, p.exchange

    def open_orders(self):
        return []

    def place_order(self, *args):
        raise AssertionError("설정/계획 테스트에서는 주문 단계에 들어가면 안 됩니다.")


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "targets.yaml"
    path.write_text(YAML, encoding="utf-8")
    broker = FakeBroker()
    app = web.WebApp(targets_path=path, broker_factory=lambda settings: broker,
                     token="test-token", allowed_hosts={HOST}, log_dir=tmp_path / "logs")
    return app, broker, path


def call(app, method, path, data=None, *, raw=None):
    body = raw if raw is not None else json.dumps(data or {}).encode()
    response = app.handle(method, path, HEADERS, body)
    return response.status, json.loads(response.body)


def ok(app, method, path, data=None):
    status, result = call(app, method, path, data)
    assert status == 200, result
    return result


def edited(mode="amount", value="250.00"):
    return {"weights": {"AAA": "35.25", "BBB": "54.75"}, "cash_usage": {"mode": mode, "value": value}}


def test_get_defaults_without_account_queries(env):
    app, broker, _ = env
    result = ok(app, "GET", "/api/preferences")
    assert {k: D(v) for k, v in result["weights"].items()} == {"AAA": D("40"), "BBB": D("60")}
    assert result["cash_usage"] == {"mode": "all", "value": "0"}
    assert result["defaults"]["weights"] == result["weights"]
    assert result["saved"] is False and broker.reads == 0


def test_preview_applies_weights_and_cash_without_saving(env):
    app, _, path = env
    result = ok(app, "POST", "/api/plan", edited())
    assert result["cash"] == 250 and result["total_value"] == 750
    assert result["account_cash"] == "1000"
    assert D(result["reserved_cash"]) == D("750")
    assert D(result["account_total_value"]) == D("1500")
    assert D(result["account_est_cash_after"]) == D(str(result["est_cash_after"])) + D("750")
    assert result["cash_target_weight"] == .1
    assert [r["target_weight"] for r in result["rows"]] == [.3525, .5475]
    assert result["preferences"] == edited()
    assert path.read_text(encoding="utf-8") == YAML
    assert not preferences.path_for(path).exists()


def test_save_is_separate_atomic_and_survives_new_app(env):
    app, broker, path = env
    result = ok(app, "POST", "/api/preferences", edited("percent", "25.125"))
    assert result["saved"] is True and broker.reads == 0
    assert path.read_text(encoding="utf-8") == YAML
    saved_path = preferences.path_for(path)
    assert saved_path.name == "targets.yaml.web.json"
    assert json.loads(saved_path.read_text()) == edited("percent", "25.125")
    assert list(path.parent.glob("*.tmp")) == []
    app2 = web.WebApp(targets_path=path, broker_factory=lambda settings: broker,
                      token="test-token", allowed_hosts={HOST})
    assert ok(app2, "GET", "/api/preferences")["weights"] == edited()["weights"]
    plan = ok(app2, "POST", "/api/plan", {})
    assert plan["cash"] == 251.25 and plan["settings"]["cash_buffer_usd"] == 15


def test_partial_override_preserves_saved_other_setting(env):
    app, _, _ = env
    ok(app, "POST", "/api/preferences", edited())
    plan = ok(app, "POST", "/api/plan", {"weights": {"AAA": "25", "BBB": "75"}})
    assert plan["preferences"]["cash_usage"] == edited()["cash_usage"]
    plan2 = ok(app, "POST", "/api/plan", {"cash_usage": {"mode": "all", "value": "0"}})
    assert plan2["preferences"]["weights"] == edited()["weights"]
    assert plan2["cash"] == 1000


def test_persisted_buy_limit_applies_until_explicitly_cleared(env):
    app, _, _ = env
    saved = ok(app, "POST", "/api/preferences", {**edited(), "buy_limit": "30.00"})
    assert saved["buy_limit"] == "30.00"
    assert ok(app, "POST", "/api/plan", edited())["buy_limit"] == 30
    cleared = ok(app, "POST", "/api/preferences", {**edited(), "buy_limit": None})
    assert "buy_limit" not in cleared and ok(app, "POST", "/api/plan", {})["buy_limit"] is None


@pytest.mark.parametrize("payload", [
    {"weights": {"AAA": "100"}},
    {"weights": {"AAA": "50", "BBB": "40", "CCC": "10"}},
    {"weights": {"AAA": "60", "BBB": "40.0001"}},
    {"weights": {"AAA": "-1", "BBB": "50"}},
    {"weights": {"AAA": "NaN", "BBB": "50"}},
    {"weights": {"AAA": "Infinity", "BBB": "50"}},
    {"weights": {"AAA": True, "BBB": "50"}},
    {"weights": None},
    {"cash_usage": {"mode": "percent", "value": "100.001"}},
    {"cash_usage": {"mode": "amount", "value": "-1"}},
    {"cash_usage": {"mode": "amount", "value": "NaN"}},
    {"cash_usage": {"mode": "amount"}},
    {"cash_usage": {"mode": "unknown", "value": "1"}},
    {"cash_usage": None},
])
@pytest.mark.parametrize("endpoint", ["/api/plan", "/api/preferences"])
def test_invalid_edit_disables_old_plan_and_does_not_query_account(env, payload, endpoint):
    app, broker, _ = env
    first = ok(app, "POST", "/api/plan", {})
    reads = broker.reads
    status, error = call(app, "POST", endpoint, payload)
    assert status == 400 and error["code"] == "preferences"
    assert broker.reads == reads and app.latest is None
    status, error = call(app, "POST", "/api/execute", {"plan_id": first["plan_id"], "confirm": "yes"})
    assert status == 409 and error["code"] == "stale_plan"


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"weights":NaN}', b'{"cash_usage":{},"cash_usage":{}}'])
@pytest.mark.parametrize("endpoint", ["/api/plan", "/api/preferences", "/api/plan/"])
def test_invalid_json_also_invalidates_plan(env, body, endpoint):
    app, _, _ = env
    ok(app, "POST", "/api/plan", {})
    status, _ = call(app, "POST", endpoint, raw=body)
    assert status == 400 and app.latest is None


def test_new_preview_and_save_invalidate_old_plan(env):
    app, _, _ = env
    first = ok(app, "POST", "/api/plan", {})
    second = ok(app, "POST", "/api/plan", edited())
    assert first["plan_id"] != second["plan_id"]
    assert call(app, "POST", "/api/execute", {"plan_id": first["plan_id"], "confirm": "yes"})[0] == 409
    ok(app, "POST", "/api/preferences", edited())
    assert app.latest is None


def test_failed_account_query_does_not_leave_executable_plan(env, monkeypatch):
    app, broker, _ = env
    ok(app, "POST", "/api/plan", {})
    monkeypatch.setattr(broker, "open_orders", lambda: (_ for _ in ()).throw(RuntimeError("가짜 조회 실패")))
    assert call(app, "POST", "/api/plan", {})[0] == 500
    assert app.latest is None


def test_execution_preserves_preferences_and_blocks_editing(env):
    app, _, path = env
    chosen = {"weights": {"AAA": "40", "BBB": "60"}, "cash_usage": {"mode": "percent", "value": "50"}}
    plan = ok(app, "POST", "/api/plan", chosen)
    assert plan["sell_count"] == 0
    started = ok(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    for endpoint in ("/api/plan", "/api/preferences"):
        status, result = call(app, "POST", endpoint, edited())
        assert status == 409 and result["code"] == "busy"
    recovered = ok(app, "GET", "/api/status")["active_execution"]
    assert recovered["plan"]["preferences"] == chosen
    assert recovered["exec_id"] == started["exec_id"]
    assert not preferences.path_for(path).exists()


@pytest.mark.parametrize("content", [
    "{broken", "[]", '{"weights":{},"cash_usage":{"mode":"all","value":"0"}}',
    '{"weights":{"AAA":"NaN","BBB":"50"},"cash_usage":{"mode":"all","value":"0"}}',
    '{"weights":{"AAA":"40","BBB":"60"},"cash_usage":{"mode":"percent","value":"101"}}',
    '{"weights":{"AAA":"40","BBB":"60"},"cash_usage":{"mode":"all","value":NaN}}',
])
def test_corrupt_saved_settings_report_defaults_and_can_be_replaced(env, content):
    app, _, path = env
    preferences.path_for(path).write_text(content)
    status, error = call(app, "GET", "/api/preferences")
    assert status == 400 and error["code"] == "preferences"
    assert set(error["defaults"]["weights"]) == {"AAA", "BBB"}
    assert call(app, "POST", "/api/plan", {})[0] == 400
    assert ok(app, "POST", "/api/plan", edited())["preferences"] == edited()
    ok(app, "POST", "/api/preferences", edited())
    assert ok(app, "GET", "/api/preferences")["saved"] is True
    assert path.read_text(encoding="utf-8") == YAML


def test_atomic_save_failure_preserves_existing_file(env, monkeypatch):
    app, _, path = env
    ok(app, "POST", "/api/preferences", edited())
    before = preferences.path_for(path).read_bytes()
    def fail_replace(source, destination):
        raise OSError("가짜 저장 오류")
    monkeypatch.setattr(preferences.os, "replace", fail_replace)
    status, error = call(app, "POST", "/api/preferences", edited("all", "0"))
    assert status == 400 and error["code"] == "preferences"
    assert preferences.path_for(path).read_bytes() == before
    assert list(path.parent.glob("*.tmp")) == []


def test_decimal_percentages_are_not_rounded_through_float(env):
    app, _, _ = env
    chosen = {"weights": {"AAA": "33.333333333333333333", "BBB": "66.666666666666666667"},
              "cash_usage": {"mode": "percent", "value": "12.34567890123456789"}}
    assert ok(app, "POST", "/api/preferences", chosen)["weights"] == chosen["weights"]
    assert ok(app, "GET", "/api/preferences")["cash_usage"] == chosen["cash_usage"]


def test_amount_over_account_cash_invalidates_prior_plan(env):
    app, _, _ = env
    ok(app, "POST", "/api/plan", {})
    status, error = call(app, "POST", "/api/plan", edited("amount", "1000.01"))
    assert status == 400 and error["code"] == "plan"
    assert app.latest is None


def test_changed_target_symbols_reject_saved_preferences(env):
    app, _, path = env
    ok(app, "POST", "/api/preferences", edited())
    path.write_text(YAML.replace("symbol: BBB", "symbol: CCC"), encoding="utf-8")
    status, error = call(app, "GET", "/api/preferences")
    assert status == 400 and error["code"] == "preferences"
    assert set(error["defaults"]["weights"]) == {"AAA", "CCC"}
