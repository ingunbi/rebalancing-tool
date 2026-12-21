"""연금저축·IRP·ISA 조회 연결: 가짜 응답만 사용하며 실제 계좌와 통신하지 않습니다."""

import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kis_rebalancer import config, kr_orders, web
from kis_rebalancer.domestic import (
    BALANCE_PATH, PENSION_BALANCE_PATH, PENSION_BALANCE_TR, AccountProvider, PensionBalanceReader,
)
from kis_rebalancer.kis import KISOverseasBroker
from kis_rebalancer.kis_client import KISError
from kis_rebalancer.web_auth import COOKIE_NAME, PasswordAuth, hash_password

HOST = "127.0.0.1:8766"
BASE = {
    "KIS_ENV": "mock",
    "KIS_APP_KEY": "OVERSEAS_TEST_KEY",
    "KIS_APP_SECRET": "OVERSEAS_TEST_SECRET",
    "KIS_ACCOUNT": "12345678-01",
}
PENSION = {"KIS_PENSION_APP_KEY": "PENSION_TEST_KEY", "KIS_PENSION_APP_SECRET": "PENSION_TEST_SECRET",
           "KIS_PENSION_ACCOUNT": "55554444-22"}
IRP = {"KIS_IRP_APP_KEY": "IRP_TEST_KEY", "KIS_IRP_APP_SECRET": "IRP_TEST_SECRET",
       "KIS_IRP_ACCOUNT": "66667777-29"}
ISA = {"KIS_ISA_APP_KEY": "ISA_TEST_KEY", "KIS_ISA_APP_SECRET": "ISA_TEST_SECRET",
       "KIS_ISA_ACCOUNT": "88889999-01"}
DOMESTIC = {"KIS_DOMESTIC_ENV": "mock", "KIS_DOMESTIC_APP_KEY": "DOMESTIC_TEST_KEY",
            "KIS_DOMESTIC_APP_SECRET": "DOMESTIC_TEST_SECRET", "KIS_DOMESTIC_ACCOUNT": "11223344-01"}


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    monkeypatch.setattr(os, "environ", {k: v for k, v in os.environ.items() if not k.startswith("KIS_")})


def write_env(tmp_path, *groups):
    values = {**BASE}
    for group in groups:
        values.update(group)
    path = tmp_path / "linked.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


class FakeClient:
    def __init__(self, credentials, pages):
        self.credentials = credentials
        self.pages = list(pages)
        self.calls = []
        self.token_refreshes = []

    def token(self, *, force=False):
        self.token_refreshes.append(force)
        return "FIXTURE_TOKEN"

    def request(self, method, path, tr_id, **kwargs):
        assert method == "GET", "linked accounts are read-only"
        self.calls.append((path, tr_id, kwargs["params"], kwargs.get("tr_cont")))
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get_all(self, path, tr_id, params):
        self.calls.append((path, tr_id, params, None))
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def provider_with(path, pages):
    clients = []

    def factory(credentials):
        client = FakeClient(credentials, pages)
        clients.append(client)
        return client
    return AccountProvider(path, client_factory=factory), clients


@pytest.mark.parametrize("balance_ok", [True, False])
def test_pension_connection_requires_login_and_persists_only_verified_credentials(tmp_path, balance_ok):
    path = write_env(tmp_path, IRP, ISA)
    original = path.read_bytes()
    secret = "PENSION_TEST_SECRET+/="
    payload = {"account": "5555444422", "app_key": "PENSION_TEST_KEY", "app_secret": secret}
    page = ({"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {})
    provider, clients = provider_with(path, [page if balance_ok else KISError("DENIED", secret, "TTTC8434R")])
    args = dict(targets_path=tmp_path / "targets.yaml", broker_factory=lambda _: None,
                account_provider=provider, token="test", allowed_hosts={HOST})
    password = "test password"
    auth = PasswordAuth(hash_password(password))
    app = web.WebApp(**args, auth=auth)
    endpoint = "/api/accounts/pension/connect"
    body = json.dumps(payload).encode()
    headers = {"Host": HOST, "X-Rebalancer-Token": "test", "Origin": f"http://{HOST}"}

    assert web.WebApp(**args).handle("POST", endpoint, headers, body).status == 403
    assert app.handle("POST", endpoint, headers, body).status == 401
    headers["Cookie"] = f"{COOKIE_NAME}={auth.login(password)}"
    assert app.handle("POST", endpoint, {**headers, "Origin": "https://other.test"}, body).status == 403
    assert json.loads(app.handle("GET", "/api/accounts/pension", headers).body)["can_connect"]
    assert not clients and path.read_bytes() == original

    result = app.handle("POST", endpoint, headers, body)
    assert all(value.encode() not in result.body for value in payload.values())
    (client,) = clients
    assert client.calls[0][0:2] == (BALANCE_PATH, "TTTC8434R")
    assert client.calls[0][2]["ACNT_PRDT_CD"] == "22"
    if not balance_ok:
        assert result.status == 400 and path.read_bytes() == original
        return
    assert result.status == 200 and json.loads(result.body) == {"account": "55****44-22"}
    assert path.read_bytes().startswith(original) and path.stat().st_mode & 0o777 == 0o600
    assert config.load_linked_credentials(path, "pension") == client.credentials
    assert app.handle("POST", endpoint, headers, body).status == 400
    assert len(clients) == 1
    connected = json.loads(app.handle("GET", "/api/accounts/pension", headers).body)
    assert connected["configured"] and connected["account"] == "55****44-22" and not connected.get("can_connect")


@pytest.mark.parametrize("kind,product,env,balance_path", [
    ("us", "01", "real", "/uapi/overseas-stock/v1/trading/inquire-balance"),
    ("domestic", "01", "mock", BALANCE_PATH),
    ("isa", "01", "real", BALANCE_PATH),
    ("irp", "29", "real", PENSION_BALANCE_PATH),
])
def test_first_account_connections_share_auth_and_validate_the_correct_read_api(
        tmp_path, kind, product, env, balance_path):
    path = tmp_path / "setup.env"
    original = "# Existing configuration is kept\n"
    path.write_text(original)
    account = f"11223344-{product}"
    payload = {"account": account, "app_key": "FAKE_KEY", "app_secret": "FAKE_SECRET"}
    if kind in ("us", "domestic"):
        payload["env"] = env
    page = (([], {}) if kind == "us" else
            ({"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {}))
    provider, clients = provider_with(path, [page])
    auth = PasswordAuth(hash_password("test password"))
    app = web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=web.kis_factory(path),
                     account_provider=provider, token="test", allowed_hosts={HOST}, auth=auth)
    endpoint = f"/api/accounts/{kind}/connect"
    status_endpoint = "/api/status" if kind == "us" else f"/api/accounts/{kind}"
    body = json.dumps(payload).encode()
    headers = {"Host": HOST, "Origin": f"http://{HOST}", "X-Rebalancer-Token": "test"}
    assert app.handle("POST", endpoint, headers, body).status == 401
    headers["Cookie"] = f"{COOKIE_NAME}={auth.login('test password')}"
    assert app.handle("POST", endpoint, {**headers, "X-Rebalancer-Token": "wrong"}, body).status == 403
    assert json.loads(app.handle("GET", status_endpoint, headers).body)["can_connect"]
    assert path.read_text() == original and not clients

    response = app.handle("POST", endpoint, headers, body)
    assert response.status == 200 and json.loads(response.body) == {"account": f"11****44-{product}"}
    (client,) = clients
    [(checked_path, _, params, _)] = client.calls
    assert checked_path == balance_path and params["ACNT_PRDT_CD"] == product
    assert (client.credentials.env, client.credentials.account_no) == (env, "11223344")
    assert config.read_account_credentials(path, kind) == client.credentials
    assert path.read_text().startswith(original) and path.stat().st_mode & 0o777 == 0o600
    old_content = path.read_bytes()
    assert app.handle("POST", endpoint, headers, body).status == 400
    assert path.read_bytes() == old_content and len(clients) == 1


def test_signed_in_demo_never_accepts_connection_credentials(tmp_path):
    path = tmp_path / "unused.env"
    auth = PasswordAuth(hash_password("test password"))
    app = web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=web.demo_factory(),
                     account_provider=AccountProvider(path, demo=True), token="test", allowed_hosts={HOST}, auth=auth)
    headers = {"Host": HOST, "Origin": f"http://{HOST}", "X-Rebalancer-Token": "test",
               "Cookie": f"{COOKIE_NAME}={auth.login('test password')}"}
    for kind in AccountProvider.connection_kinds:
        payload = b'{"account":"11223344-01","app_key":"FAKE","app_secret":"FAKE","env":"mock"}'
        assert app.handle("POST", f"/api/accounts/{kind}/connect", headers, payload).status == 403
        assert app.handle("POST", f"/api/accounts/{kind}/reconnect", headers, b"{}").status == 403
        assert not json.loads(app.handle("GET", f"/api/accounts/{kind}/connection", headers).body)["can_reconnect"]
    assert not path.exists()


def reconnect_app(tmp_path, provider):
    auth = PasswordAuth(hash_password("test password"))
    app = web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=web.kis_factory(provider.env_file),
                     account_provider=provider, token="test", log_dir=tmp_path / "logs",
                     allowed_hosts={HOST}, auth=auth)
    headers = {"Host": HOST, "Origin": f"http://{HOST}", "X-Rebalancer-Token": "test",
               "Cookie": f"{COOKIE_NAME}={auth.login('test password')}"}
    return app, headers


@pytest.mark.parametrize(("kind", "upstream_code"), [
    ("us", "EGW00103"),
    ("domestic", "EGW00105"),
    ("isa", "EGW00304"),
    ("pension", "EGW00103"),
    ("irp", "EGW00105"),
])
def test_balance_key_rejection_is_reported_without_changing_link_or_targets(tmp_path, kind, upstream_code):
    path = write_env(tmp_path, {"KIS_ENV": "real"}, DOMESTIC, ISA, PENSION, IRP)
    provider, clients = provider_with(path, [KISError(upstream_code, "SYNTHETIC UPSTREAM SECRET", "tokenP")])
    app, headers = reconnect_app(tmp_path, provider)
    app.targets_path.write_text("targets:\n  - {symbol: SPYM, weight: 0.30}\n", encoding="utf-8")
    targets, _ = config.load_targets(app.targets_path)
    web.preferences.save(app.targets_path, web.preferences.defaults(targets))
    shared = web.shared_settings.path_for(app.targets_path)
    shared.write_bytes(b"{}")
    state_files = (path, app.targets_path, web.preferences.path_for(app.targets_path), shared)
    before = {file: file.read_bytes() for file in state_files}
    metadata_path = f"/api/accounts/{kind}/connection"
    connection = app.handle("GET", metadata_path, headers).body

    if kind == "us":
        creds = provider.account_connection(kind).credentials
        app.broker_factory = lambda settings: KISOverseasBroker(
            creds, cash_source=settings.cash_source, client=provider.client_factory(creds),
        )
        response = app.handle("POST", "/api/plan", headers, b"{}")
    else:
        response = app.handle("GET", f"/api/accounts/{kind}", headers)

    assert response.status == 502
    result = json.loads(response.body)
    assert result["code"] == "kis_credentials_invalid"
    assert result["error"] == "한투 인증에 실패했습니다. 새 App Key와 App Secret으로 다시 연결해 주세요."
    assert b"SYNTHETIC UPSTREAM SECRET" not in response.body
    assert len(clients) == 1 and len(clients[0].calls) == 1
    assert app.handle("GET", metadata_path, headers).body == connection
    assert all(file.read_bytes() == contents for file, contents in before.items())


@pytest.mark.parametrize("kind, prefix, balance_path", [
    ("us", "KIS", "/uapi/overseas-stock/v1/trading/inquire-balance"),
    ("domestic", "KIS_DOMESTIC", BALANCE_PATH),
    ("isa", "KIS_ISA", BALANCE_PATH),
    ("pension", "KIS_PENSION", BALANCE_PATH),
    ("irp", "KIS_IRP", PENSION_BALANCE_PATH),
])
def test_reconnect_keeps_identity_and_saved_targets_and_checks_new_credentials(
        tmp_path, kind, prefix, balance_path):
    path = write_env(tmp_path, {"KIS_ENV": "real"}, DOMESTIC, ISA, PENSION, IRP)
    settings = {tmp_path / name: f"fixture for {name}".encode()
                for name in ("targets.yaml", "targets.yaml.web.json", "targets.yaml.shared.web.json")}
    for file, contents in settings.items():
        file.write_bytes(contents)
    original = path.read_bytes()
    before = config.read_account_credentials(path, kind)
    page = (([], {}) if kind == "us" else
            ({"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {}))
    provider, clients = provider_with(path, [page])
    app, headers = reconnect_app(tmp_path, provider)
    stale_plan = object()
    app.latest = stale_plan
    app.kr_orders.plans[kind] = stale_plan
    app.order_changes.tickets["stale"] = SimpleNamespace(kind=kind)
    endpoint = f"/api/accounts/{kind}"

    assert app.handle("GET", endpoint + "/connection", {**headers, "Cookie": ""}).status == 401
    metadata = app.handle("GET", endpoint + "/connection", headers)
    assert json.loads(metadata.body) == {"can_reconnect": True, "account": before.masked_account, "shared_with": None}
    assert not clients and path.read_bytes() == original

    body = json.dumps({"app_key": before.app_key, "app_secret": "REPLACEMENT_TEST_SECRET"}).encode()
    assert app.handle("POST", endpoint + "/reconnect", {**headers, "Origin": "https://wrong.test"}, body).status == 403
    assert app.handle("POST", endpoint + "/reconnect", {**headers, "X-Rebalancer-Token": ""}, body).status == 403
    assert app.handle("POST", endpoint + "/reconnect", headers,
                      b'{"app_key":"TEST_KEY","app_secret":"TEST_SECRET","account":"00000000-01"}').status == 400
    assert not clients and path.read_bytes() == original

    response = app.handle("POST", endpoint + "/reconnect", headers, body)
    assert response.status == 200 and json.loads(response.body) == {"account": before.masked_account}
    (client,) = clients
    assert client.token_refreshes == [True]
    [(checked_path, _, params, _)] = client.calls
    assert (checked_path, params["CANO"], params["ACNT_PRDT_CD"]) == (balance_path, before.account_no, before.product_code)
    assert config.read_account_credentials(path, kind) == replace(before, app_secret="REPLACEMENT_TEST_SECRET")
    writable = (f"{prefix}_APP_KEY=".encode(), f"{prefix}_APP_SECRET=".encode())
    unchanged_lines = lambda contents: [line for line in contents.splitlines() if not line.startswith(writable)]
    assert unchanged_lines(path.read_bytes()) == unchanged_lines(original)
    assert all(file.read_bytes() == contents for file, contents in settings.items())
    assert kind not in app.kr_orders.plans and "stale" not in app.order_changes.tickets
    assert app.latest is (None if kind == "us" else stale_plan)


def test_failed_shared_reconnection_keeps_existing_keys_and_reports_shared_source(tmp_path):
    path = write_env(tmp_path)
    original = path.read_bytes()
    provider, clients = provider_with(path, [KISError("DENIED", "SECRET_SHOULD_NOT_LEAK", "VTTC8434R")])
    app, headers = reconnect_app(tmp_path, provider)

    for kind, sibling in [("us", "domestic"), ("domestic", "us")]:
        result = app.handle("GET", f"/api/accounts/{kind}/connection", headers)
        assert json.loads(result.body) == {"can_reconnect": True, "account": "12****78-01", "shared_with": sibling}
    response = app.handle("POST", "/api/accounts/domestic/reconnect", headers,
                          b'{"app_key":"FAILED_TEST_KEY","app_secret":"FAILED_TEST_SECRET"}')
    assert response.status == 400 and b"SECRET_SHOULD_NOT_LEAK" not in response.body
    assert clients[0].token_refreshes == [True]
    assert path.read_bytes() == original


def test_shared_reconnection_uses_only_selected_market_and_invalidates_both_plans(tmp_path):
    path = write_env(tmp_path)
    page = ({"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {})
    provider, clients = provider_with(path, [page])
    app, headers = reconnect_app(tmp_path, provider)
    old_broker = app.broker_factory(web.Settings())
    app.latest = object()
    app.kr_orders.plans["domestic"] = object()
    body = b'{"app_key":"SHARED_TEST_KEY","app_secret":"SHARED_TEST_SECRET"}'

    response = app.handle("POST", "/api/accounts/domestic/reconnect", headers, body)
    assert response.status == 200
    (client,) = clients
    [(balance_path, _, _, _)] = client.calls
    assert balance_path == BALANCE_PATH
    updated = config.read_account_credentials(path, "us")
    assert updated.app_key == "SHARED_TEST_KEY" and updated.app_secret == "SHARED_TEST_SECRET"
    assert config.read_account_credentials(path, "domestic") == updated
    assert "KIS_DOMESTIC" not in path.read_text()
    assert app.latest is None and "domestic" not in app.kr_orders.plans
    broker = app.broker_factory(web.Settings())
    assert broker is not old_broker and broker.creds == updated


def test_shared_reconnection_blocks_unresolved_kr_orders_before_checking_broker(tmp_path):
    path = write_env(tmp_path)
    original = path.read_bytes()
    provider, clients = provider_with(path, [])
    app, headers = reconnect_app(tmp_path, provider)
    account = kr_orders.account_identity(config.read_account_credentials(path, "domestic"))
    app.kr_orders.save({"id": "unknown-fixture", "identity": account, "state": "unknown"})

    response = app.handle("POST", "/api/accounts/us/reconnect", headers,
                          b'{"app_key":"REPLACEMENT_TEST_KEY","app_secret":"REPLACEMENT_TEST_SECRET"}')
    assert response.status == 400 and "접수 여부".encode() in response.body
    assert not clients and path.read_bytes() == original


def test_reconnection_does_not_overwrite_server_environment_or_concurrent_changes(tmp_path, monkeypatch):
    path = write_env(tmp_path)
    original = path.read_bytes()
    provider, clients = provider_with(path, [])
    app, headers = reconnect_app(tmp_path, provider)
    endpoint = "/api/accounts/us"
    body = b'{"app_key":"REPLACEMENT_TEST_KEY","app_secret":"REPLACEMENT_TEST_SECRET"}'
    with monkeypatch.context() as override:
        override.setenv("KIS_APP_SECRET", "SERVER_ENV_SECRET")
        metadata = json.loads(app.handle("GET", endpoint + "/connection", headers).body)
        assert not metadata["can_reconnect"] and metadata["reconnect_reason"]
        assert app.handle("POST", endpoint + "/reconnect", headers, body).status == 400
    assert not clients and path.read_bytes() == original

    def edit_during_verification(kind, creds, *, fresh_token):
        assert fresh_token
        path.write_bytes(original + b"CONCURRENT_OPERATOR_SETTING=value\n")

    monkeypatch.setattr(provider, "_verify_connection", edit_during_verification)
    response = app.handle("POST", endpoint + "/reconnect", headers, body)
    assert response.status == 400 and "동시에 변경".encode() in response.body
    assert path.read_bytes() == original + b"CONCURRENT_OPERATOR_SETTING=value\n"


# ------------------------------------------------------------------ 설정


@pytest.mark.parametrize("kind", ["pension", "irp", "isa"])
def test_blank_linked_settings_are_unconfigured_not_errors(tmp_path, kind):
    assert config.load_linked_credentials(write_env(tmp_path), kind) is None


@pytest.mark.parametrize("kind,group", [("pension", PENSION), ("irp", IRP), ("isa", ISA)])
def test_linked_settings_always_use_real_server_and_own_keys(tmp_path, kind, group):
    credentials = config.load_linked_credentials(write_env(tmp_path, group), kind)
    assert credentials.env == "real"  # 모의투자는 연금·ISA 계좌를 지원하지 않습니다.
    assert credentials.app_key == next(v for k, v in group.items() if k.endswith("APP_KEY"))
    assert credentials.app_key != BASE["KIS_APP_KEY"]
    assert "TEST_SECRET" not in repr(credentials)


def test_partial_linked_settings_name_missing_fields(tmp_path):
    path = write_env(tmp_path, {"KIS_IRP_APP_KEY": "ONLY_KEY"})
    with pytest.raises(config.ConfigError, match="KIS_IRP_APP_SECRET, KIS_IRP_ACCOUNT"):
        config.load_linked_credentials(path, "irp")


@pytest.mark.parametrize("kind,account,message", [
    ("pension", "55554444-01", "상품코드 22"),
    ("irp", "66667777-22", "상품코드 29"),
    ("isa", "88889999-22", "입력할 수 없습니다"),
    ("isa", "88889999-29", "입력할 수 없습니다"),
    ("pension", "5555-22", "형식"),
])
def test_wrong_product_codes_are_rejected(tmp_path, kind, account, message):
    prefix = config.LINKED_ACCOUNTS[kind].prefix
    path = write_env(tmp_path, {f"{prefix}_APP_KEY": "K", f"{prefix}_APP_SECRET": "S", f"{prefix}_ACCOUNT": account})
    with pytest.raises(config.ConfigError, match=message):
        config.load_linked_credentials(path, kind)


# ------------------------------------------------------------------ 조회


def test_pension_uses_stock_balance_api_with_pension_account(tmp_path):
    page = ({"output1": [{"pdno": "360750", "prdt_name": "TIGER 미국S&P500", "hldg_qty": "10",
                          "pchs_avg_pric": "17000", "pchs_amt": "170000", "prpr": "19000",
                          "evlu_amt": "190000", "evlu_pfls_amt": "20000", "evlu_pfls_rt": "11.76"}],
             "output2": [{"tot_evlu_amt": "250000", "evlu_amt_smtl_amt": "190000", "dnca_tot_amt": "60000"}]}, {})
    provider, clients = provider_with(write_env(tmp_path, PENSION), [page])
    result = provider.snapshot("pension")
    (client,) = clients
    assert client.credentials.app_key == "PENSION_TEST_KEY"
    path, tr_id, params, _ = client.calls[0]
    assert (path, tr_id) == (BALANCE_PATH, "TTTC8434R")
    assert (params["CANO"], params["ACNT_PRDT_CD"]) == ("55554444", "22")
    assert result["status"] == "ok" and result["configured"] and result["env"] == "real"
    assert result["account"] == "55****44-22" and "55554444" not in json.dumps(result, ensure_ascii=False)
    assert result["holdings"][0]["pnl_pct"] == "11.76"
    assert result["totals"]["holdings_value"] == "190000" and result["totals"]["deposit"] == "60000"


def irp_row(balance, qty, purchase, value, pnl, rate):
    return {"pdno": "305080", "prdt_name": "TIGER 미국채10년선물", "cblc_dvsn_name": balance,
            "hldg_qty": qty, "pchs_amt": purchase, "prpr": "10800", "evlu_amt": value,
            "evlu_pfls_amt": pnl, "evlu_erng_rt": rate}


def test_irp_uses_pension_api_and_merges_balance_types(tmp_path):
    first = ({"output1": [irp_row("가입자부담금", "100", "1100000", "1080000", "-20000", "-1.82")],
              "output2": {"dnca_tot_amt": "300000"},
              "ctx_area_fk100": "FK", "ctx_area_nk100": "NK"}, {"tr_cont": "M"})
    second = ({"output1": [irp_row("이전퇴직금", "50", "530000", "540000", "10000", "1.89")],
               "output2": {"dnca_tot_amt": "300000", "scts_evlu_amt": "1620000", "tot_evlu_amt": "1920000"}}, {"tr_cont": "D"})
    provider, clients = provider_with(write_env(tmp_path, IRP), [first, second])
    result = provider.snapshot("irp")
    calls = clients[0].calls
    assert [(c[0], c[1]) for c in calls] == [(PENSION_BALANCE_PATH, PENSION_BALANCE_TR)] * 2
    assert calls[0][2]["ACNT_PRDT_CD"] == "29" and calls[0][2]["ACCA_DVSN_CD"] == "00"
    assert (calls[1][2]["CTX_AREA_FK100"], calls[1][2]["CTX_AREA_NK100"], calls[1][3]) == ("FK", "NK", "N")
    (row,) = result["holdings"]
    assert row["qty"] == "150" and row["value"] == "1620000" and row["pnl"] == "-10000"
    assert row["purchase_value"] == "1630000"
    totals = result["totals"]
    assert totals["holdings_value"] == "1620000" and totals["total_value"] == "1920000"
    assert totals["deposit"] == "300000" and totals["orderable_cash"] is None
    assert any("API 주문을 지원하지 않습니다" in note for note in result["notes"])


def test_irp_single_row_keeps_reported_return_rate(tmp_path):
    page = ({"output1": [irp_row("가입자부담금", "10", "110000", "108000", "-2000", "-1.82")],
             "output2": {"dnca_tot_amt": "0"}}, {})
    provider, _ = provider_with(write_env(tmp_path, IRP), [page])
    assert provider.snapshot("irp")["holdings"][0]["pnl_pct"] == "-1.82"


def test_irp_repeated_balance_row_is_not_double_counted(tmp_path):
    row = irp_row("가입자부담금", "10", "110000", "108000", "-2000", "-1.82")
    page = ({"output1": [row, dict(row)], "output2": {"dnca_tot_amt": "0"}}, {})
    provider, _ = provider_with(write_env(tmp_path, IRP), [page])
    with pytest.raises(KISError, match="중복 종목"):
        provider.snapshot("irp")


def test_irp_reader_refuses_mock_environment():
    credentials = config.Credentials("mock", "K", "S", "66667777", "29")
    with pytest.raises(config.ConfigError, match="실전 계좌"):
        PensionBalanceReader(credentials, client=FakeClient(credentials, [])).read()


def test_isa_uses_its_own_account_and_not_the_domestic_one(tmp_path):
    page = ({"output1": [], "output2": [{"dnca_tot_amt": "500000", "tot_evlu_amt": "500000"}]}, {})
    provider, clients = provider_with(write_env(tmp_path, ISA), [page])
    result = provider.snapshot("isa")
    (client,) = clients
    assert client.credentials.app_key == "ISA_TEST_KEY"
    assert client.calls[0][2]["CANO"] == "88889999"
    assert result["status"] == "ok" and result["holdings"] == [] and result["totals"]["deposit"] == "500000"


def test_isa_without_supported_order_product_can_still_read_balances(tmp_path):
    page = ({"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {})
    provider, clients = provider_with(write_env(tmp_path, {**ISA, "KIS_ISA_ACCOUNT": "88889999-02"}), [page])
    result = provider.snapshot("isa")
    assert result["configured"] and result["read_only"]
    assert clients[0].calls[0][2]["ACNT_PRDT_CD"] == "02"


def test_unconfigured_linked_accounts_never_open_a_client(tmp_path):
    def forbidden(_):
        raise AssertionError("No API access without the account's own settings")
    provider = AccountProvider(write_env(tmp_path), client_factory=forbidden)
    for kind in ("pension", "irp", "isa"):
        result = provider.snapshot(kind)
        assert result["status"] == "unconfigured" and result["totals"] is None
        prefix = config.LINKED_ACCOUNTS[kind].prefix
        assert f"{prefix}_APP_KEY" in result["setup_message"]
    assert "API 주문은 지원하지 않습니다" in provider.snapshot("irp")["setup_message"]


def test_settings_edits_apply_without_restart(tmp_path):
    path = write_env(tmp_path)
    page = ({"output1": [], "output2": [{"dnca_tot_amt": "1000"}]}, {})
    provider, clients = provider_with(path, [page])
    assert provider.snapshot("pension")["status"] == "unconfigured"
    path.write_text(path.read_text() + "".join(f"{k}={v}\n" for k, v in PENSION.items()))
    assert provider.snapshot("pension")["status"] == "ok" and len(clients) == 1


# ------------------------------------------------------------------ 웹 화면


def call(app, path):
    response = app.handle("GET", path, {"Host": HOST, "X-Rebalancer-Token": "test"}, b"")
    return response.status, json.loads(response.body)


def test_web_lists_and_summarizes_linked_accounts(tmp_path):
    page = ({"output1": [{"pdno": "458730", "prdt_name": "TIGER 미국배당다우존스", "hldg_qty": "2",
                          "pchs_amt": "20000", "prpr": "11000", "evlu_amt": "22000", "evlu_pfls_amt": "2000"}],
             "output2": [{"dnca_tot_amt": "5000", "evlu_amt_smtl_amt": "22000", "tot_evlu_amt": "27000"}]}, {})
    provider, clients = provider_with(write_env(tmp_path, ISA), [page])

    def forbidden(_):
        raise AssertionError("Account views must not use the US trading broker")
    app = web.WebApp(targets_path=tmp_path / "absent.yaml", broker_factory=forbidden, account_provider=provider,
                     token="test", allowed_hosts={HOST})
    status, result = call(app, "/api/accounts")
    assert status == 200
    assert {a["kind"]: a["configured"] for a in result["accounts"]} == {
        "domestic": True, "isa": True}
    assert clients == []  # 목록은 조회하지 않습니다.
    status, overview = call(app, "/api/overview")
    isa = next(a for a in overview["accounts"] if a["kind"] == "isa")
    assert isa["status"] == "ok" and isa["totals"]["holdings_value"] == "22000" and isa["totals"]["cash"] == "5000"
    assert isa["holding_count"] == 1 and isa["currency"] == "KRW"
    assert {a["kind"] for a in overview["accounts"]} == {"us", "domestic", "isa"}
    # Unregistered account types stay available through their direct setup routes.
    for kind in ("pension", "irp"):
        status, account = call(app, f"/api/accounts/{kind}")
        assert status == 200 and account["status"] == "unconfigured" and account["totals"] is None
    for suffix in ("", "/execute", "/buys"):
        assert app.handle("POST", f"/api/accounts/isa{suffix}", {"Host": HOST, "X-Rebalancer-Token": "test"},
                          b"{}").status == 404
