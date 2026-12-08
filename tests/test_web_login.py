"""로그인 전에는 화면·토큰·계좌 API에 접근할 수 없어야 합니다."""

import io
import json
import re
from http.client import parse_headers
from pathlib import Path
from unittest.mock import Mock

import pytest

from kis_rebalancer import cli, web
from kis_rebalancer.config import ConfigError
from kis_rebalancer.web_auth import PasswordAuth, hash_password, save_password

PUBLIC = "https://balance.example.test"
HOST = "balance.example.test"
LOCAL = "127.0.0.1:8766"
PASSWORD = "test-only-passphrase"


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


@pytest.fixture
def app(tmp_path, monkeypatch, password_hash):
    static = tmp_path / "static"
    static.mkdir()
    for name, content in {
        "index.html": "private portfolio __TOKEN__ __AUTH_ENABLED__",
        "app.js": "private program",
        "app.css": "private style",
        "login.html": "public password form",
        "login.js": "public login script",
        "login.css": "public login style",
    }.items():
        (static / name).write_text(content)
    monkeypatch.setattr(web, "STATIC", static)
    factory = Mock(side_effect=AssertionError("No financial broker should be contacted"))
    return web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=factory,
                      token="csrf-test", allowed_hosts={LOCAL},
                      auth=PasswordAuth(password_hash), public_origin=PUBLIC)


def call(app, method, path, body=None, *, cookie=None, origin=PUBLIC, host=HOST,
         token="csrf-test", content_type="application/json", extra_headers=None):
    headers = {"Host": host, "Content-Type": content_type}
    if origin is not None:
        headers["Origin"] = origin
    if token is not None:
        headers["X-Rebalancer-Token"] = token
    if cookie:
        headers["Cookie"] = cookie
    headers.update(extra_headers or {})
    response = app.handle(method, path, headers, json.dumps(body or {}).encode())
    return response


def login(app, **kwargs):
    response = call(app, "POST", "/auth/login", {"password": PASSWORD}, **kwargs)
    assert response.status == 200, response.body
    return response.headers["Set-Cookie"].split(";", 1)[0], response


@pytest.mark.parametrize("path", ["/api/status", "/api/accounts", "/api/accounts/isa", "/api/preferences", "/api/orders", "/api/execute/anything"])
def test_anonymous_reads_blocked_before_csrf_or_broker(app, path):
    response = call(app, "GET", path, token=None, origin=None)
    assert response.status == 401
    assert json.loads(response.body)["code"] == "auth_required"
    assert b"csrf-test" not in response.body
    app.broker_factory.assert_not_called()


@pytest.mark.parametrize("path", ["/api/execute", "/api/execute/id/buys", "/api/plan", "/api/preferences", "/api/accounts/isa/manual"])
def test_anonymous_mutations_are_blocked_even_with_known_csrf(app, path):
    assert call(app, "POST", path).status == 401
    assert app.latest is None and app.executions == {}
    app.broker_factory.assert_not_called()


@pytest.mark.parametrize("path", ["/", "/app.js", "/app.css", "/.env", "/.web-auth.json", "/logs/test.json"])
def test_anonymous_pages_never_reveal_source_or_configuration(app, path):
    response = call(app, "GET", path)
    assert response.status == 303 and response.headers["Location"] == "/login"
    assert response.body == b""


@pytest.mark.parametrize("path", ["/login", "/login.js", "/login.css"])
def test_login_assets_are_public_without_app_token(app, path):
    response = call(app, "GET", path, token=None)
    assert response.status == 200 and response.body.startswith(b"public")
    assert b"csrf-test" not in response.body and PASSWORD.encode() not in response.body
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000"


def test_login_session_grants_page_and_protected_api_but_not_csrf_bypass(app):
    cookie, response = login(app, token=None)
    assert all(flag in response.headers["Set-Cookie"] for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"))
    assert json.loads(response.body) == {"ok": True}
    page = call(app, "GET", "/", cookie=cookie)
    assert page.status == 200 and b"csrf-test true" in page.body
    assert call(app, "GET", "/api/accounts", cookie=cookie, token=None).status == 403
    assert call(app, "GET", "/api/accounts", cookie=cookie).status == 200
    assert call(app, "GET", "/login", cookie=cookie).headers["Location"] == "/"
    app.broker_factory.assert_not_called()


def test_local_login_cookie_works_without_secure_but_still_requires_origin(app):
    cookie, response = login(app, host=LOCAL, origin=f"http://{LOCAL}")
    assert "Secure" not in response.headers["Set-Cookie"]
    assert "HttpOnly" in response.headers["Set-Cookie"]
    assert call(app, "GET", "/", cookie=cookie, host=LOCAL, origin=None).status == 200


@pytest.mark.parametrize("origin", [None, "null", "https://evil.test", "http://balance.example.test", "https://balance.example.test.evil.test"])
def test_login_requires_exact_origin(app, origin):
    response = call(app, "POST", "/auth/login", {"password": PASSWORD}, origin=origin)
    assert response.status == 403 and "Set-Cookie" not in response.headers


def test_forwarded_headers_cannot_override_host_or_origin(app):
    extra = {"X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https"}
    assert call(app, "POST", "/auth/login", {"password": PASSWORD}, host="evil.test", extra_headers=extra).status == 403
    assert call(app, "POST", "/auth/login", {"password": PASSWORD}, host=LOCAL, extra_headers=extra).status == 403


def test_cross_origin_post_rejected_with_valid_session_and_token(app):
    cookie, _ = login(app)
    assert call(app, "POST", "/api/plan", cookie=cookie, origin="https://evil.test").status == 403
    assert call(app, "POST", "/auth/logout", cookie=cookie, origin=None).status == 403
    assert app.auth.authenticated(cookie)
    app.broker_factory.assert_not_called()


def test_logout_invalidates_session_and_requires_csrf(app):
    cookie, _ = login(app)
    assert call(app, "POST", "/auth/logout", cookie=cookie, token=None).status == 403
    response = call(app, "POST", "/auth/logout", cookie=cookie)
    assert response.status == 200 and "Max-Age=0" in response.headers["Set-Cookie"]
    assert call(app, "GET", "/api/accounts", cookie=cookie).status == 401


def test_login_rotates_existing_session(app):
    old, _ = login(app)
    new, _ = login(app, cookie=old)
    assert new != old
    assert not app.auth.authenticated(old) and app.auth.authenticated(new)


def test_wrong_password_and_global_rate_limit_do_not_expose_input(app):
    for attempt in range(5):
        response = call(app, "POST", "/auth/login", {"password": "wrong-secret"})
        assert response.status == (429 if attempt == 4 else 401)
        assert b"wrong-secret" not in response.body and "Set-Cookie" not in response.headers
    assert int(response.headers["Retry-After"]) > 0
    assert call(app, "POST", "/auth/login", {"password": PASSWORD}).status == 429


@pytest.mark.parametrize("body", [{}, {"password": 123}, {"password": PASSWORD, "extra": True}])
def test_login_input_shape(app, body):
    assert call(app, "POST", "/auth/login", body).status == 400


def test_login_requires_json_and_bounded_body(app):
    assert call(app, "POST", "/auth/login", {"password": PASSWORD}, content_type="text/plain").status == 415
    assert call(app, "POST", "/auth/login", {"password": "x" * web.MAX_BODY}).status == 413


def test_authenticated_internal_errors_do_not_disclose_exception_details(app, monkeypatch):
    cookie, _ = login(app)
    monkeypatch.setattr(app, "account_profiles", Mock(side_effect=RuntimeError("SECRET-FROM-EXCEPTION")))
    response = call(app, "GET", "/api/accounts", cookie=cookie)
    assert response.status == 500 and b"SECRET-FROM-EXCEPTION" not in response.body


@pytest.mark.parametrize("value", ["http://example.test", "https://example.test/path", "https://user:pass@example.test", "https://example.test?x=y", "https://example.test#frag", "https://example.test:444", "https://localhost", "https://bad_host.test", "https://example.test\\evil"])
def test_public_origin_validation(value):
    with pytest.raises(ConfigError):
        web.validate_public_origin(value)


def test_public_origin_requires_auth(tmp_path):
    with pytest.raises(ConfigError):
        web.WebApp(targets_path=tmp_path / "targets.yaml", broker_factory=Mock(), public_origin=PUBLIC)


@pytest.mark.parametrize("require,origin", [(True, None), (False, PUBLIC)])
def test_missing_auth_prevents_bind(tmp_path, monkeypatch, require, origin):
    binding = Mock(side_effect=AssertionError("must not bind"))
    monkeypatch.setattr(web, "bind", binding)
    assert web.serve(targets_path=str(tmp_path / "targets.yaml"), env_file="unused", demo=True,
                     port=8766, open_browser=False, public_origin=origin, require_password=require) == 2
    binding.assert_not_called()


def test_malformed_auth_never_falls_back_to_unprotected_local_mode(tmp_path, monkeypatch):
    (tmp_path / ".web-auth.json").write_text("invalid")
    binding = Mock()
    monkeypatch.setattr(web, "bind", binding)
    assert web.serve(targets_path=str(tmp_path / "targets.yaml"), env_file="unused", demo=True,
                     port=8766, open_browser=False) == 2
    binding.assert_not_called()


def test_server_wires_public_origin_and_password_before_serving(tmp_path, monkeypatch):
    save_password(tmp_path / ".web-auth.json", PASSWORD)
    server = Mock(server_address=("127.0.0.1", 8766))
    binding, captured = Mock(return_value=server), {}
    monkeypatch.setattr(web, "bind", binding)
    monkeypatch.setattr(web, "make_handler", lambda app: captured.setdefault("app", app))
    assert web.serve(targets_path=str(tmp_path / "targets.yaml"), env_file="unused", demo=True,
                     port=8766, open_browser=False, public_origin=PUBLIC) == 0
    binding.assert_called_once_with(8766, tries=1)
    assert captured["app"].auth is not None
    assert captured["app"].allowed_hosts == {LOCAL, "localhost:8766", HOST}
    assert captured["app"].public_origin == PUBLIC


def test_ui_cli_forwards_public_access_flags(monkeypatch):
    serve = Mock(return_value=0)
    monkeypatch.setattr(web, "serve", serve)
    assert cli.main(["ui", "--no-browser", "--public-origin", PUBLIC, "--require-password"]) == 0
    assert serve.call_args.kwargs["public_origin"] == PUBLIC
    assert serve.call_args.kwargs["require_password"] is True


@pytest.mark.parametrize("headers,status", [
    (b"Host: localhost\r\nContent-Length: -1\r\n", 400),
    (b"Host: localhost\r\nContent-Length: abc\r\n", 400),
    (b"Host: localhost\r\nContent-Length: 0\r\nContent-Length: 0\r\n", 400),
    (b"Host: localhost\r\nTransfer-Encoding: chunked\r\n", 400),
    (b"Host: localhost\r\nHost: evil.test\r\n", 400),
    (b"Content-Length: 0\r\n", 400),
    (b"Host: localhost\r\nContent-Length: 65537\r\n", 413),
    (b"Host: localhost\r\nContent-Length: 10\r\n", 400),
])
def test_bad_http_framing_does_not_dispatch(headers, status):
    app = Mock()
    handler = object.__new__(web.make_handler(app))
    handler.headers = parse_headers(io.BytesIO(headers + b"\r\n"))
    handler.rfile, handler.wfile = io.BytesIO(b""), io.BytesIO()
    handler.path = "/auth/login"
    handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
    handler._dispatch("POST")
    handler.send_response.assert_called_once_with(status)
    app.handle.assert_not_called()
    assert handler.close_connection


def test_login_form_never_puts_password_in_url():
    html = (Path(web.__file__).parent / "static" / "login.html").read_text(encoding="utf-8")
    form = re.search(r"<form[^>]*>", html).group(0)
    # 스크립트가 막혀도 브라우저 기본 제출이 GET(주소에 비밀번호 포함)이 되지 않아야 합니다.
    assert 'method="post"' in form and 'action="/auth/login"' in form
    assert re.search(r'<button id="login-submit"[^>]*\bdisabled\b', html)
    script = (Path(web.__file__).parent / "static" / "login.js").read_text(encoding="utf-8")
    assert "submit.disabled = false" in script


@pytest.mark.parametrize("query", ["password=secret", "password=", "x=1"])
def test_login_url_with_query_is_cleaned(app, query):
    response = call(app, "GET", f"/login?{query}", token=None)
    assert response.status == 303 and response.headers["Location"] == "/login"
    assert b"secret" not in response.body
