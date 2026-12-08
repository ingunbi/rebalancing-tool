"""Domestic credentials stay separate from overseas settings; no real API calls."""

import os

import pytest

from kis_rebalancer import config
from kis_rebalancer.domestic import AccountProvider, BALANCE_PATH


BASE = {
    "KIS_ENV": "real",
    "KIS_APP_KEY": "OVERSEAS_TEST_KEY",
    "KIS_APP_SECRET": "OVERSEAS_TEST_SECRET",
    "KIS_ACCOUNT": "12345678-01",
}
DOMESTIC = {
    "KIS_DOMESTIC_ENV": "real",
    "KIS_DOMESTIC_APP_KEY": "DOMESTIC_TEST_KEY",
    "KIS_DOMESTIC_APP_SECRET": "DOMESTIC_TEST_SECRET",
    "KIS_DOMESTIC_ACCOUNT": "87654321-01",
}


@pytest.fixture(autouse=True)
def isolated_credentials_environment(monkeypatch):
    # load_dotenv mutates os.environ. Keep those changes inside each test, too.
    monkeypatch.setattr(os, "environ", {
        key: value for key, value in os.environ.items()
        if not key.startswith("KIS_")
    })


def write_env(tmp_path, domestic=None, *, base=True):
    values = {**(BASE if base else {}), **(domestic or {})}
    path = tmp_path / "credentials.env"
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    return path


def test_domestic_uses_its_complete_credentials_without_changing_overseas(tmp_path):
    path = write_env(tmp_path, DOMESTIC)
    overseas = config.load_credentials(path)
    before_file, before_environment = path.read_bytes(), dict(os.environ)
    domestic = config.load_domestic_credentials(path)
    assert domestic.account_no == "87654321"
    assert domestic.product_code == "01"
    assert domestic.app_key == DOMESTIC["KIS_DOMESTIC_APP_KEY"]
    assert domestic.app_secret == DOMESTIC["KIS_DOMESTIC_APP_SECRET"]
    assert config.load_credentials(path) == overseas
    assert overseas.account_no == "12345678"
    assert path.read_bytes() == before_file
    assert dict(os.environ) == before_environment


@pytest.mark.parametrize("fields", [{}, {**{key: "" for key in DOMESTIC}, "KIS_DOMESTIC_ENV": "real"}])
def test_absent_or_blank_domestic_credentials_use_existing_account(tmp_path, fields):
    path = write_env(tmp_path, fields)
    domestic = config.load_domestic_credentials(path)
    assert domestic.app_key == BASE["KIS_APP_KEY"]
    assert domestic.app_secret == BASE["KIS_APP_SECRET"]
    assert domestic.account_no == "12345678"


@pytest.mark.parametrize("missing", ["KIS_DOMESTIC_APP_KEY", "KIS_DOMESTIC_APP_SECRET", "KIS_DOMESTIC_ACCOUNT"])
def test_partial_domestic_configuration_never_borrows_overseas_values(tmp_path, missing):
    path = write_env(tmp_path, {**DOMESTIC, missing: ""})
    with pytest.raises(config.ConfigError, match=missing) as error:
        config.load_domestic_credentials(path)
    assert DOMESTIC["KIS_DOMESTIC_APP_KEY"] not in str(error.value)
    assert DOMESTIC["KIS_DOMESTIC_APP_SECRET"] not in str(error.value)


def test_file_changes_apply_even_after_overseas_dotenv_loaded_old_values(tmp_path):
    path = write_env(tmp_path, DOMESTIC)
    overseas = config.load_credentials(path)
    before_environment = dict(os.environ)
    assert config.load_domestic_credentials(path).account_no == "87654321"
    updated = {**DOMESTIC, "KIS_DOMESTIC_APP_KEY": "NEW_TEST_KEY",
               "KIS_DOMESTIC_APP_SECRET": "NEW_TEST_SECRET", "KIS_DOMESTIC_ACCOUNT": "11223344-01"}
    write_env(tmp_path, updated)
    domestic = config.load_domestic_credentials(path)
    assert (domestic.app_key, domestic.app_secret, domestic.account_no) == ("NEW_TEST_KEY", "NEW_TEST_SECRET", "11223344")
    assert config.load_credentials(path) == overseas
    assert dict(os.environ) == before_environment


def test_explicit_blank_file_values_disable_stale_domestic_environment(tmp_path, monkeypatch):
    for key, value in DOMESTIC.items():
        monkeypatch.setenv(key, value)
    path = write_env(tmp_path, {key: "" for key in DOMESTIC})
    domestic = config.load_domestic_credentials(path)
    assert domestic.account_no == "12345678"
    assert domestic.app_key == BASE["KIS_APP_KEY"]


def test_process_domestic_values_are_used_only_when_not_in_file(tmp_path, monkeypatch):
    for key, value in DOMESTIC.items():
        monkeypatch.setenv(key, value)
    path = write_env(tmp_path)
    assert config.load_domestic_credentials(path).account_no == "87654321"


@pytest.mark.parametrize("env", ["production", "sandbox", "LIVE"])
def test_invalid_domestic_environment_is_rejected(tmp_path, env):
    path = write_env(tmp_path, {**DOMESTIC, "KIS_DOMESTIC_ENV": env})
    with pytest.raises(config.ConfigError, match="KIS_DOMESTIC_ENV"):
        config.load_domestic_credentials(path)


@pytest.mark.parametrize("account", ["1234567-01", "12345678-abc", "12-345678-01", "not-an-account"])
def test_invalid_domestic_account_format_is_rejected(tmp_path, account):
    path = write_env(tmp_path, {**DOMESTIC, "KIS_DOMESTIC_ACCOUNT": account})
    with pytest.raises(config.ConfigError, match="KIS_DOMESTIC_ACCOUNT"):
        config.load_domestic_credentials(path)


@pytest.mark.parametrize("code", ["22", "29", "55"])
def test_pension_product_codes_do_not_enter_domestic_general_account_reader(tmp_path, code):
    path = write_env(tmp_path, {**DOMESTIC, "KIS_DOMESTIC_ACCOUNT": f"87654321-{code}"})
    with pytest.raises(config.ConfigError):
        config.load_domestic_credentials(path)


def test_secrets_are_literal_and_credentials_repr_masks_them(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_INTERPOLATION", "UNEXPECTED_REPLACEMENT")
    literal = "${TEST_INTERPOLATION}/DOMESTIC_SECRET"
    path = write_env(tmp_path, {**DOMESTIC, "KIS_DOMESTIC_APP_SECRET": literal})
    domestic = config.load_domestic_credentials(path)
    assert domestic.app_secret == literal
    assert DOMESTIC["KIS_DOMESTIC_APP_KEY"] not in repr(domestic)
    assert literal not in repr(domestic)
    assert "87654321" not in repr(domestic)
    assert "87****21-01" in repr(domestic)


def test_provider_passes_only_domestic_credentials_to_read_only_client(tmp_path):
    path = write_env(tmp_path, DOMESTIC)
    credentials_seen, calls = [], []

    class FakeClient:
        def request(self, method, endpoint, tr_id, **kwargs):
            calls.append((method, endpoint, tr_id, kwargs))
            assert method == "GET" and endpoint == BALANCE_PATH
            assert kwargs["params"]["CANO"] == "87654321"
            assert kwargs["params"]["ACNT_PRDT_CD"] == "01"
            return {"output1": [], "output2": [{"dnca_tot_amt": "50000", "tot_evlu_amt": "50000"}]}, {}

    def factory(credentials):
        credentials_seen.append(credentials)
        return FakeClient()

    provider = AccountProvider(path, client_factory=factory)
    assert provider.profiles()[0]["account"] == "87****21-01"
    assert calls == []
    result = provider.snapshot("domestic")
    assert len(credentials_seen) == 1
    assert credentials_seen[0].app_key == DOMESTIC["KIS_DOMESTIC_APP_KEY"]
    assert credentials_seen[0].app_secret == DOMESTIC["KIS_DOMESTIC_APP_SECRET"]
    assert result["status"] == "ok" and not result["read_only"]
    assert result["totals"]["deposit"] == "50000"
    assert "87654321" not in str(result)
    assert DOMESTIC["KIS_DOMESTIC_APP_SECRET"] not in str(result)


def test_partial_configuration_blocks_provider_before_network(tmp_path):
    path = write_env(tmp_path, {"KIS_DOMESTIC_APP_KEY": "ONLY_NEW_KEY"})

    def forbidden(_):
        raise AssertionError("Partial domestic settings must not query any account")

    result = AccountProvider(path, client_factory=forbidden).snapshot("domestic")
    assert result["status"] == "unconfigured"
    assert result["totals"] is None
    assert "KIS_DOMESTIC_APP_SECRET" in result["setup_message"]
    assert "ONLY_NEW_KEY" not in result["setup_message"]
