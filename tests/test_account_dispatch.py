"""Exercise the additional account routes with local files and fake brokerage reads."""

import hashlib
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace

import pytest
import requests

from kis_rebalancer import kr_orders, preferences, shared_settings, web_auth
from kis_rebalancer.account_dispatch import AccountDispatch
from kis_rebalancer.demo import DemoBroker
from kis_rebalancer.domestic import AccountProvider
from kis_rebalancer.web import WebApp
from kis_rebalancer.web_auth import COOKIE_NAME, PasswordAuth, hash_password


HOST = "127.0.0.1:8766"
ORIGIN = f"http://{HOST}"
PASSWORD = "example password"


class FakeClient:
    def __init__(self, credentials):
        self.creds = credentials

    def token(self, *, force=False):
        assert force
        return "fake token"

    def get_all(self, path, tr_id, params):
        assert params["CANO"] == self.creds.account_no
        return [], {}

    def request(self, method, path, tr_id, *, params, **kwargs):
        assert method == "GET"
        assert params["CANO"] == self.creds.account_no
        return {"output1": [], "output2": [{"dnca_tot_amt": "1000", "tot_evlu_amt": "1000"}]}, {}


@pytest.fixture
def app_setup(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("KIS_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(web_auth, "_derive", lambda password, salt: hashlib.sha256(password + salt).digest())

    def deny_requests(*args, **kwargs):
        pytest.fail("tests must not access the brokerage network")

    monkeypatch.setattr(requests.sessions.Session, "request", deny_requests)
    primary_env = tmp_path / "primary.env"
    primary_env.write_text("KIS_ENV=real\nKIS_ACCOUNT=87654321-01\nKIS_APP_KEY=FIXTURE\nKIS_APP_SECRET=FAKE_SECRET\n")
    targets = tmp_path / "targets.yaml"
    targets.write_text("targets: [{symbol: EXISTING, weight: 0.8}]\n")
    auth = PasswordAuth(hash_password(PASSWORD))
    app = WebApp(
        targets_path=targets,
        broker_factory=lambda _settings: pytest.fail("primary broker was not requested"),
        account_provider=AccountProvider(primary_env, client_factory=FakeClient),
        log_dir=tmp_path / "logs",
        allowed_hosts={HOST},
        auth=auth,
    )
    headers = {
        "host": HOST, "origin": ORIGIN, "content-type": "application/json", "x-rebalancer-token": app.token,
        "cookie": f"{COOKIE_NAME}={auth.login(PASSWORD)}",
    }
    app.account_dispatch = AccountDispatch(app, client_factory=FakeClient)
    return app, headers, primary_env, targets


def _call(app, headers, path, data=None, *, method=None):
    return app.handle(method or ("GET" if data is None else "POST"), path, headers,
                      json.dumps(data).encode() if data is not None else b"")


def _account(app, headers, kind="us", name="별도 계좌"):
    response = _call(app, headers, "/api/account-profiles", {"kind": kind, "name": name})
    assert response.status == 200, response.body
    return json.loads(response.body)


def _token(app, headers, profile):
    response = _call(app, headers, f"/?account={profile['id']}")
    assert response.status == 200
    return re.search(rb'name="rebalancer-token" content="([^"]+)"', response.body).group(1).decode()


def _scoped(path, profile):
    return f"{path}?account={profile['id']}"


def _connection(number, *, product="01", kind="us"):
    data = {"account": f"{number}-{product}", "app_key": "ACCOUNT_TEST_KEY", "app_secret": "ACCOUNT_TEST_SECRET"}
    if kind in ("us", "domestic"):
        data["env"] = "real"
    return data


def _configure_base_kind(primary_env, kind, product):
    if kind == "us":
        return  # The fixture already supplies the primary overseas credentials.
    prefix = f"KIS_{kind.upper()}"
    with primary_env.open("a") as stream:
        stream.write(f"{prefix}_APP_KEY=FIXTURE_BASE_{kind}\n{prefix}_APP_SECRET=FAKE_BASE_SECRET\n"
                     f"{prefix}_ACCOUNT=87234561-{product}\n{prefix}_ENV=real\n")


def _save_unlink_fixture_targets(app, kind, connection, weight):
    if kind == "us":
        app.save_preferences({"symbols": ["SPYM"], "weights": {"SPYM": weight},
                              "cash_usage": {"mode": "all", "value": "0"}, "buy_limit": None})
    else:
        key = f"balance.{kind}.draft.v1.real.{connection.credentials.masked_account}"
        shared_settings.save(app.targets_path, key, {"targets": [{"symbol": "005930", "weight": weight}]}, 0)


@pytest.mark.parametrize(("kind", "product"), [
    ("us", "01"), ("domestic", "01"), ("isa", "01"), ("pension", "22"), ("irp", "29"),
])
def test_unlink_base_and_profile_preserves_keys_and_targets(app_setup, kind, product):
    app, headers, primary_env, targets = app_setup
    _configure_base_kind(primary_env, kind, product)
    app.broker_factory = lambda _settings: DemoBroker()
    app.account_dispatch.broker_factory_for = lambda _provider: lambda _settings: DemoBroker()
    profile = _account(app, headers, kind=kind, name="분리한 계좌")
    other = _account(app, headers, kind=kind, name="계속 사용할 계좌")
    scoped = {**headers, "x-rebalancer-token": _token(app, headers, profile)}
    sibling = {**headers, "x-rebalancer-token": _token(app, headers, other)}
    for record, scoped_headers, number in ((profile, scoped, "12345671"), (other, sibling, "12345672")):
        response = _call(app, scoped_headers, _scoped(f"/api/accounts/{kind}/connect", record),
                         _connection(number, product=product, kind=kind))
        assert response.status == 200, response.body
    workspaces = [app.account_dispatch.store.get(record["id"]) for record in (profile, other)]
    for current, weight in zip((app, *(app.account_dispatch._app(record) for record in workspaces)), ("41", "57", "68")):
        _save_unlink_fixture_targets(current, kind, current.account_provider.account_connection(kind), weight)
    paths = {primary_env, targets, *targets.parent.glob("targets.yaml.*.json")}
    for workspace in workspaces:
        paths.update(path for path in workspace.directory.iterdir() if path.is_file())
    original = {path: path.read_bytes() for path in paths}

    endpoint = "/api/account-unlink"
    payload = {"kind": kind}
    stale_base = "/api/status" if kind == "us" else f"/api/accounts/{kind}"
    assert _call(app, {**headers, "cookie": ""}, endpoint, payload).status == 401
    assert _call(app, {**headers, "origin": "https://invalid.example"}, endpoint, payload).status == 403
    assert _call(app, {**headers, "x-rebalancer-token": "wrong"}, endpoint, payload).status == 403
    assert _call(app, scoped, endpoint, payload).status == 403
    assert _call(app, headers, _scoped(endpoint, profile), payload).status == 403
    assert _call(app, sibling, _scoped(endpoint, profile), payload).status == 403
    assert _call(app, headers, endpoint, {"kind": kind, "extra": True}).status == 400

    response = _call(app, headers, endpoint, payload)
    assert (response.status, json.loads(response.body)) == (200, {"unlinked": True})
    response = _call(app, headers, stale_base)
    assert (response.status, json.loads(response.body)["code"]) == (404, "account_unlinked")
    navigation = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert navigation["base_unlinked"] == [kind]
    assert {row["id"] for row in navigation["profiles"]} == {profile["id"], other["id"]}
    assert kind not in {row["kind"] for row in json.loads(_call(app, headers, "/api/overview").body)["accounts"]}
    assert _call(app, sibling, _scoped(f"/api/accounts/{kind}/connection", other)).status == 200
    alias = {"key": f"balance.account-name.v1.{kind}", "value": "예전 탭", "version": 0}
    assert _call(app, headers, "/api/settings", alias).status == 404

    old_scope = app.account_dispatch._app(workspaces[0])
    response = _call(app, scoped, _scoped(endpoint, profile), payload)
    assert (response.status, json.loads(response.body)) == (200, {"unlinked": True})
    response = _call(app, scoped, f"/?account={profile['id']}")
    assert (response.status, json.loads(response.body)["code"]) == (404, "account_not_found")
    assert _call(app, scoped, _scoped(f"/api/accounts/{kind}/connection", profile)).status == 404
    assert _call(old_scope, scoped, "/api/settings", alias).status == 404
    assert _call(app, sibling, _scoped(f"/api/accounts/{kind}/connection", other)).status == 200
    assert {path: path.read_bytes() for path in original} == original

    app.account_dispatch = AccountDispatch(app, client_factory=FakeClient)
    navigation = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert navigation["base_unlinked"] == [kind]
    assert [(row["id"], row["configured"]) for row in navigation["profiles"]] == [(other["id"], True)]


def test_unlink_one_base_view_leaves_other_view_of_shared_general_account_connected(app_setup):
    app, headers, primary_env, _ = app_setup
    original = primary_env.read_bytes()
    route = "/api/accounts/domestic/connection"
    domestic_before = json.loads(_call(app, headers, route).body)
    assert domestic_before["shared_with"] == "us"
    assert domestic_before["account"]

    response = _call(app, headers, "/api/account-unlink", {"kind": "us"})
    assert response.status == 200
    assert _call(app, headers, "/api/status").status == 404
    response = _call(app, headers, route)
    assert response.status == 200
    assert json.loads(response.body)["account"] == domestic_before["account"]
    assert primary_env.read_bytes() == original


def test_unlink_refuses_active_us_execution_and_pending_kr_order(app_setup, monkeypatch):
    app, headers, primary_env, _ = app_setup
    app.executions["fixture"] = SimpleNamespace(id="fixture", state="awaiting_buys")
    monkeypatch.setattr(app, "_execution_json", lambda execution: {"state": execution.state})
    response = _call(app, headers, "/api/account-unlink", {"kind": "us"})
    assert (response.status, json.loads(response.body)["code"]) == (409, "busy")
    app.executions.clear()

    _configure_base_kind(primary_env, "domestic", "01")
    credentials = app.account_provider.account_connection("domestic").credentials
    waiting = {"id": "fixture", "kind": "domestic", "identity": kr_orders.account_identity(credentials), "state": "waiting"}
    app.kr_orders.save(waiting, queue=True)
    response = _call(app, headers, "/api/account-unlink", {"kind": "domestic"})
    assert (response.status, json.loads(response.body)["code"]) == (409, "account_unlink_busy")
    assert app.kr_orders.queued() == [waiting]
    assert json.loads(_call(app, headers, "/api/account-navigation").body)["base_unlinked"] == []


def test_profile_selection_requires_auth_and_exact_scope(app_setup):
    app, headers, _, _ = app_setup
    registry = "/api/account-profiles"
    assert _call(app, {**headers, "cookie": ""}, registry).status == 401
    assert _call(app, {**headers, "origin": "https://invalid.example"}, registry,
                 {"kind": "us", "name": ""}).status == 403
    assert _call(app, {**headers, "x-rebalancer-token": "wrong"}, registry,
                 {"kind": "us", "name": ""}).status == 403
    assert not app.account_dispatch.store.root.exists()

    extra = _account(app, headers, "irp")
    token = _token(app, headers, extra)
    scoped = {**headers, "x-rebalancer-token": token}
    assert token != headers["x-rebalancer-token"]
    assert _call(app, {**scoped, "cookie": ""}, _scoped("/api/settings", extra)).status == 401
    assert _call(app, headers, _scoped("/api/settings", extra)).status == 403
    assert _call(app, scoped, "/api/settings").status == 403
    assert _call(app, scoped, _scoped(registry, extra)).status == 404
    assert _call(app, scoped, f"/api/settings?account={extra['id']}&account={extra['id']}").status == 400
    assert _call(app, scoped, "/api/settings?account=").status == 400
    assert _call(app, scoped, "/api/settings?account=../primary.env").status == 404
    assert _call(app, scoped, _scoped("/api/status", extra)).status == 404
    assert _call(app, scoped, _scoped("/api/accounts/isa", extra)).status == 404
    assert _call(app, scoped, _scoped("/api/irp/orders/execute", extra), {}).status == 404
    assert _call(app, scoped, _scoped("/api/settings", extra),
                 {"key": "balance.account-name.v1.us", "value": "외부 계좌", "version": 0}).status == 400
    assert _call(app, headers, _scoped("/auth/logout", extra), {}).status == 403
    assert _call(app, scoped, _scoped("/auth/logout", extra), {}).status == 200
    assert _call(app, headers, registry).status == 401


def test_account_navigation_shares_only_the_menu_across_profiles(app_setup):
    app, headers, primary_env, targets = app_setup
    first = _account(app, headers, name="별도 계좌 하나")
    second = _account(app, headers, name="별도 계좌 둘")
    path = "/api/account-navigation"
    first_path = _scoped(path, first)
    scoped = {**headers, "x-rebalancer-token": _token(app, headers, first)}
    assert _call(app, {**scoped, "cookie": ""}, first_path).status == 401
    assert _call(app, headers, first_path).status == 403
    assert _call(app, scoped, path).status == 403
    assert _call(app, scoped, _scoped(path, second)).status == 403
    assert _call(app, scoped, _scoped("/api/account-profiles", first)).status == 404

    alias_key = "balance.account-name.v1.us"
    assert _call(app, headers, "/api/settings", {"key": alias_key, "value": "기존 계좌", "version": 0}).status == 200
    expected = {"profiles": [first, second], "base_names": {"us": "기존 계좌"}, "order": None,
                "base_unlinked": [], "base_visible": ["us", "domestic"]}
    assert json.loads(_call(app, scoped, first_path).body) == expected
    assert json.loads(_call(app, headers, path).body) == expected

    first_settings = _scoped("/api/settings", first)
    untouched = [primary_env, targets]
    for profile in (first, second):
        workspace = app.account_dispatch.store.get(profile["id"]).directory
        untouched.extend(workspace.iterdir())
    before = {file: file.read_bytes() for file in untouched}
    extra_rows = [f"account:{profile['id']}" for profile in (second, first)]
    order = shared_settings.KINDS[:2] + extra_rows + shared_settings.KINDS[2:]
    payload = {"value": order, "version": 0}
    assert _call(app, {**scoped, "origin": "https://invalid.example"}, first_path, payload).status == 403
    assert _call(app, scoped, first_path, {**payload, "key": alias_key}).status == 400
    response = _call(app, scoped, first_path, payload)
    assert response.status == 200
    entry = {"value": order, "version": 1}
    assert json.loads(response.body) == {"entry": entry}
    assert _call(app, headers, path, payload).status == 409
    assert json.loads(_call(app, headers, path).body) == {**expected, "order": entry}
    scoped_settings = json.loads(_call(app, scoped, first_settings).body)["entries"]
    assert scoped_settings == {alias_key: {"value": first["name"], "version": 1}}
    assert {file: file.read_bytes() for file in untouched} == before


def test_empty_install_has_no_legacy_accounts_and_can_add_the_first_profile(app_setup):
    app, headers, primary_env, targets = app_setup
    primary_env.write_text("")
    original = {path: path.read_bytes() for path in (primary_env, targets)}
    navigation = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert navigation["base_visible"] == [] and navigation["profiles"] == []
    assert navigation["base_unlinked"] == []
    assert json.loads(_call(app, headers, "/api/accounts").body)["accounts"] == []
    overview = json.loads(_call(app, headers, "/api/overview").body)
    assert overview["accounts"] == [] and overview["summary"]["unconfigured_count"] == 0
    assert b'name="visible-base-accounts" content=""' in _call(app, headers, "/").body
    assert not app.account_dispatch.store.root.exists()
    assert {path: path.read_bytes() for path in original} == original

    # New accounts are explicit, and two accounts of the same kind remain independent.
    first = _account(app, headers, kind="us", name="")
    second = _account(app, headers, kind="us", name="")
    domestic = _account(app, headers, kind="domestic", name="")
    assert [profile["name"] for profile in (first, second, domestic)] == ["미국주식", "미국주식 2", "국내주식"]
    fresh = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert fresh["base_visible"] == [] and len(fresh["profiles"]) == 3
    scoped = {**headers, "x-rebalancer-token": _token(app, headers, first)}
    assert b'name="visible-base-accounts" content=""' in _call(app, scoped, f"/?account={first['id']}").body
    assert json.loads(_call(app, scoped, _scoped("/api/account-navigation", first)).body) == fresh
    assert {path: path.read_bytes() for path in original} == original


def test_legacy_account_visibility_preserves_names_drafts_preferences_and_unlinks(app_setup):
    app, headers, primary_env, targets = app_setup
    # Existing general-account credentials show its legacy US/domestic views without querying.
    navigation = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert navigation["base_visible"] == ["us", "domestic"]
    assert _account(app, headers, name="")["name"] == "미국주식 2"

    # Saved legacy names can be explicitly blank; drafts and US web preference files also count.
    primary_env.write_text("")
    shared_settings.save(targets, "balance.account-name.v1.pension", "", 0)
    shared_settings.save(targets, "balance.irp.draft.v1.real.12****34-29", {
        "targets": [{"symbol": "005930", "weight": "50"}],
    }, 0)
    preferences.path_for(targets).write_text("{}")
    navigation = json.loads(_call(app, headers, "/api/account-navigation").body)
    assert navigation["base_visible"] == ["us", "pension", "irp"]
    assert b'name="visible-base-accounts" content="us,pension,irp"' in _call(app, headers, "/").body
    app.account_dispatch.unlink_base("pension")
    assert json.loads(_call(app, headers, "/api/account-navigation").body)["base_visible"] == ["us", "irp"]
    # Visibility is retained even if the local server is started without password protection.
    app.auth = None
    app.account_dispatch = None
    assert b'name="visible-base-accounts" content="us,irp"' in _call(app, headers, "/").body
    assert _call(app, headers, "/api/accounts/pension").status == 404


def test_no_password_install_has_no_legacy_base_accounts(app_setup):
    app, headers, primary_env, _ = app_setup
    primary_env.write_text("")
    app.auth = None
    app.account_dispatch = None
    assert b'name="visible-base-accounts" content=""' in _call(app, headers, "/").body
    assert json.loads(_call(app, headers, "/api/overview").body)["accounts"] == []


def test_home_totals_include_same_type_profiles_once_and_keep_daily_history_separate(app_setup, monkeypatch):
    app, headers, primary_env, _ = app_setup
    primary_env.write_text("")

    class OverviewClient(FakeClient):
        def request(self, method, path, tr_id, *, params, **kwargs):
            super().request(method, path, tr_id, params=params, **kwargs)
            amount = {"11111111": "1000", "22222222": "2500"}[self.creds.account_no]
            return {"output1": [], "output2": [{"dnca_tot_amt": amount, "tot_evlu_amt": amount}]}, {}

    app.account_dispatch.client_factory = OverviewClient
    first = _account(app, headers, kind="domestic", name="첫 계좌")
    second = _account(app, headers, kind="domestic", name="둘째 계좌")
    draft = _account(app, headers, kind="us", name="연결 전")
    for profile, account in ((first, "11111111"), (second, "22222222")):
        scoped = {**headers, "x-rebalancer-token": _token(app, headers, profile)}
        assert _call(app, scoped, _scoped("/api/accounts/domestic/connect", profile),
                     _connection(account, kind="domestic")).status == 200

    draft_app = app.account_dispatch._app(app.account_dispatch.store.get(draft["id"]))
    monkeypatch.setattr(draft_app, "_overview_us", lambda: pytest.fail("Do not query a pending account"))
    overview = json.loads(_call(app, headers, "/api/overview").body)
    assert overview["accounts"] == []
    rows = {row["id"]: row for row in overview["profile_accounts"]}
    assert set(rows) == {first["id"], second["id"], draft["id"]}
    for profile in (first, second, draft):
        assert {key: rows[profile["id"]][key] for key in ("name", "default_name", "href")} == {
            key: profile[key] for key in ("name", "default_name", "href")
        }
    assert rows[first["id"]]["totals"]["total_value"] == "1000"
    assert rows[second["id"]]["totals"]["total_value"] == "2500"
    assert rows[draft["id"]]["status"] == "unconfigured" and rows[draft["id"]]["totals"] is None
    currency_totals = {row["currency"]: row for row in overview["currency_totals"]}
    assert currency_totals["KRW"]["total_value"] == "3500"
    assert currency_totals["KRW"]["expected_count"] == 2
    assert overview["combined_total"] == {"KRW": "3500", "USD": None, "partial": True}
    assert overview["summary"] == {"available_count": 2, "configured_count": 2, "error_count": 0, "unconfigured_count": 1}

    # Daily history still keys base accounts by kind and records each scoped account separately.
    local = app.overview()
    assert local["accounts"] == [] and local["profile_accounts"] == []
    first_app = app.account_dispatch._app(app.account_dispatch.store.get(first["id"]))
    scoped = first_app.overview()
    assert scoped["profile_accounts"] == []
    assert next(row for row in scoped["accounts"] if row["kind"] == "domestic")["totals"]["total_value"] == "1000"

    # A separately configured base account adds its own amount, not a duplicate profile row.
    _configure_base_kind(primary_env, "domestic", "01")
    overview = json.loads(_call(app, headers, "/api/overview").body)
    assert [row["kind"] for row in overview["accounts"]] == ["domestic"]
    assert next(row for row in overview["currency_totals"] if row["currency"] == "KRW")["total_value"] == "4500"

    second_app = app.account_dispatch._app(app.account_dispatch.store.get(second["id"]))
    def failed_balance(_):
        raise requests.ConnectionError("SECRET-URL-WITH-ACCOUNT")
    monkeypatch.setattr(second_app.account_provider, "snapshot", failed_balance)
    overview = json.loads(_call(app, headers, "/api/overview").body)
    failed = next(row for row in overview["profile_accounts"] if row["id"] == second["id"])
    assert failed["status"] == "error" and failed["configured"] and failed["totals"] is None
    assert overview["combined_total"] == {"KRW": "2000", "USD": None, "partial": True}
    assert "SECRET-URL" not in json.dumps(overview)
    shared_settings.path_for(second_app.targets_path).write_text("broken fixture settings")
    overview = json.loads(_call(app, headers, "/api/overview").body)
    failed = next(row for row in overview["profile_accounts"] if row["id"] == second["id"])
    assert failed["status"] == "error" and failed["name"] == second["default_name"]
    assert failed["href"] == second["href"]


def test_home_can_take_exchange_rate_from_an_added_us_account(app_setup):
    app, headers, primary_env, _ = app_setup
    primary_env.write_text("")
    app.account_dispatch.broker_factory_for = lambda provider: lambda settings: DemoBroker()
    us = _account(app, headers, kind="us", name="해외 계좌")
    scoped = {**headers, "x-rebalancer-token": _token(app, headers, us)}
    assert _call(app, scoped, _scoped("/api/accounts/us/connect", us), _connection("12345678")).status == 200
    overview = json.loads(_call(app, headers, "/api/overview").body)
    assert overview["accounts"] == [] and len(overview["profile_accounts"]) == 1
    assert overview["exchange_rate"]["krw_per_usd"] == "1400"
    total = overview["profile_accounts"][0]["totals"]["total_value"]
    assert overview["combined_total"]["USD"] == total
    assert Decimal(overview["combined_total"]["KRW"]) == Decimal(total) * 1400


def test_deleting_an_unconnected_profile_requires_its_own_token_and_leaves_other_data(app_setup):
    app, headers, primary_env, targets = app_setup
    draft = _account(app, headers, name="연결 중인 계좌")
    other = _account(app, headers, kind="isa", name="사용하는 계좌")
    draft_headers = {**headers, "x-rebalancer-token": _token(app, headers, draft)}
    other_headers = {**headers, "x-rebalancer-token": _token(app, headers, other)}
    assert _call(app, other_headers, _scoped("/api/accounts/isa/connect", other), _connection("21234567", kind="isa")).status == 200
    state = app.account_dispatch.store.get(draft["id"])
    child = app.account_dispatch._app(state)
    token = state.directory / f".kis_token-real-{'0' * 24}.json"
    token.touch(mode=0o600)
    token.write_text('{"access_token":"FIXTURE_ONLY"}')
    other_directory = app.account_dispatch.store.get(other["id"]).directory
    other_files = (primary_env, targets, *(file for file in other_directory.iterdir() if file.is_file()))
    before = {file: file.read_bytes() for file in other_files}

    route = "/api/account-profile/delete"
    endpoint = _scoped(route, draft)
    profiles = json.loads(_call(app, headers, "/api/account-navigation").body)["profiles"]
    assert [profile["can_delete"] for profile in profiles] == [True, False]
    assert _call(app, {**draft_headers, "cookie": ""}, endpoint, {}).status == 401
    assert _call(app, {**draft_headers, "origin": "https://invalid.example"}, endpoint, {}).status == 403
    assert _call(app, headers, endpoint, {}).status == 403
    assert _call(app, other_headers, endpoint, {}).status == 403
    assert _call(app, headers, route, {}).status == 404
    assert _call(app, draft_headers, endpoint).status == 404
    assert _call(app, draft_headers, endpoint, method="POST").status == 400
    assert _call(app, draft_headers, endpoint, {"id": other["id"]}).status == 400
    assert _call(app, other_headers, _scoped(route, other), {}).status == 409
    assert state.directory.exists()

    response = _call(app, draft_headers, endpoint, {})
    assert response.status == 200
    assert json.loads(response.body) == {"deleted": True}
    assert not state.directory.exists()
    assert _call(app, draft_headers, endpoint, {}).status == 404
    assert _call(app, draft_headers, f"/?account={draft['id']}").status == 404
    assert _call(child, draft_headers, "/api/settings", {"key": "balance.account-name.v1.us",
                                                        "value": "기존 탭", "version": 0}).status == 404
    assert not state.directory.exists()
    assert [profile["id"] for profile in json.loads(_call(app, headers, "/api/account-navigation").body)["profiles"]] == [other["id"]]
    assert {file: file.read_bytes() for file in other_files} == before


def test_persisting_a_first_connection_wins_over_a_concurrent_delete(app_setup):
    app, headers, _, _ = app_setup
    validating = threading.Event()
    finish_validation = threading.Event()

    class PausingClient(FakeClient):
        def token(self, *, force=False):
            validating.set()
            assert finish_validation.wait(timeout=4)
            return super().token(force=force)

    app.account_dispatch.client_factory = PausingClient
    draft = _account(app, headers)
    scope = {**headers, "x-rebalancer-token": _token(app, headers, draft)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        connecting = pool.submit(_call, app, scope, _scoped("/api/accounts/us/connect", draft), _connection("12341334"))
        try:
            assert validating.wait(timeout=4)
            deleting = pool.submit(_call, app, scope, _scoped("/api/account-profile/delete", draft), {})
        finally:
            finish_validation.set()
        assert connecting.result(timeout=4).status == 200
        assert deleting.result(timeout=4).status == 409
    profile = app.account_dispatch.store.get(draft["id"])
    assert profile is not None
    assert (profile.directory / "connection.json").is_file()


def test_same_kind_profiles_keep_credentials_preferences_and_logs_separate(app_setup):
    app, headers, primary_env, targets = app_setup
    legacy = {file: file.read_bytes() for file in (primary_env, targets)}
    one, two = _account(app, headers, name="계좌 하나"), _account(app, headers, name="계좌 둘")
    seen = []
    # Same masked account labels must not alias two different physical accounts.
    for profile, number, ticker, weight in [(one, "11121222", "VT", "35.50"), (two, "11131322", "VTI", "80")]:
        scoped = {**headers, "x-rebalancer-token": _token(app, headers, profile)}
        assert _call(app, scoped, _scoped("/api/accounts/us/connect", profile), _connection(number)).status == 200
        result = _call(app, scoped, _scoped("/api/preferences", profile), {
            "symbols": [ticker], "weights": {ticker: weight},
            "cash_usage": {"mode": "all", "value": "0"}, "buy_limit": None,
        })
        assert result.status == 200, result.body
        assert json.loads(result.body)["weights"] == {ticker: weight}
        seen.append(scoped)

    for profile, scoped, ticker, weight in [(one, seen[0], "VT", "35.50"), (two, seen[1], "VTI", "80")]:
        result = _call(app, scoped, _scoped("/api/preferences", profile))
        assert result.status == 200
        assert json.loads(result.body)["weights"] == {ticker: weight}
    assert _call(app, seen[0], _scoped("/api/preferences", two)).status == 403
    first, second = app.account_dispatch.apps()
    assert first.token != second.token
    assert first.account_provider.credentials().masked_account == second.account_provider.credentials().masked_account
    assert first.log_dir != second.log_dir and first.history.path != second.history.path
    assert first.account_provider.credentials().account_no != second.account_provider.credentials().account_no
    assert _call(app, seen[0], _scoped("/api/settings", one),
                 {"key": "balance.account-name.v1.us", "value": "계좌 하나 수정", "version": 1}).status == 200
    assert [p["name"] for p in app.account_dispatch.profiles()["profiles"]] == ["계좌 하나 수정", "계좌 둘"]
    assert {file: file.read_bytes() for file in legacy} == legacy
    assert not (targets.parent / "targets.yaml.web.json").exists()


def test_duplicate_physical_identity_cannot_be_linked_twice(app_setup):
    app, headers, _, _ = app_setup
    one, two = _account(app, headers), _account(app, headers)
    scopes = [(p, {**headers, "x-rebalancer-token": _token(app, headers, p)}) for p in (one, two)]
    assert _call(app, scopes[0][1], _scoped("/api/accounts/us/connect", one),
                 _connection("87654321")).status == 400

    ready = threading.Barrier(2)

    def connect(item):
        profile, request_headers = item
        ready.wait(timeout=2)
        return _call(app, request_headers, _scoped("/api/accounts/us/connect", profile),
                     _connection("12345678")).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(connect, scopes)) == [200, 400]
    assert sum(bool(p["configured"]) for p in app.account_dispatch.profiles()["profiles"]) == 1
    result = _call(app, headers, "/api/accounts/domestic/connect", _connection("12345678", kind="domestic"))
    assert result.status == 400
    assert "이미 등록된" in result.body.decode()


def test_reopening_after_registry_restart_preserves_scope(app_setup):
    app, headers, _, _ = app_setup
    extra = _account(app, headers)
    first_token = _token(app, headers, extra)
    scoped = {**headers, "x-rebalancer-token": first_token}
    assert _call(app, scoped, _scoped("/api/accounts/us/connect", extra), _connection("12312345")).status == 200
    assert _call(app, scoped, _scoped("/api/preferences", extra), {
        "symbols": ["VT"], "weights": {"VT": "45"},
        "cash_usage": {"mode": "all", "value": "0"}, "buy_limit": None,
    }).status == 200

    app.account_dispatch = AccountDispatch(app, client_factory=FakeClient)
    app.account_dispatch.restore()
    assert app.account_dispatch.profiles()["profiles"][0]["configured"]
    assert _call(app, scoped, _scoped("/api/preferences", extra)).status == 403
    new_token = _token(app, headers, extra)
    assert new_token != first_token
    response = _call(app, {**headers, "x-rebalancer-token": new_token}, _scoped("/api/preferences", extra))
    assert response.status == 200
    assert json.loads(response.body)["weights"] == {"VT": "45"}


def test_scheduler_skips_a_damaged_profile_but_registry_and_new_links_fail_closed(app_setup):
    app, headers, _, _ = app_setup
    healthy, damaged = _account(app, headers), _account(app, headers, kind="isa")
    dispatch = app.account_dispatch
    (dispatch.store.get(damaged["id"]).directory / "profile.json").write_text("{}")

    assert [child.scope_profile.id for child in dispatch.apps()] == [healthy["id"]]
    dispatch.restore()
    assert _call(app, headers, "/api/account-profiles").status == 400
    scoped = {**headers, "x-rebalancer-token": _token(app, headers, healthy)}
    assert _call(app, scoped, _scoped("/api/accounts/us/connect", healthy),
                 _connection("12345678")).status == 400
    child, = dispatch.apps()
    assert child.account_provider.connection_open("us")
