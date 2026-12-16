"""웹 목표 비중·현금 예산 편집. 가짜 계좌만 사용하며 외부 API는 호출하지 않습니다."""

import json
from dataclasses import replace
from decimal import Decimal as D

import pytest

from kis_rebalancer import preferences, rebalance, web
from kis_rebalancer.models import AccountSnapshot, PlanRow, Position, Settings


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
        self.quote_calls = []
        self.book = {"bid": "24.00", "ask": "30.00"}
        self.positions = {
            "AAA": Position("AAA", "첫 종목", "NASD", 10, 10, D("10"), D("10")),
            "BBB": Position("BBB", "둘째 종목", "NYSE", 20, 20, D("20"), D("20")),
        }

    def snapshot(self, *, cash_reference=None):
        self.reads += 1
        return AccountSnapshot(self.positions, D("1000"))

    def quote(self, symbol, exchange=None):
        self.quote_calls.append((symbol, exchange))
        if symbol == "VOO":
            return D("25"), "AMEX"
        p = self.positions[symbol]
        return p.price, p.exchange

    def open_orders(self):
        return []

    def best_quote(self, symbol, exchange):
        assert (symbol, exchange) == ("VOO", "AMEX")
        return self.book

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


def custom_symbols():
    return {**edited(), "symbols": ["VOO", "AAA"], "weights": {"AAA": "35.25", "VOO": "54.75"}}


def test_get_defaults_without_account_queries(env):
    app, broker, _ = env
    result = ok(app, "GET", "/api/preferences")
    assert {k: D(v) for k, v in result["weights"].items()} == {"AAA": D("40"), "BBB": D("60")}
    assert result["cash_usage"] == {"mode": "all", "value": "0"}
    assert result["defaults"]["weights"] == result["weights"]
    assert "symbols" not in result and "symbols" not in result["defaults"]
    assert result["saved"] is False and broker.reads == 0


def test_bare_us_plan_keeps_implied_offset_without_saving_defaults(env):
    app, _, path = env
    plan = ok(app, "POST", "/api/plan", {})
    assert plan["price_mode"] == "offset"
    assert "price_mode" not in plan["preferences"]
    assert not preferences.path_for(path).exists()


def test_legacy_settings_load_without_migrating_their_file(env):
    app, _, path = env
    saved_path = preferences.path_for(path)
    original = json.dumps(edited(), indent=4).encode() + b"\n"
    saved_path.write_bytes(original)

    result = ok(app, "GET", "/api/preferences")
    assert result["saved"] is True and "symbols" not in result
    assert result["weights"] == edited()["weights"]
    assert "price_mode" not in result
    plan = ok(app, "POST", "/api/plan", {})
    assert plan["price_mode"] == "offset"
    assert plan["preferences"] == edited()
    assert saved_path.read_bytes() == original
    assert path.read_text(encoding="utf-8") == YAML


def test_explicit_us_offset_survives_read_and_partial_update(env):
    app, _, path = env
    chosen = {**edited(), "price_mode": "offset"}
    assert ok(app, "POST", "/api/preferences", chosen)["price_mode"] == "offset"
    saved_path = preferences.path_for(path)
    assert json.loads(saved_path.read_bytes()) == chosen
    assert ok(app, "GET", "/api/preferences")["price_mode"] == "offset"

    updated = ok(app, "POST", "/api/preferences", {"band_pp": "2"})
    assert updated["price_mode"] == "offset"
    expected = {**chosen, "band_pp": "2"}
    assert json.loads(saved_path.read_bytes()) == expected
    plan = ok(app, "POST", "/api/plan", {})
    assert plan["price_mode"] == "offset"
    assert plan["preferences"] == expected


def test_custom_symbols_compare_can_remove_a_holding_and_find_new_quote(env):
    app, broker, path = env
    chosen = custom_symbols()
    result = ok(app, "POST", "/api/plan", chosen)

    assert result["preferences"] == chosen
    assert [row["symbol"] for row in result["rows"]] == chosen["symbols"]
    assert [row["symbol"] for row in result["ignored"]] == ["BBB"]
    assert result["rows"][0]["exchange"] == "AMEX"
    assert result["rows"][1]["label"] == "첫 종목"
    assert broker.quote_calls == [("VOO", None), ("AAA", "NASD")]
    assert result["cash_target_weight"] == .1
    assert not preferences.path_for(path).exists()


def test_custom_symbols_save_and_restore_in_original_order(env):
    app, broker, path = env
    chosen = custom_symbols()
    result = ok(app, "POST", "/api/preferences", chosen)

    assert result["saved"] is True and result["symbols"] == chosen["symbols"]
    assert broker.reads == 0
    assert path.read_text(encoding="utf-8") == YAML
    assert json.loads(preferences.path_for(path).read_bytes()) == chosen
    assert list(path.parent.glob("*.tmp")) == []

    app2 = web.WebApp(targets_path=path, broker_factory=lambda settings: broker,
                      token="test-token", allowed_hosts={HOST})
    restored = ok(app2, "GET", "/api/preferences")
    assert restored["symbols"] == chosen["symbols"]
    assert list(restored["weights"]) == chosen["symbols"]
    assert "symbols" not in restored["defaults"]
    assert ok(app2, "POST", "/api/plan", {})["preferences"] == chosen


def test_custom_symbols_keep_saved_list_on_implicit_overrides(env):
    app, _, path = env
    chosen = custom_symbols()
    ok(app, "POST", "/api/preferences", chosen)
    new_weights = {"AAA": "20", "VOO": "60"}
    result = ok(app, "POST", "/api/plan", {"weights": new_weights})
    assert result["preferences"] == {**chosen, "weights": new_weights}
    cash_only = {"cash_usage": {"mode": "percent", "value": "50"}}
    result = ok(app, "POST", "/api/plan", cash_only)
    assert result["preferences"] == {**chosen, **cash_only}
    result = ok(app, "POST", "/api/plan", {"weights": new_weights, **cash_only, "buy_limit": None})
    assert result["preferences"] == {**chosen, "weights": new_weights, **cash_only}
    assert json.loads(preferences.path_for(path).read_bytes()) == chosen


def test_complete_custom_draft_recovers_damaged_saved_settings(env):
    app, _, path = env
    saved_path = preferences.path_for(path)
    saved_path.write_bytes(b"{broken")
    chosen = custom_symbols()
    draft = {**chosen, "buy_limit": None}

    assert ok(app, "POST", "/api/plan", draft)["preferences"] == chosen
    assert saved_path.read_bytes() == b"{broken"
    assert ok(app, "POST", "/api/preferences", draft)["symbols"] == chosen["symbols"]
    assert json.loads(saved_path.read_bytes()) == chosen
    assert path.read_text(encoding="utf-8") == YAML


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


def test_simulation_replaces_only_plan_cash_and_cannot_be_executed(env):
    app, _, path = env
    saved = edited("amount", "250.00")
    ok(app, "POST", "/api/preferences", saved)
    saved_path = preferences.path_for(path)
    previous = saved_path.read_bytes()

    plan = ok(app, "POST", "/api/plan", {"cash_usage": {"mode": "simulation", "value": "2000.00"}})
    assert plan["simulation"] is True and plan["has_trades"] is True
    assert plan["cash"] == 2000 and plan["total_value"] == 2500
    assert D(plan["account_cash"]) == D("1000")
    assert D(plan["account_total_value"]) == D("1500")
    status, result = call(app, "POST", "/api/execute", {"plan_id": plan["plan_id"], "confirm": "yes"})
    assert status == 400 and result["code"] == "simulation"
    assert app.executions == {}
    assert saved_path.read_bytes() == previous

    actual = ok(app, "POST", "/api/plan", {})
    assert actual["simulation"] is False and actual["preferences"] == saved
    assert actual["cash"] == 250 and actual["plan_id"] != plan["plan_id"]


def test_us_price_mode_and_fee_are_applied_before_trimming_buy_limit(env):
    app, broker, _ = env
    draft = {"symbols": ["VOO"], "weights": {"VOO": "100"}, "fee_pct": "1",
             "cash_usage": {"mode": "amount", "value": "100"}, "buy_limit": "60"}
    current = ok(app, "POST", "/api/plan", {**draft, "price_mode": "current"})
    assert current["settings"]["fee_rate"] == .01
    assert current["rows"][0]["limit_price"] == 25
    assert current["rows"][0]["trade_qty"] == 2
    best = ok(app, "POST", "/api/plan", {**draft, "price_mode": "best"})
    assert best["price_mode"] == "best"
    assert best["rows"][0]["limit_price"] == 30
    assert best["rows"][0]["trade_qty"] == 1
    assert D(str(best["buy_amount"])) * D("1.01") <= D("60")

    broker.book = {"bid": "24.00", "ask": ""}
    status, result = call(app, "POST", "/api/plan", {**draft, "price_mode": "best"})
    assert status == 400 and "상대 1호가" in result["error"]
    assert app.latest is None


def test_us_advanced_overrides_persist_and_can_return_to_yaml_defaults(env):
    app, _, path = env
    chosen = {**edited(), "fee_pct": "0.13", "band_pp": "3.5", "min_trade": "250",
              "unmanaged": "require", "price_mode": "current"}
    saved = ok(app, "POST", "/api/preferences", chosen)
    assert saved["price_mode"] == "current"
    assert json.loads(preferences.path_for(path).read_bytes()) == chosen
    plan = ok(app, "POST", "/api/plan", {})
    assert plan["settings"]["fee_rate"] == .0013
    assert plan["settings"]["band_pct"] == 3.5
    assert plan["settings"]["min_trade_usd"] == 250
    assert plan["settings"]["unmanaged"] == "require"
    assert call(app, "POST", "/api/plan", {**custom_symbols(), "unmanaged": "require"})[0] == 400

    cleared = ok(app, "POST", "/api/preferences",
                 {"fee_pct": None, "band_pp": None, "min_trade": None, "unmanaged": None, "price_mode": "offset"})
    assert cleared["weights"] == chosen["weights"] and cleared["cash_usage"] == chosen["cash_usage"]
    default = ok(app, "POST", "/api/plan", {})
    assert default["settings"]["fee_rate"] == .001
    assert default["settings"]["min_trade_usd"] == 0
    assert default["settings"]["unmanaged"] == "ignore"
    assert default["price_mode"] == "offset"
    assert path.read_text(encoding="utf-8") == YAML


def test_large_cash_trim_matches_legacy_greedy_order(monkeypatch):
    rows = [
        PlanRow("AAA", "A", "NASD", D("1"), 0, D(".31"), D(0), 15000, 15000, limit_price=D("1.01")),
        PlanRow("BBB", "B", "NYSE", D("1"), 0, D(".31"), D(0), 15000, 15000, limit_price=D("1.02")),
        PlanRow("CCC", "C", "AMEX", D("4"), 0, D(".38"), D(0), 5000, 5000, limit_price=D("4.05")),
    ]
    cash, total, settings = D("25000"), D("50000"), Settings(fee_rate=D(".001"))
    actual = [replace(row) for row in rows]
    actual_warnings = []
    actual_cash = rebalance.fit_buys_to_cash(actual, cash, total, settings, actual_warnings)

    monkeypatch.setattr(rebalance, "_cash_trim_prefix", lambda *args: {})
    expected_warnings = []
    expected_cash = rebalance.fit_buys_to_cash(rows, cash, total, settings, expected_warnings)
    assert actual_cash == expected_cash
    assert actual == rows and actual_warnings == expected_warnings


def test_extreme_simulation_does_not_trim_billions_of_shares_individually(env, monkeypatch):
    app, _, _ = env
    original = rebalance._buy_cost
    calls = 0

    def counted(row, fee):
        nonlocal calls
        calls += 1
        assert calls <= 40, "simulation would trim shares one at a time"
        return original(row, fee)

    monkeypatch.setattr(rebalance, "_buy_cost", counted)
    draft = {"symbols": ["VOO"], "weights": {"VOO": "100"}, "fee_pct": "1", "price_mode": "best",
             "cash_usage": {"mode": "simulation", "value": "1000000000000"}}
    plan = ok(app, "POST", "/api/plan", draft)
    limit = D("30") * D("1.01")
    assert plan["simulation"] is True
    assert plan["rows"][0]["trade_qty"] == int((D("1000000000000") - 15) // limit)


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
    {"symbols": None, "weights": {}},
    {"symbols": "AAA", "weights": {"AAA": "100"}},
    {"symbols": [], "weights": {}},
    {"symbols": ["AAA", "AAA"], "weights": {"AAA": "100"}},
    {"symbols": [f"T{n}" for n in range(31)], "weights": {f"T{n}": "1" for n in range(31)}},
    {"symbols": ["1AAA"], "weights": {"1AAA": "100"}},
    {"symbols": ["voo"], "weights": {"voo": "100"}},
    {"symbols": ["A.B-"], "weights": {"A.B-": "100"}},
    {"symbols": ["A" * 16], "weights": {"A" * 16: "100"}},
    {"symbols": ["VOO"]},
    {"symbols": ["VOO"], "weights": {"AAA": "100"}},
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
