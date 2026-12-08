"""로컬 비밀번호·세션만 검사합니다. 네트워크나 실제 계좌를 사용하지 않습니다."""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from kis_rebalancer import web_auth
from kis_rebalancer.config import ConfigError
from kis_rebalancer.web_auth import AuthError, COOKIE_NAME, PasswordAuth, hash_password, save_password

PASSWORD = "test-password-123"


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


@pytest.fixture
def setup(monkeypatch):
    # 암호 연산 자체는 아래 실제 scrypt 검사에서 검증합니다. 상태 전이 테스트는 빠르게 실행합니다.
    monkeypatch.setattr(web_auth, "_derive", lambda password, salt: hashlib.sha256(password + salt).digest())
    clock = Clock()
    auth = PasswordAuth(hash_password(PASSWORD), now=clock)
    return auth, clock


def cookie(token):
    return f"{COOKIE_NAME}={token}"


def failure(auth, password="incorrect"):
    with pytest.raises(AuthError) as exc:
        auth.login(password)
    return exc.value


def test_real_scrypt_salts_hashes_and_verifies_without_plaintext():
    encoded = hash_password(PASSWORD)
    other = hash_password(PASSWORD)
    assert encoded != other and PASSWORD not in encoded
    assert re.fullmatch(r"scrypt\$131072\$8\$1\$[0-9a-f]{32}\$[0-9a-f]{64}", encoded)
    auth = PasswordAuth(encoded)
    assert failure(auth).status == 401
    token = auth.login(PASSWORD)
    assert auth.authenticated(cookie(token))
    assert PASSWORD not in repr(auth)


def test_six_digit_requested_format_is_supported(setup):
    auth = PasswordAuth(hash_password("012345"))
    assert auth.authenticated(cookie(auth.login("012345")))
    assert failure(auth, "12345").status == 401


@pytest.mark.parametrize("password", [None, 123456, True, "", "short", "x" * 257, "\ud800" * 6])
def test_invalid_password_configuration_is_rejected(password):
    with pytest.raises(ConfigError):
        hash_password(password)


def test_login_issues_independent_opaque_sessions_and_does_not_store_raw_tokens(setup):
    auth, _ = setup
    first, second = auth.login(PASSWORD), auth.login(PASSWORD)
    assert first != second and len(first) == 43
    assert auth.authenticated(cookie(first)) and auth.authenticated(cookie(second))
    assert first not in repr(auth._sessions) and second not in repr(auth._sessions)
    assert not PasswordAuth(hash_password(PASSWORD)).authenticated(cookie(first))


def test_cookie_security_flags_and_clearing(setup):
    auth, _ = setup
    token = auth.login(PASSWORD)
    secure = auth.cookie_header(token, secure=True)
    assert "HttpOnly" in secure and "SameSite=Strict" in secure and "Secure" in secure
    assert "Path=/" in secure and "Max-Age=43200" in secure and "Domain=" not in secure
    assert "Secure" not in auth.cookie_header(token, secure=False)
    assert "Max-Age=0" in auth.clear_cookie_header(secure=True)
    assert "Secure" in auth.clear_cookie_header(secure=True)
    assert "Secure" not in auth.clear_cookie_header(secure=False)
    with pytest.raises(ValueError):
        auth.cookie_header("bad\r\nheader", secure=True)


def test_absolute_expiry_is_not_extended_by_requests(setup):
    auth, clock = setup
    token = auth.login(PASSWORD)
    clock.value = auth.session_ttl - 1
    assert auth.authenticated(cookie(token))
    clock.value += 1
    assert not auth.authenticated(cookie(token))
    assert not auth._sessions


def test_logout_removes_only_this_session(setup):
    auth, _ = setup
    first, second = auth.login(PASSWORD), auth.login(PASSWORD)
    auth.logout(cookie(first))
    assert not auth.authenticated(cookie(first))
    assert auth.authenticated(cookie(second))
    auth.logout(cookie(first))
    auth.logout(None)


def test_session_capacity_evicts_oldest_instead_of_growing(setup):
    _, clock = setup
    auth = PasswordAuth(hash_password(PASSWORD), now=clock, max_sessions=2)
    old, middle, new = [auth.login(PASSWORD) for _ in range(3)]
    assert not auth.authenticated(cookie(old))
    assert auth.authenticated(cookie(middle)) and auth.authenticated(cookie(new))
    assert len(auth._sessions) == 2


@pytest.mark.parametrize("header", [None, "", 1, [], "rebalance_session=bad", "rebalance_session=" + "a" * 44,
                                  "rebalance_session=" + "a" * 42, "rebalance_session=" + "a" * 42 + "=",
                                  "x" * 8193, "rebalance_session=" + "a" * 43 + "\r\nother=1"])
def test_malformed_cookies_never_authenticate(setup, header):
    auth, _ = setup
    auth.login(PASSWORD)
    assert not auth.authenticated(header)
    auth.logout(header)


def test_duplicate_quoted_and_forged_cookies_are_rejected(setup):
    auth, _ = setup
    token = auth.login(PASSWORD)
    assert auth.authenticated(f"theme=dark; {cookie(token)}; another=1")
    assert not auth.authenticated(f"{cookie(token)}; {cookie(token)}")
    assert not auth.authenticated(f'{COOKIE_NAME}="{token}"')
    assert not auth.authenticated(cookie("a" * 43))
    assert not auth.authenticated(f"{COOKIE_NAME}=invalid; {cookie(token)}")


def test_fifth_wrong_attempt_globally_locks_out_even_correct_password(setup):
    auth, clock = setup
    existing = auth.login(PASSWORD)
    for _ in range(4):
        assert failure(auth).status == 401
    fifth = failure(auth)
    assert fifth.status == 429 and fifth.retry_after == 900
    # 기존 로그인 세션은 실패 제한 때문에 로그아웃되지 않습니다.
    assert auth.authenticated(cookie(existing))
    assert failure(auth, PASSWORD).status == 429
    clock.value += 899.5
    assert failure(auth, PASSWORD).retry_after == 1
    clock.value += 0.5
    assert auth.authenticated(cookie(auth.login(PASSWORD)))


def test_login_attempts_during_lockout_do_not_extend_it(setup):
    auth, clock = setup
    for _ in range(5):
        failure(auth)
    clock.value = 100
    assert failure(auth).retry_after == 800
    clock.value = 900
    assert auth.login(PASSWORD)


def test_success_and_elapsed_window_reset_failed_attempt_count(setup):
    auth, clock = setup
    for _ in range(4):
        failure(auth)
    auth.login(PASSWORD)
    assert failure(auth).status == 401
    clock.value += 901
    for _ in range(4):
        assert failure(auth).status == 401
    assert failure(auth).status == 429


def test_invalid_login_values_count_as_failed_guesses_and_do_not_echo_input(setup):
    auth, _ = setup
    for malformed in [None, {}, "", "\ud800"]:
        error = failure(auth, malformed)
        assert error.status == 401 and error.message == "비밀번호가 올바르지 않습니다."
    assert failure(auth, "x" * 100000).status == 429


def test_concurrent_bad_attempts_cannot_bypass_limit(setup, monkeypatch):
    auth, _ = setup
    original = web_auth._derive
    called = []

    def derive(password, salt):
        called.append(True)
        return original(password, salt)

    monkeypatch.setattr(web_auth, "_derive", derive)
    with ThreadPoolExecutor(max_workers=12) as pool:
        codes = list(pool.map(lambda _: failure(auth).status, range(20)))
    assert codes.count(401) == 4 and codes.count(429) == 16
    assert len(called) == 5


def test_atomic_config_contains_only_hash_and_is_owner_readable(setup, tmp_path):
    path = tmp_path / ".web-auth.json"
    save_password(path, PASSWORD)
    data = json.loads(path.read_text())
    assert set(data) == {"version", "password_hash"}
    assert PASSWORD not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    auth = PasswordAuth.from_file(path)
    assert auth.authenticated(cookie(auth.login(PASSWORD)))
    path.chmod(0o644)
    save_password(path, "changed-password")
    assert path.stat().st_mode & 0o777 == 0o600
    assert failure(PasswordAuth.from_file(path), PASSWORD).status == 401


def test_failed_config_replace_preserves_previous_file(setup, tmp_path, monkeypatch):
    path = tmp_path / ".web-auth.json"
    save_password(path, PASSWORD)
    original = path.read_bytes()

    def fail_replace(*_):
        raise OSError("do not expose raw failure")

    monkeypatch.setattr(web_auth.os, "replace", fail_replace)
    with pytest.raises(ConfigError, match="저장하지 못했습니다"):
        save_password(path, "replacement-password")
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("content", ["", "not json", "[]", "null", "{}", "{\"version\":true,\"password_hash\":\"bad\"}",
                                    "{\"version\":1,\"password_hash\":\"bad\"}",
                                    "{\"version\":1,\"version\":1,\"password_hash\":\"bad\"}", "x" * 8193])
def test_missing_or_corrupt_config_fails_closed(tmp_path, content):
    path = tmp_path / ".web-auth.json"
    with pytest.raises(ConfigError, match="인증 없이 시작하지 않습니다"):
        PasswordAuth.from_file(path)
    path.write_text(content)
    with pytest.raises(ConfigError, match="인증 없이 시작하지 않습니다"):
        PasswordAuth.from_file(path)


@pytest.mark.parametrize("encoded", [None, "", "scrypt$1$8$1$" + "a" * 32 + "$" + "b" * 64,
                                    "scrypt$9999999999999$8$1$" + "a" * 32 + "$" + "b" * 64,
                                    "scrypt$131072$8$1$" + "a" * 31 + "$" + "b" * 64,
                                    "scrypt$131072$8$1$" + "g" * 32 + "$" + "b" * 64])
def test_malformed_hash_cannot_request_unbounded_scrypt_work(encoded):
    with pytest.raises(ConfigError):
        PasswordAuth(encoded)


@pytest.mark.parametrize("options", [{"session_ttl": 0}, {"session_ttl": 1.5}, {"max_sessions": -1},
                                    {"failure_limit": 0}, {"failure_limit": True}, {"lockout_seconds": float("inf")}])
def test_invalid_limits_are_rejected(setup, options):
    with pytest.raises(ValueError):
        PasswordAuth(hash_password(PASSWORD), **options)
