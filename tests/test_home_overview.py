"""The home reads every holding without modifying plans, orders, or preferences."""

import copy
import json
from decimal import Decimal as D

import pytest
import requests

from kis_rebalancer import web
from kis_rebalancer.config import ConfigError
from kis_rebalancer.models import AccountSnapshot, Position
from kis_rebalancer.web_auth import PasswordAuth, hash_password


HOST = "127.0.0.1:8766"


class ReadOnlyBroker:
    is_real = True
    is_demo = False
    account_label = "12****78-01"

    def __init__(self):
        self.failure = None
        self.fx = None
        self.reads = []
        self.balance = AccountSnapshot({
            "IEF": Position("IEF", "Treasury", "NASD", 10, 10, D("80"), D("90")),
            "AAPL": Position("AAPL", "Not a rebalance target", "NASD", 2, 2, D("170"), D("200")),
        }, D("123.45"), "현금 = USD 주문가능금액 $123.45")

    def snapshot(self, *, cash_reference=None):
        self.reads.append(cash_reference)
        if self.failure:
            raise self.failure
        return self.balance

    def usd_krw_valuation_rate(self):
        if isinstance(self.fx, Exception):
            raise self.fx
        return self.fx

    def __getattr__(self, name):
        raise AssertionError(f"Home must not use broker.{name}")


class Domestic:
    def __init__(self):
        self.failure = None
        self.reads = 0
        self.result = {
            "kind": "domestic", "title": "한국투자 국내주식", "broker": "한국투자증권", "source": "kis",
            "configured": True, "status": "ok", "env": "real", "account": "12****78-01", "currency": "KRW",
            "as_of": "2026-11-27T10:00:00+09:00", "setup_message": "", "notes": [],
            "totals": {"total_value": "99999999", "holdings_value": "700000", "deposit": "20000",
                       "purchase_value": "650000", "pnl": "50000"},
            "holdings": [{"symbol": "005930", "qty": "10"}],
        }

    def snapshot(self, kind):
        assert kind == "domestic"
        self.reads += 1
        if self.failure:
            raise self.failure
        return copy.deepcopy(self.result)


@pytest.fixture
def setup(tmp_path):
    targets = tmp_path / "targets.yaml"
    targets.write_text("targets:\n  - {symbol: IEF, weight: 1}\nsettings:\n  cash_source: usd+krw\n")
    broker, domestic, settings_seen = ReadOnlyBroker(), Domestic(), []

    def factory(settings):
        settings_seen.append(settings)
        return broker

    app = web.WebApp(targets_path=targets, broker_factory=factory, account_provider=domestic,
                     token="test", allowed_hosts={HOST}, log_dir=tmp_path / "logs")
    return app, broker, domestic, settings_seen


def request(app, *, method="GET", token="test", host=HOST, cookie=None):
    headers = {"Host": host}
    if token is not None:
        headers["X-Rebalancer-Token"] = token
    if cookie:
        headers["Cookie"] = cookie
    response = app.handle(method, "/api/overview", headers)
    return response.status, json.loads(response.body)


def by_currency(result, currency):
    return next(row for row in result["currency_totals"] if row["currency"] == currency)


def test_home_includes_unmanaged_holdings_without_double_counting_currencies(setup):
    app, broker, domestic, settings_seen = setup
    status, result = request(app)
    assert status == 200
    assert [row["kind"] for row in result["accounts"]] == ["us", "domestic", "pension", "irp", "isa"]
    us, krw, *unconnected = result["accounts"]
    assert us["totals"] == {"holdings_value": "1300", "cash": "123.45", "total_value": "1423.45",
                            "purchase_value": "1140", "pnl": "160"}
    assert us["holding_count"] == 2 and us["cash_label"] == "USD 주문가능금액"
    assert all(settings.cash_source == "usd" for settings in settings_seen)
    assert krw["totals"]["total_value"] == "720000", "Never use the account-wide KRW conversion total"
    assert krw["cash_label"] == "원화 예수금"
    assert all(row["totals"] is None and row["status"] == "unconfigured" for row in unconnected)
    assert by_currency(result, "USD")["total_value"] == "1423.45"
    assert not by_currency(result, "USD")["partial"]
    assert by_currency(result, "KRW")["total_value"] == "720000"
    assert by_currency(result, "KRW")["partial"]
    assert by_currency(result, "KRW")["available_count"] == 1
    assert by_currency(result, "KRW")["expected_count"] == 4
    assert result["summary"] == {"available_count": 2, "configured_count": 2, "error_count": 0, "unconfigured_count": 3}
    assert broker.reads[0].symbol == "IEF" and domestic.reads == 1
    assert app.latest is None and not app.executions


def test_home_does_not_add_unsettled_buy_cash_to_filled_holdings(setup):
    app, _, domestic, _ = setup
    domestic.result['totals'].update(deposit='60000000', cash_d2='22500000', holdings_value='35000000')
    status, result = request(app)
    assert status == 200
    domestic_view = result["accounts"][1]
    assert domestic_view["cash_label"] == "D+2 정산예수금"
    assert domestic_view["totals"]["cash"] == "22500000"
    assert by_currency(result, "KRW")["total_value"] == "57500000"


def test_home_converts_and_combines_native_totals_once(setup):
    app, broker, _, _ = setup
    broker.fx = D('1300')
    _, result = request(app)
    assert result['exchange_rate']['krw_per_usd'] == '1300'
    assert result['exchange_rate']['source'] == '한투 최초고시환율'
    assert result['combined_total']['KRW'] == '2570485.00'
    assert D(result['combined_total']['USD']) == D('1423.45') + D('720000') / D('1300')
    assert result['combined_total']['partial']
    assert by_currency(result, 'USD')['total_value'] == '1423.45'
    assert by_currency(result, 'KRW')['total_value'] == '720000'


def test_missing_rate_keeps_native_balances_available(setup):
    app, broker, _, _ = setup
    broker.fx = requests.ConnectionError('fx unavailable')
    _, result = request(app)
    assert result['exchange_rate'] is None and result['combined_total'] is None
    assert by_currency(result, 'USD')['total_value'] == '1423.45'
    assert by_currency(result, 'KRW')['total_value'] == '720000'


@pytest.mark.parametrize("failed", ["us", "domestic"])
def test_one_failed_account_does_not_hide_others_or_look_like_zero(setup, failed):
    app, broker, domestic, _ = setup
    source = broker if failed == "us" else domestic
    source.failure = requests.ConnectionError("SECRET-ACCOUNT URL AND TOKEN")
    status, result = request(app)
    assert status == 200
    account = next(row for row in result["accounts"] if row["kind"] == failed)
    assert account["status"] == "error" and account["totals"] is None
    currency = "USD" if failed == "us" else "KRW"
    assert by_currency(result, currency)["total_value"] is None
    assert by_currency(result, currency)["available_count"] == 0
    assert by_currency(result, currency)["partial"]
    assert result["summary"]["available_count"] == 1
    assert result["summary"]["error_count"] == 1
    assert "SECRET" not in json.dumps(result)


def test_missing_balance_fields_are_partial_not_zero(setup):
    app, _, domestic, _ = setup
    domestic.result["totals"]["deposit"] = None
    status, result = request(app)
    assert status == 200
    assert result["accounts"][1]["status"] == "partial"
    assert result["accounts"][1]["totals"]["total_value"] is None
    assert by_currency(result, "KRW")["cash"] is None
    assert by_currency(result, "KRW")["holdings_value"] == "700000"
    assert by_currency(result, "KRW")["total_value"] is None


def test_real_zero_balances_remain_zero(setup):
    app, broker, domestic, _ = setup
    broker.balance = AccountSnapshot({}, D("0"))
    domestic.result["totals"].update(holdings_value="0", deposit="0")
    _, result = request(app)
    assert all(by_currency(result, currency)["total_value"] == "0" for currency in ("USD", "KRW"))
    assert result["summary"]["available_count"] == 2


def test_unknown_us_price_does_not_reduce_holdings_to_a_false_zero(setup):
    app, broker, _, _ = setup
    broker.balance = AccountSnapshot({
        "IEF": Position("IEF", "Unknown quote", "NASD", 10, 10, D("80"), D("0")),
    }, D("123.45"))
    _, result = request(app)
    assert result["accounts"][0]["status"] == "partial"
    assert result["accounts"][0]["holding_count"] == 1
    assert by_currency(result, "USD")["holdings_value"] is None
    assert by_currency(result, "USD")["cash"] == "123.45"
    assert by_currency(result, "USD")["total_value"] is None


def test_us_deposit_fallback_is_labeled_as_deposit(setup):
    app, broker, _, _ = setup
    broker.balance = AccountSnapshot({}, D("50"), "현금 = USD 예수금 $50.00")
    _, result = request(app)
    assert result["accounts"][0]["cash_label"] == "USD 예수금"


def test_unconfigured_broker_and_missing_provider_do_not_create_fake_balances(setup):
    app, _, _, _ = setup
    def missing(_):
        raise ConfigError("SECRET-CONFIG")
    app.broker_factory = missing
    app.account_provider = None
    _, result = request(app)
    assert all(row["status"] == "unconfigured" and row["totals"] is None for row in result["accounts"])
    assert result["summary"]["configured_count"] == 0
    assert all(row["total_value"] is None for row in result["currency_totals"])
    assert "SECRET" not in json.dumps(result)


def test_bad_target_settings_do_not_block_reading_balances(setup):
    app, broker, _, settings_seen = setup
    app.targets_path.unlink()
    _, result = request(app)
    assert result["accounts"][0]["status"] == "ok"
    assert broker.reads == [None]
    assert settings_seen[0].cash_source == "usd"


def test_home_preserves_plan_and_execution_state(setup):
    app, _, _, _ = setup
    latest, execution = object(), object()
    app.latest, app.executions = latest, {"running": execution}
    before = set(app.targets_path.parent.iterdir())
    assert request(app)[0] == 200
    assert app.latest is latest and app.executions == {"running": execution}
    assert set(app.targets_path.parent.iterdir()) == before


@pytest.mark.parametrize("kwargs", [{"token": None}, {"token": "wrong"}, {"host": "evil.test"}, {"method": "POST"}])
def test_home_keeps_host_token_and_method_restrictions(setup, kwargs):
    app, broker, domestic, _ = setup
    status, _ = request(app, **kwargs)
    assert status == (404 if kwargs.get("method") == "POST" else 403)
    assert broker.reads == [] and domestic.reads == 0


def test_home_requires_password_session_before_reading_any_account(setup):
    app, broker, domestic, _ = setup
    app.auth = PasswordAuth(hash_password("test-password-only"))
    status, result = request(app)
    assert status == 401 and result["code"] == "auth_required"
    assert broker.reads == [] and domestic.reads == 0
    session = app.auth.login("test-password-only")
    assert request(app, cookie=app.auth.cookie_header(session, secure=False))[0] == 200
