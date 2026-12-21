"""Added accounts use temporary workspaces and fake, read-only brokerage responses."""

import os
import stat

import pytest
import requests

from kis_rebalancer import account_profiles, config, shared_settings
from kis_rebalancer.account_profiles import BaseUnlinkedAccounts, ProfileAccountProvider, ProfileStore, ProtectedProfile
from kis_rebalancer.kis_client import KISError


class FakeClient:
    def __init__(self, creds):
        self.creds = creds
        self.calls = []

    def token(self, *, force=False):
        self.calls.append(("token", force))
        if self.creds.app_secret == "BAD_FIXTURE_SECRET":
            raise KISError("DENIED", "BAD_FIXTURE_SECRET", "tokenP")
        return "fixture-token"

    def get_all(self, path, tr_id, params):
        self.calls.append(("GET", path, params["CANO"], params["ACNT_PRDT_CD"]))
        return [], {}

    def request(self, method, path, tr_id, *, params, **unused):
        assert method == "GET"
        self.calls.append((method, path, params["CANO"], params["ACNT_PRDT_CD"]))
        return {"output1": [], "output2": [{"dnca_tot_amt": "0", "tot_evlu_amt": "0"}]}, {}


@pytest.fixture(autouse=True)
def never_call_broker(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("a real HTTP request escaped the account fixture")

    monkeypatch.setattr(requests.sessions.Session, "request", denied)


def registration(account="12345678-01", *, env="real", app_secret="FIXTURE_SECRET"):
    return {"account": account, "app_key": "FIXTURE_KEY", "app_secret": app_secret, "env": env}


def test_profile_store_requires_explicit_creation_and_keeps_settings_separate(tmp_path):
    legacy = tmp_path / "targets.yaml"
    legacy.write_text("targets: [{symbol: EXISTING, weight: 1}]\n")
    store = ProfileStore(tmp_path / ".accounts")
    assert store.list() == []
    assert not store.root.exists()

    one = store.create("us", "   별도 투자  ")
    two = store.create("us", "")
    assert one.id != two.id
    assert one.default_name == "미국주식" and two.default_name == "미국주식 2"
    assert store.list() == [one, two]
    assert ProfileStore(store.root).get(two.id) == two
    assert legacy.read_text() == "targets: [{symbol: EXISTING, weight: 1}]\n"
    for profile in (one, two):
        assert len(profile.id) == 32
        if os.name != "nt":
            assert stat.S_IMODE(profile.directory.stat().st_mode) == 0o700
            assert stat.S_IMODE((profile.directory / "profile.json").stat().st_mode) == 0o600
        targets, settings = config.load_targets(profile.targets_path)
        assert targets == [] and settings.unmanaged == "ignore"
    assert shared_settings.load(one.targets_path)["balance.account-name.v1.us"]["value"] == "별도 투자"
    assert shared_settings.load(two.targets_path) == {}
    assert store.get("../" + two.id) is None


def test_store_never_loads_a_symlinked_profile_or_credentials(tmp_path):
    store = ProfileStore(tmp_path / ".accounts")
    profile = store.create("us", "")
    another_id = "b" * 32
    try:
        (store.root / another_id).symlink_to(profile.directory, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        pytest.skip("Windows account does not have permission to create fixture symlinks")
    with pytest.raises(config.ConfigError, match="저장 경로"):
        store.get(another_id)
    secrets = tmp_path / "other-credentials.json"
    secrets.write_text("{}")
    (profile.directory / "connection.json").symlink_to(secrets)
    provider = ProfileAccountProvider(profile)
    with pytest.raises(config.ConfigError, match="연결 정보"):
        provider.credentials()


def test_fallback_private_read_checks_opened_file_identity(tmp_path, monkeypatch):
    path = tmp_path / "private.json"
    replacement = tmp_path / "replacement.json"
    for candidate in (path, replacement):
        candidate.touch(mode=0o600)
        candidate.write_bytes(b"{}")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    assert account_profiles._private_read(path) == b"{}"

    actual_open = os.open

    def replace_before_open(filename, flags):
        replacement.replace(path)
        return actual_open(filename, flags)

    monkeypatch.setattr(os, "open", replace_before_open)
    with pytest.raises(OSError, match="private account file changed"):
        account_profiles._private_read(path)


def test_deleting_a_draft_keeps_remaining_default_names_unique(tmp_path):
    store = ProfileStore(tmp_path / ".accounts")
    first = store.create("us", "임시 계좌")
    kept = store.create("us", "")
    assert store.delete_draft(first.id)
    assert not store.delete_draft(first.id)
    assert store.list() == [kept]
    replacement = store.create("us", "")
    assert replacement.id != first.id
    assert replacement.default_name != kept.default_name
    assert kept.default_name == "미국주식 2"


def test_base_account_reserves_the_unsuffixed_type_name(tmp_path):
    store = ProfileStore(tmp_path / ".accounts")
    first = store.create("us", "", base_visible=True)
    second = store.create("us", "", base_visible=True)
    assert (first.default_name, second.default_name) == ("미국주식 2", "미국주식 3")
    assert store.create("domestic", "").default_name == "국내주식"
    assert store.create("us", "", base_visible=False).default_name == "미국주식"
    assert store.get(first.id).default_name == first.default_name


@pytest.mark.parametrize(("kind", "product"), [
    ("us", "01"), ("domestic", "01"), ("isa", "01"), ("pension", "22"), ("irp", "29"),
])
def test_unlink_hides_only_the_profile_and_preserves_its_files(tmp_path, kind, product):
    store = ProfileStore(tmp_path / ".accounts")
    profile = store.create(kind, "연결을 해제할 계좌")
    kept = store.create(kind, "계속 사용할 계좌")
    provider = ProfileAccountProvider(profile, client_factory=FakeClient)
    kept_provider = ProfileAccountProvider(kept, client_factory=FakeClient)
    provider.connect_account(kind, registration(f"12345678-{product}"))
    kept_provider.connect_account(kind, registration(f"98765432-{product}"))
    original = provider.account_connection(kind)
    before = {path: path.read_bytes() for account in (profile, kept) for path in account.directory.iterdir()}

    assert store.unlink(profile)
    assert not store.unlink(profile)
    assert not store.delete_draft(profile.id)
    assert not store.active(profile)
    assert store.active(kept)
    fresh = ProfileStore(store.root)
    assert fresh.get(profile.id) is None
    assert fresh.list() == [kept]
    assert provider.account_connection(kind) is None
    assert not provider.connection_open(kind)
    with pytest.raises(config.ConfigError):
        provider.connect_account(kind, registration(f"12345678-{product}"))
    with pytest.raises(config.ConfigError):
        provider.reconnect_account(kind, original, {"app_key": "NEW_KEY", "app_secret": "NEW_SECRET"})
    assert kept_provider.account_connection(kind) is not None
    assert {path: path.read_bytes() for path in before} == before


def test_base_unlink_persists_separately_without_writing_initial_settings(tmp_path):
    settings = tmp_path / "targets.yaml"
    keys = tmp_path / ".env"
    settings.write_text("targets: []\n")
    keys.write_text("FIXTURE_KEY=fixture\n")
    before = {path: path.read_bytes() for path in (settings, keys)}
    unlinked = BaseUnlinkedAccounts(settings)
    assert not unlinked.path.exists()
    assert unlinked.kinds == frozenset()

    unlinked.unlink("us")
    unlinked.unlink("irp")
    reloaded = BaseUnlinkedAccounts(settings)
    assert reloaded.kinds == {"us", "irp"}
    if os.name != "nt":
        assert stat.S_IMODE(reloaded.path.stat().st_mode) == 0o600
    assert {path: path.read_bytes() for path in before} == before


def test_failed_unlink_write_keeps_accounts_active(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / ".accounts")
    scoped = store.create("us", "")
    base = BaseUnlinkedAccounts(tmp_path / "targets.yaml")

    def fail(*args):
        raise OSError("fixture full disk")

    monkeypatch.setattr("kis_rebalancer.account_profiles._atomic_write", fail)
    with pytest.raises(config.ConfigError, match="연결 해제"):
        store.unlink(scoped)
    with pytest.raises(config.ConfigError, match="연결 해제"):
        base.unlink("us")
    assert store.get(scoped.id) == scoped
    assert base.kinds == frozenset()


@pytest.mark.parametrize("protected_file", ["connection.json", "targets.yaml", "targets.yaml.web.json", "history"])
def test_even_invalid_credentials_or_saved_account_data_protect_a_profile(tmp_path, protected_file):
    store = ProfileStore(tmp_path / ".accounts")
    profile = store.create("us", "삭제하면 안 되는 계좌")
    path = profile.directory / protected_file
    if protected_file == "history":
        path.mkdir(mode=0o700)
        path /= "daily.json"
    path.touch(mode=0o600)
    path.write_text("서버에 보존할 계좌 정보")
    before = path.read_bytes()

    assert not store.can_delete(profile)
    with pytest.raises(ProtectedProfile):
        store.delete_draft(profile.id)
    assert store.list() == [profile]
    assert path.read_bytes() == before


@pytest.mark.parametrize(("kind", "product"), [
    ("us", "01"), ("domestic", "01"), ("isa", "01"), ("pension", "22"), ("irp", "29"),
])
def test_safely_connects_only_the_selected_kind_with_no_environment_fallback(tmp_path, monkeypatch, kind, product):
    monkeypatch.setenv("KIS_APP_KEY", "LEGACY_TEST_KEY")
    monkeypatch.setenv("KIS_APP_SECRET", "LEGACY_TEST_SECRET")
    monkeypatch.setenv("KIS_ACCOUNT", "99887766-01")
    monkeypatch.setenv(f"KIS_{kind.upper()}_APP_KEY", "PROFILE_TEST_ENV_KEY")
    profile = ProfileStore(tmp_path / ".accounts").create(kind, "")
    clients = []

    def factory(credentials):
        client = FakeClient(credentials)
        clients.append(client)
        return client

    provider = ProfileAccountProvider(profile, client_factory=factory)
    assert provider.connection_open(kind)
    assert provider.account_connection("domestic" if kind == "us" else "us") is None
    with pytest.raises(config.ConfigError, match="연결된 계좌"):
        provider.credentials()
    with pytest.raises(config.ConfigError, match="유형"):
        provider.connect_account("domestic" if kind == "us" else "us", registration())
    assert clients == []

    result = provider.connect_account(kind, registration(f"12345678-{product}"))
    assert result == {"account": f"12****78-{product}"}
    client, = clients
    assert client.calls[0] == ("token", True)
    assert client.calls[-1][0] == "GET"
    assert client.calls[-1][2:] == ("12345678", product)
    assert client.creds.app_key == "FIXTURE_KEY"
    assert provider.credentials() == client.creds
    assert provider.account_connection(kind).shared_with is None
    if os.name != "nt":
        assert stat.S_IMODE((profile.directory / "connection.json").stat().st_mode) == 0o600
    assert ProfileAccountProvider(profile).credentials() == client.creds
    assert (ProfileAccountProvider(profile)._new_client(client.creds)._token_path.parent
            == profile.directory)


def test_rejected_explicit_alias_does_not_create_any_directory(tmp_path):
    store = ProfileStore(tmp_path / ".accounts")
    with pytest.raises(config.ConfigError, match="계좌 이름"):
        store.create("us", "첫째\n둘째")
    assert not store.root.exists()


def test_duplicate_account_guard_runs_before_contacting_broker(tmp_path):
    profile = ProfileStore(tmp_path / ".accounts").create("us", "")

    def reject(credentials):
        assert (credentials.env, credentials.account_no, credentials.product_code) == ("real", "12345678", "01")
        raise config.ConfigError("이미 존재하는 테스트 계좌")

    def broker_factory(credentials):
        pytest.fail("a duplicate account should not contact the broker")

    provider = ProfileAccountProvider(profile, identity_guard=reject, client_factory=broker_factory)
    with pytest.raises(config.ConfigError, match="이미 존재"):
        provider.connect_account("us", registration())
    assert provider.connection_open("us")
    assert not (profile.directory / "connection.json").exists()


def test_failed_link_and_key_rotation_do_not_change_credentials_or_target_files(tmp_path):
    profile = ProfileStore(tmp_path / ".accounts").create("us", "투자")
    provider = ProfileAccountProvider(profile, client_factory=FakeClient)
    credential_path = profile.directory / "connection.json"
    settings_path = shared_settings.path_for(profile.targets_path)
    targets_before = profile.targets_path.read_bytes()
    settings_before = settings_path.read_bytes()
    with pytest.raises(config.ConfigError, match="한투 인증") as rejected:
        provider.connect_account("us", registration(app_secret="BAD_FIXTURE_SECRET"))
    assert "BAD_FIXTURE_SECRET" not in str(rejected.value)
    assert not credential_path.exists()

    provider.connect_account("us", registration())
    original = provider.account_connection("us")
    contents_before = credential_path.read_bytes()
    with pytest.raises(config.ConfigError, match="한투 인증") as rejected:
        provider.reconnect_account("us", original, {"app_key": "NEW_FIXTURE_KEY", "app_secret": "BAD_FIXTURE_SECRET"})
    assert "BAD_FIXTURE_SECRET" not in str(rejected.value)
    assert provider.account_connection("us") == original and credential_path.read_bytes() == contents_before

    new_values = {"app_key": "NEW_FIXTURE_KEY", "app_secret": "NEW_FIXTURE_SECRET"}
    provider.reconnect_account("us", original, new_values)
    changed = provider.credentials()
    assert (changed.app_key, changed.app_secret) == (new_values["app_key"], new_values["app_secret"])
    assert (changed.env, changed.account_no, changed.product_code) == ("real", "12345678", "01")
    with pytest.raises(config.ConfigError, match="동시에 변경"):
        provider.reconnect_account("us", original, new_values)
    assert profile.targets_path.read_bytes() == targets_before
    assert settings_path.read_bytes() == settings_before
