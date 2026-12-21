"""브라우저 화면용 로컬 웹 서버.

- 127.0.0.1 에만 바인딩하며, 외부 HTTPS 프록시 사용 시 서버 로그인을 적용합니다.
- 화면을 열 때마다 새로 만든 토큰이 있어야 API 를 부를 수 있고, Host 헤더도 검사합니다.
  다른 웹사이트가 몰래 이 서버로 주문 요청을 보내지 못하게 하기 위해서입니다.
- 주문은 화면에서 본 바로 그 계획(plan_id)으로만, 계산 후 5분 안에, 'yes' 를 입력해야 나갑니다.
- 매도 → 체결 확인 → 매수 순서는 서버가 지킵니다. 매도가 덜 체결된 채로 매수하려면 따로 확인을 받습니다.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

import requests

from .broker import Broker
from .config import (
    ConfigError, load_targets, portfolio_name, read_account_credentials, read_mock_sell_tr_id,
    read_overseas_credentials as load_credentials,
)
from .domestic import AccountProvider, settlement_cash
from .engine import (
    NY,
    blocking_orders,
    fit_partial_buys,
    log_path,
    make_plan,
    market_status_note,
    new_log,
    pending_among,
    place_one,
    refit_buys,
    result_to_dict,
    write_log,
)
from .kis_client import KISError
from .models import OpenOrder, OrderResult, Plan, PlanRow, Position, Settings, Side, Target
from .order_changes import OrderChanges
from . import history as history_mod, preferences, irp_plan, shared_settings, trade_history, fills, kr_orders
from .rebalance import PlanError
from .web_auth import AuthError, PasswordAuth

if TYPE_CHECKING:
    from .account_dispatch import AccountDispatch
    from .account_profiles import Profile

STATIC = Path(__file__).parent / "static"
PLAN_TTL = 300.0  # 계산 후 이 시간(초)이 지난 계획으로는 주문하지 않습니다.
MAX_BODY = 64 * 1024
TOKEN_HEADER = "x-rebalancer-token"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}


def validate_public_origin(value: str | None) -> str | None:
    """공개 주소는 명시한 단일 HTTPS DNS 호스트만 허용합니다."""
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname or ""
        valid_host = re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", hostname)
        if (parsed.scheme != "https" or not valid_host or len(hostname) > 253
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or parsed.netloc != parsed.netloc.lower()):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ConfigError("외부 주소는 경로 없이 https://호스트 형식으로 지정해 주세요.") from None
    return f"https://{parsed.netloc}"

BrokerFactory = Callable[[Settings], Broker]


class AccountViews(Protocol):
    """연결된 한국투자증권 국내·연금 계좌를 읽는 서비스. 주문 인터페이스는 없습니다.

    선택 속성 kinds: 조회할 수 있는 계좌 종류 (없으면 domestic 만).
    """

    def profiles(self) -> list[dict]: ...

    def snapshot(self, kind: str) -> dict: ...


ACCOUNT_TITLES = {
    "domestic": "한국투자 국내주식",
    "pension": "한국투자 연금저축",
    "irp": "한국투자 퇴직연금 IRP",
    "isa": "한국투자 ISA",
}


def unconfigured_account(kind: str) -> dict:
    title = ACCOUNT_TITLES[kind]
    message = f"{title} 계좌를 아직 연결하지 않았습니다. 계좌 이전 후 연결 설정이 필요합니다."
    if kind == "domestic":
        message = "한국투자증권 국내주식 계좌 조회 연결이 설정되지 않았습니다."
    elif kind == "irp":
        message += " IRP는 조회만 가능하며 API 주문은 지원하지 않습니다."
    return {
        "kind": kind, "title": title, "read_only": True, "configured": False,
        "broker": "한국투자증권", "source": "kis", "env": None, "account": None,
        "setup_message": message,
    }


class HttpError(Exception):
    def __init__(self, status: int, message: str, code: str = "", **extra):
        super().__init__(message)
        self.status, self.message, self.code, self.extra = status, message, code, extra


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class PlanRecord:
    id: str
    plan: Plan
    settings: Settings
    broker: Broker
    created: float
    allow_sell: bool
    preferences: dict = field(default_factory=dict)


@dataclass
class Execution:
    id: str
    record: PlanRecord
    state: str  # running | awaiting_buys | error | interrupted | done
    sell_order_nos: set[str]
    results: list[OrderResult]
    log: dict
    path: Path


# ---------------------------------------------------------------- JSON 변환 (화면 표시용)


def num(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


def _overview_number(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _overview_totals(holdings: Decimal | None, cash: Decimal | None, purchase=None, pnl=None) -> dict:
    values = {
        "holdings_value": holdings, "cash": cash,
        "total_value": holdings + cash if holdings is not None and cash is not None else None,
        "purchase_value": _overview_number(purchase), "pnl": _overview_number(pnl),
    }
    return {key: None if value is None else str(value) for key, value in values.items()}


def _overview_error(kind: str, title: str, currency: str) -> dict:
    return {
        "kind": kind, "title": title, "broker": "한국투자증권", "source": "kis", "currency": currency,
        "env": None, "account": None, "configured": True, "status": "error", "as_of": None,
        "totals": None, "holding_count": None, "cash_label": "", "cash_note": "", "notes": [],
        "error": "계좌 잔고를 조회하지 못했습니다. 잠시 후 다시 조회해 주세요.", "setup_message": "",
    }


def env_of(broker: Broker) -> str:
    if getattr(broker, "is_demo", False):
        return "demo"
    return "real" if broker.is_real else "mock"


def order_json(o: OpenOrder) -> dict:
    return {
        "order_no": o.order_no,
        "symbol": o.symbol,
        "side": o.side.value,
        "qty": o.qty,
        "filled_qty": o.filled_qty,
        "remaining_qty": o.remaining_qty,
        "price": num(o.price),
        "exchange": o.exchange,
        "date": o.date,
        "time": o.time,
    }


def result_json(r: OrderResult) -> dict:
    return {**result_to_dict(r), "limit_price": num(r.limit_price)}


def excluded_buys_json(plan: Plan, selected: dict[str, int] | None = None) -> list[dict]:
    excluded = dict(plan.excluded_buys)
    if selected is not None:
        for row in plan.buys:
            missed = row.trade_qty - selected.get(row.symbol, 0)
            if missed > 0:
                excluded[row.symbol] = excluded.get(row.symbol, 0) + missed
    return [{"symbol": row.symbol, "qty": excluded[row.symbol]} for row in plan.rows if row.symbol in excluded]


def plan_json(rec: PlanRecord) -> dict:
    p, s = rec.plan, rec.settings
    total = p.total_value or Decimal(1)
    account_cash = p.account_cash if p.account_cash is not None else p.cash
    return {
        "plan_id": rec.id,
        "ttl_seconds": PLAN_TTL,
        "allow_sell": rec.allow_sell,
        "total_value": num(p.total_value),
        "cash": num(p.cash),
        "account_cash": str(account_cash),
        "reserved_cash": str(p.reserved_cash),
        "buy_limit": num(p.buy_limit),
        "sale_proceeds_only": p.sale_proceeds_only,
        "simulation": p.simulation,
        "price_mode": p.price_mode,
        "account_total_value": str(p.total_value + (account_cash - p.cash if p.simulation else p.reserved_cash)),
        "account_est_cash_after": str(p.est_cash_after + p.reserved_cash),
        "preferences": rec.preferences,
        "cash_weight": num(p.cash / total),
        "cash_target_weight": num(p.cash_target_weight),
        "est_cash_after": num(p.est_cash_after),
        "est_cash_after_weight": num(p.est_cash_after / total),
        "sell_count": len(p.sells),
        "buy_count": len(p.buys),
        "sell_amount": num(sum((r.trade_amount for r in p.sells), Decimal(0))),
        "buy_amount": num(sum((r.trade_amount for r in p.buys), Decimal(0))),
        "excluded_buys": excluded_buys_json(p),
        "has_trades": p.has_trades,
        "rows": [
            {
                "symbol": r.symbol,
                "label": r.label,
                "exchange": r.exchange,
                "price": num(r.price),
                "qty": r.qty,
                "value": num(r.current_value),
                "current_weight": num(r.current_weight),
                "target_weight": num(r.target_weight),
                "target_qty": r.target_qty,
                "trade_qty": r.trade_qty,
                "side": r.side.value if r.side else None,
                "limit_price": num(r.limit_price) if r.trade_qty else None,
                "trade_amount": num(r.trade_amount),
                "post_weight": num(p.post_weight(r)),
                "note": r.note,
            }
            for r in p.rows
        ],
        "ignored": [{"symbol": x.symbol, "name": x.name, "qty": x.qty, "value": num(x.value)} for x in p.ignored],
        "warnings": p.warnings,
        "cash_note": p.cash_note,
        "settings": {
            "band_pct": num(s.band_pct),
            "min_trade_usd": num(s.min_trade_usd),
            "cash_buffer_usd": num(s.cash_buffer_usd),
            "fee_rate": num(s.fee_rate),
            "limit_offset_pct": num(s.limit_offset_pct),
            "unmanaged": s.unmanaged,
            "cash_source": s.cash_source,
        },
    }


# ---------------------------------------------------------------- 앱


class WebApp:
    def __init__(
        self,
        *,
        targets_path: str | Path,
        broker_factory: BrokerFactory,
        token: str | None = None,
        allowed_hosts: set[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        log_dir: str | Path = "logs",
        account_provider: AccountViews | None = None,
        auth: PasswordAuth | None = None,
        public_origin: str | None = None,
        history=None,
        scope_profile: Profile | None = None,
        navigation_dispatch: AccountDispatch | None = None,
    ):
        self.targets_path = Path(targets_path)
        self.fill_store = fills.FillStore(Path(targets_path).parent / "history" / "fills")
        self._fill_cache = {}
        self._latest_overview = None
        self.history = history  # HistoryStore / MemoryHistoryStore (조회 전용 자산 기록)
        self.broker_factory = broker_factory
        self.token = token or secrets.token_urlsafe(32)
        self.allowed_hosts = set(allowed_hosts or ())
        self.public_origin = validate_public_origin(public_origin)
        self.auth = auth
        if self.public_origin:
            if self.auth is None:
                raise ConfigError("외부 접속을 열려면 먼저 로그인 비밀번호를 설정해야 합니다.")
            self.allowed_hosts.add(urlsplit(self.public_origin).netloc)
        if self.auth is not None and not self.allowed_hosts:
            raise ConfigError("로그인 화면에 허용할 접속 주소가 필요합니다.")
        self.clock = clock
        self.log_dir = Path(log_dir)
        self.account_provider = account_provider
        self.scope_profile = scope_profile
        self.account_dispatch: AccountDispatch | None = None
        self.navigation_dispatch = navigation_dispatch
        self.kr_orders = kr_orders.OrderService(account_provider, Path(targets_path).parent / "history" / "kr-orders")
        self.order_changes = OrderChanges(self.targets_path.parent / "history" / "order-changes",
                                          clock, self._order_change_context, self._guard_order_change,
                                          self._link_amended_sale)
        self.latest: PlanRecord | None = None
        self.executions: dict[str, Execution] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------ 요청 처리

    def handle(self, method: str, raw_path: str, headers: dict[str, str], body: bytes = b"") -> Response:
        response = self._handle(method, raw_path, headers, body)
        response.headers = {**SECURITY_HEADERS, **response.headers}
        host = next((v for k, v in headers.items() if k.lower() == "host"), "")
        if self.public_origin and host == urlsplit(self.public_origin).netloc:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def _handle(self, method: str, raw_path: str, headers: dict[str, str], body: bytes = b"") -> Response:
        headers = {k.lower(): v for k, v in headers.items()}
        try:
            parts = urlsplit(raw_path)
            path = parts.path
            self._check_host(headers)
            if method == "GET" and path == "/login" and parts.query:
                # 스크립트 없이 제출된 예전 폼은 비밀번호를 주소에 붙입니다. 주소에서 즉시 제거합니다.
                return self._redirect("/login")
            if len(body) > MAX_BODY:
                raise HttpError(413, "요청이 너무 큽니다.")
            # Shared visual styles and the browser-local settings transfer are public.
            if method == "GET" and path in ("/base.css", "/settings-transfer.html", "/settings-transfer.js"):
                return self._static(method, path)
            if (self.account_dispatch is not None and parts.query and self.auth is not None
                    and self.auth.authenticated(headers.get("cookie", ""))):
                scoped = self.account_dispatch.route(method, parts, headers, body)
                if scoped is not None:
                    return scoped
            if self.auth is not None:
                auth_response = self._authenticate(method, path, headers, body)
                if auth_response is not None:
                    return auth_response
            if not path.startswith("/api/"):
                return self._static(method, path)
            self._check_token(headers)
            self._require_active_scope()
            navigation = self.account_dispatch or self.navigation_dispatch
            if navigation is not None and method in {"GET", "POST"} and path.rstrip("/") == "/api/account-navigation":
                data = self._json_body(body) if method == "POST" else {}
                return self._json(200, navigation.navigation(method, data))
            if method == "GET" and path.rstrip("/") == "/api/history":
                return self._json(200, self.history_summary())
            with self._lock:
                self._require_active_scope()
                if self.kr_orders.demo:
                    self.kr_orders.process_deferred()
                if (self.scope_profile is not None and self.navigation_dispatch is not None
                        and method == "POST" and path.rstrip("/") == "/api/account-profile/delete"):
                    if not body or self._json_body(body):
                        raise ConfigError("삭제할 계좌 요청을 확인해 주세요.")
                    return self._json(200, self.navigation_dispatch.delete_draft(self.scope_profile.id))
                if method == "POST" and path.rstrip("/") in ("/api/plan", "/api/preferences"):
                    self._require_available_account("us")
                    self._require_editable()
                    self.latest = None  # 형식·검증 오류가 있어도 이전 계획으로 실행하지 못합니다.
                data = self._json_body(body) if method == "POST" else {}
                return self._json(200, self._route(method, path, data))
        except HttpError as e:
            return self._json(e.status, {"error": e.message, "code": e.code, **e.extra})
        except AuthError as e:
            response = self._json(e.status, {"error": e.message, "code": "login_failed"})
            if e.retry_after:
                response.headers["Retry-After"] = str(e.retry_after)
            return response
        except preferences.PreferencesError as e:
            return self._json(400, {"error": str(e), "code": "preferences"})
        except ConfigError as e:
            return self._json(400, {"error": str(e), "code": "config"})
        except PlanError as e:
            return self._json(400, {"error": str(e), "code": "plan"})
        except KISError as e:
            return self._json(502, {"error": f"한국투자증권 API 오류: {e}", "code": "kis"})
        except Exception as e:  # 화면에 원인을 보여주고 서버는 계속 동작
            traceback.print_exc(file=sys.stderr)
            message = "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요." if self.auth else f"{type(e).__name__}: {e}"
            return self._json(500, {"error": message, "code": "internal"})

    @staticmethod
    def _redirect(path: str) -> Response:
        return Response(303, b"", headers={"Location": path})

    def _request_origin(self, headers: dict[str, str]) -> str:
        host = headers.get("host", "")
        if self.public_origin and host == urlsplit(self.public_origin).netloc:
            return self.public_origin
        if re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host):
            return f"http://{host}"
        raise HttpError(403, "허용되지 않은 접속 주소입니다.", "origin")

    def _check_origin(self, headers: dict[str, str]) -> None:
        if headers.get("origin") != self._request_origin(headers):
            raise HttpError(403, "같은 사이트의 로그인 화면에서 다시 시도해 주세요.", "origin")

    def _authenticate(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Response | None:
        assert self.auth is not None
        secure = self._request_origin(headers).startswith("https://")
        cookie = headers.get("cookie", "")
        if method == "POST" and path == "/auth/login":
            self._check_origin(headers)
            if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise HttpError(415, "로그인 요청 형식이 올바르지 않습니다.")
            data = self._json_body(body)
            if set(data) != {"password"} or not isinstance(data["password"], str):
                raise HttpError(400, "비밀번호를 입력해 주세요.")
            session = self.auth.login(data["password"])
            # 재로그인하면 이 브라우저의 이전 세션은 폐기합니다.
            self.auth.logout(cookie)
            response = self._json(200, {"ok": True})
            response.headers["Set-Cookie"] = self.auth.cookie_header(session, secure=secure)
            return response
        authenticated = self.auth.authenticated(cookie)
        if method == "GET" and path in ("/login", "/login.js"):
            if path == "/login" and authenticated:
                return self._redirect("/")
            name = {"/login": "login.html", "/login.js": "login.js"}[path]
            return Response(200, (STATIC / name).read_bytes(), CONTENT_TYPES[Path(name).suffix],
                            {"Content-Security-Policy": CSP.replace("form-action 'none'", "form-action 'self'")})
        if not authenticated:
            if path.startswith(("/api/", "/auth/")):
                raise HttpError(401, "로그인이 필요합니다.", "auth_required")
            return self._redirect("/login")
        if method == "POST":
            self._check_origin(headers)
        if method == "POST" and path == "/auth/logout":
            self._check_token(headers)
            self.auth.logout(cookie)
            response = self._json(200, {"ok": True})
            response.headers["Set-Cookie"] = self.auth.clear_cookie_header(secure=secure)
            return response
        return None

    def _check_host(self, headers: dict[str, str]) -> None:
        if self.allowed_hosts and headers.get("host", "") not in self.allowed_hosts:
            raise HttpError(403, "허용되지 않은 주소로 접속했습니다.", "host")

    def _check_token(self, headers: dict[str, str]) -> None:
        if not hmac.compare_digest(headers.get(TOKEN_HEADER, ""), self.token):
            raise HttpError(403, "화면을 새로고침한 뒤 다시 시도하세요.", "token")

    @staticmethod
    def _json_body(body: bytes) -> dict:
        if not body:
            return {}
        try:
            data = preferences.decode_json(body)
        except ValueError as e:
            raise HttpError(400, "요청 형식이 올바르지 않습니다.") from e
        if not isinstance(data, dict):
            raise HttpError(400, "요청 형식이 올바르지 않습니다.")
        return data

    @staticmethod
    def _json(status: int, payload: dict) -> Response:
        return Response(status, json.dumps(payload, ensure_ascii=False).encode(), headers=dict(SECURITY_HEADERS))

    def _static(self, method: str, path: str) -> Response:
        if method != "GET":
            raise HttpError(405, "지원하지 않는 요청입니다.")
        name = {"/": "index.html", "/app.js": "app.js", "/app.css": "app.css", "/base.css": "base.css", "/irp.js": "irp.js", "/kr-orders.js": "kr-orders.js", "/isa-targets.js": "isa-targets.js", "/nav-order.js": "nav-order.js", "/shared-settings.js": "shared-settings.js", "/account-performance.js": "account-performance.js", "/account-profiles.js": "account-profiles.js", "/settings-transfer.html": "settings-transfer.html", "/settings-transfer.js": "settings-transfer.js"}.get(path)
        if name is None:
            raise HttpError(404, "없는 페이지입니다.")
        content = (STATIC / name).read_bytes()
        if name == "index.html":
            content = content.replace(b"__TOKEN__", self.token.encode())
            content = content.replace(b"__AUTH_ENABLED__", b"true" if self.auth else b"false")
            profile = self.scope_profile
            content = content.replace(b"__ACCOUNT_PROFILES__", b"true" if self.account_dispatch is not None or profile else b"false")
            content = content.replace(b"__ACCOUNT_SCOPE_ID__", profile.id.encode() if profile else b"")
            content = content.replace(b"__ACCOUNT_SCOPE_KIND__", profile.kind.encode() if profile else b"")
            content = content.replace(b"__ACCOUNT_SCOPE_NAME__", escape(profile.default_name).encode() if profile else b"")
            content = content.replace(b"__VISIBLE_BASE_ACCOUNTS__", ",".join(self.visible_base_kinds()).encode())
        security = {
            "Cache-Control": "no-store",
            "Content-Security-Policy": CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        }
        return Response(200, content, CONTENT_TYPES[Path(name).suffix], security)

    def _route(self, method: str, path: str, data: dict) -> dict:
        parts = path.strip("/").split("/")[1:]  # "api" 다음부터
        self._check_account_route(method, parts, data)
        match method, parts:
            case "POST", ["account-unlink"]:
                return self._unlink_account(data)
            case "GET", ["account-profiles"] if self.account_dispatch is not None:
                return self.account_dispatch.profiles()
            case "POST", ["account-profiles"] if self.account_dispatch is not None:
                return self.account_dispatch.create(data)
            case "GET", ["account-balance"] if self.scope_profile is not None and self.scope_profile.kind == "us":
                return self._scoped_us_balance()
            case "GET", ["accounts", kind, "connection"] if kind in AccountProvider.connection_kinds:
                connection = self.account_provider.account_connection(kind) if self._account_connect_enabled() else None
                if connection is None:
                    return {"can_reconnect": False, "account": None, "shared_with": None}
                return {
                    "can_reconnect": connection.reconnect_reason is None,
                    "account": connection.credentials.masked_account,
                    "shared_with": connection.shared_with,
                    **({"reconnect_reason": connection.reconnect_reason} if connection.reconnect_reason else {}),
                }
            case "POST", ["accounts", kind, "reconnect"] if kind in AccountProvider.connection_kinds:
                return self._reconnect_account(kind, data)
            case "POST", ["accounts", kind, "connect"] if kind in AccountProvider.connection_kinds:
                if not self._account_connect_enabled():
                    raise HttpError(403, "로그인 보호가 적용된 계좌 화면에서 연결할 수 있습니다.", "connection_disabled")
                if kind == "us":
                    self._require_editable()
                if self.account_dispatch is None:
                    result = self.account_provider.connect_account(kind, data)
                else:
                    result = self.account_dispatch.connect_primary(
                        kind, data, lambda: self.account_provider.connect_account(kind, data)
                    )
                self._latest_overview = None
                self._fill_cache.pop(kind, None)
                return result
            case "POST", [kind, "orders", "cancel-deferred"] if kind in kr_orders.KINDS:
                return self.kr_orders.cancel_deferred(kind, data)
            case "POST", [kind, "orders", "change", operation] if kind in ("us", *kr_orders.KINDS):
                if operation == "quote":
                    return self.order_changes.quote(kind, data)
                if operation == "prepare":
                    return self.order_changes.prepare(kind, data)
                if operation == "execute":
                    result = self.order_changes.execute(kind, data)
                    self._fill_cache.pop(kind, None)
                    if kind == "us":
                        self.latest = None
                    else:
                        self.kr_orders.plans.pop(kind, None)
                    return result
            case "POST", [kind, "orders", action] if kind in kr_orders.KINDS and action in ("prepare", "execute", "acknowledge"):
                if self._active():
                    raise ConfigError("진행 중인 미국주식 주문을 먼저 확인하세요.")
                result = getattr(self.kr_orders, action)(kind, data)
                if action == "execute":
                    self._fill_cache.pop(kind, None)
                return result
            case "GET", [kind, "orders", "open"] if kind in kr_orders.KINDS:
                return self.kr_orders.open_orders(kind)
            case "GET", [kind, "orders"] if kind in kr_orders.KINDS:
                return self._with_execution_fills(kind, self.kr_orders.records(kind))
            case "GET", ["status"]:
                return self.status()
            case "GET", ["overview"]:
                return self.overview(include_profiles=True)
            case ("GET", ["fills", kind] | ["fills", kind, "refresh"]) if kind in ("us", "domestic", "pension", "irp", "isa"):
                return self.execution_history(kind, refresh=len(parts) == 3)
            case "GET", ["trade-history"]:
                result = trade_history.read(self.log_dir)
                try:
                    records = self.kr_orders.load()
                except ConfigError:
                    records = []
                    result["skipped"] += 1
                for record in records:
                    result["entries"].append({
                        "id": record["id"], "kind": record["kind"], "env": record["env"],
                        "account": record["account"], "at": record["at"], "time_basis": "order",
                        "symbol": record["symbol"], "side": record["side"], "qty": record["qty"],
                        "limit_price": record["limit_price"], "currency": "KRW", "order_no": record["order_no"], "code": "",
                        "status": record["state"] if record["state"] in ("accepted", "rejected", "externally_checked") else "unknown",
                    })
                unlinked = self._unlinked_base_kinds()
                if unlinked:
                    result["entries"] = [entry for entry in result["entries"] if entry.get("kind") not in unlinked]
                result["entries"].sort(key=lambda r: r.get("at") or "", reverse=True)
                result["truncated"] = result["truncated"] or len(result["entries"]) > 2000
                result["entries"] = result["entries"][:2000]
                return result
            case "GET", ["accounts"]:
                return self.account_profiles()
            case "POST", [kind, "compare"] if kind in ("domestic", "pension", "irp", "isa"):
                targets, mode, cash, fee = irp_plan.validate(data)
                buy_limit = irp_plan.buy_limit_from(data)
                no_sell = irp_plan.no_sell_from(data)
                options = irp_plan.plan_options_from(data)
                price_mode = data.get("price_mode", "current")
                if price_mode not in kr_orders.PRICE_MODES:
                    raise ConfigError("비교 가격 방식을 확인하세요.")
                snapshot = self.account_snapshot(kind)
                if not snapshot.get("configured"):
                    raise ConfigError(f"{kind.upper()} 계좌를 먼저 연결하세요.")
                quote_targets = irp_plan.plan_targets(snapshot, targets, options["unmanaged"])
                quotes = self.account_provider.account_quotes(kind, [t["symbol"] for t in quote_targets])
                if kind in kr_orders.KINDS and not snapshot.get("read_only"):
                    return self.kr_orders.compare(kind, snapshot, targets, mode, cash, fee, quotes,
                                                  buy_limit=buy_limit, no_sell=no_sell, **options)
                result = irp_plan.compare(snapshot, targets, mode, cash, fee, quotes, preview=True,
                                          buy_limit=buy_limit, no_sell=no_sell, **options)
                if kind == "irp" and snapshot.get("env") == "real" and mode != "simulation":
                    prices = {row["symbol"]: Decimal(row["price"]) for row in result["rows"]
                              if row["trade_qty"] > 0 or row.get("excluded_buy_qty")}
                    buying_power = self.account_provider.irp_buying_power(prices, fee) if prices else {}
                    if buying_power:
                        result = irp_plan.compare(snapshot, targets, mode, cash, fee, quotes, preview=True,
                                                  buy_limit=buy_limit, buying_power=buying_power,
                                                  no_sell=no_sell, **options)
                return self._reference_prices(kind, result, price_mode, snapshot.get("env"))
            case "GET", ["accounts", kind]:
                return self.account_snapshot(kind)
            case "POST", ["plan"]:
                return self.create_plan(no_sell=bool(data.get("no_sell")), overrides=data)
            case "GET", ["settings"]:
                return {"entries": shared_settings.load(self.targets_path)}
            case "POST", ["settings"]:
                try:
                    entry = shared_settings.save(self.targets_path, data.get("key"), data.get("value"), data.get("version"))
                except shared_settings.Conflict as exc:
                    raise HttpError(409, str(exc), "settings_conflict") from exc
                return {"entry": entry}
            case "GET", ["preferences"]:
                return self.get_preferences()
            case "POST", ["preferences"]:
                return self.save_preferences(data)
            case "GET", ["orders"]:
                return self.orders()
            case "POST", ["execute"]:
                return self.start_execution(str(data.get("plan_id", "")), str(data.get("confirm", "")), auto_buy=data.get("auto_buy") is True,
                                            reuse_sale_proceeds=data.get("reuse_sale_proceeds") is True)
            case "GET", ["execute", exec_id, "fills"]:
                return self.execution_fills(exec_id)
            case "GET", ["execute", exec_id]:
                return self.execution_status(exec_id)
            case "POST", ["execute", exec_id, "buys"]:
                return self.place_buys(exec_id, proceed_unfilled=bool(data.get("proceed_unfilled")))
            case "POST", ["execute", exec_id, "reuse-sale-proceeds"]:
                return self.enable_auto_sale_proceeds(exec_id, data.get("confirm"))
            case "POST", ["execute", exec_id, "finish"]:
                return self.finish_execution(exec_id)
        raise HttpError(404, "없는 API 입니다.")

    # ------------------------------------------------ API

    def _targets(self):
        return load_targets(self.targets_path)

    def _scope_active(self) -> bool:
        if self.scope_profile is None:
            return True
        if self.navigation_dispatch is not None:
            return self.navigation_dispatch.store.active(self.scope_profile)
        return self.scope_profile.directory.is_dir()

    def _require_active_scope(self) -> None:
        if not self._scope_active():
            raise HttpError(404, "등록된 추가 계좌를 찾을 수 없습니다.", "account_not_found")

    def _unlinked_base_kinds(self) -> set[str]:
        if self.account_dispatch is not None:
            return {kind for kind in AccountProvider.connection_kinds if self.account_dispatch.base_unlinked(kind)}
        if self.scope_profile is None and isinstance(self.account_provider, AccountProvider) and not self.account_provider.demo:
            from .account_profiles import BaseUnlinkedAccounts

            return set(BaseUnlinkedAccounts(self.targets_path).kinds)
        return set()

    def visible_base_kinds(self, entries: dict | None = None) -> tuple[str, ...]:
        """Real base accounts come from local credentials or explicitly saved legacy settings."""
        if self.navigation_dispatch is not None:
            return self.navigation_dispatch.parent.visible_base_kinds(entries)
        unlinked = self._unlinked_base_kinds()
        kinds = tuple(kind for kind in AccountProvider.connection_kinds if kind not in unlinked)
        provider = self.account_provider
        if not isinstance(provider, AccountProvider) or provider.demo:
            return kinds
        if entries is None:
            try:
                entries = shared_settings.load(self.targets_path)
            except ConfigError:
                # The settings endpoint reports corruption separately. Keep configured accounts accessible.
                entries = {}
        registered = set()
        for key in entries:
            match = shared_settings.ACCOUNT_NAME.fullmatch(key) or shared_settings.DRAFT.fullmatch(key)
            if match:
                registered.add(match.group(1))
        if preferences.path_for(self.targets_path).is_file():
            registered.add("us")
        for kind in kinds:
            if kind in registered:
                continue
            try:
                if read_account_credentials(provider.env_file, kind) is not None:
                    registered.add(kind)
            except (ConfigError, OSError, UnicodeError):
                continue
        return tuple(kind for kind in kinds if kind in registered)

    def _require_available_account(self, kind: str) -> None:
        if kind in self._unlinked_base_kinds():
            raise HttpError(404, "연결을 해제한 계좌입니다. 홈에서 계좌를 선택해 주세요.", "account_unlinked")

    def _check_account_route(self, method: str, parts: list[str], data: dict) -> None:
        match parts:
            case ["accounts" | "fills", kind, *_]:
                self._require_available_account(kind)
            case ["status" | "preferences" | "plan" | "orders" | "execute", *_]:
                self._require_available_account("us")
            case ["settings"] if method == "POST" and isinstance(key := data.get("key"), str):
                match = shared_settings.ACCOUNT_NAME.fullmatch(key) or shared_settings.DRAFT.fullmatch(key)
                if match:
                    self._require_available_account(match.group(1))
            case [kind, *_] if kind in AccountProvider.connection_kinds:
                self._require_available_account(kind)

    def _provided_kinds(self) -> tuple[str, ...]:
        if self.account_provider is None:
            return ()
        return tuple(getattr(self.account_provider, "kinds", ("domestic",)))

    def _reference_prices(self, kind: str, result: dict, price_mode: str, env: str | None) -> dict:
        trades = [row for row in result["rows"] if row["trade_qty"]]
        if price_mode == "current" or env == "demo":
            # The demo quotes the same synthetic price on both sides of the book.
            for row in trades:
                row["reference_price"] = row["price"]
        elif trades and env == "real":
            broker = kr_orders.OrderBroker(self.account_provider.execution_client(kind))
            for row in trades:
                side = "buy" if row["trade_qty"] > 0 else "sell"
                try:
                    row["reference_price"] = kr_orders.best_price(broker, {**row, "side": side})
                except (ConfigError, KISError, requests.RequestException):
                    row["reference_price"] = None
        return {**result, "price_mode": price_mode}

    def account_profiles(self) -> dict:
        provided = {}
        if self.account_provider is not None:
            provided = {profile["kind"]: profile for profile in self.account_provider.profiles()}
        # 연금·ISA는 각각의 계좌 연결이 필요합니다. 기본 계좌나 과거 보유내역으로 대체하지 않습니다.
        visible = set(ACCOUNT_TITLES) if self.scope_profile else set(self.visible_base_kinds())
        return {"accounts": [provided.get(kind) or unconfigured_account(kind) for kind in ACCOUNT_TITLES if kind in visible]}

    def _account_connect_enabled(self) -> bool:
        return self.auth is not None and isinstance(self.account_provider, AccountProvider) and not self.account_provider.demo

    def _unlink_account(self, data: dict) -> dict:
        dispatch = self.navigation_dispatch if self.scope_profile is not None else self.account_dispatch
        if dispatch is None or not self._account_connect_enabled():
            raise HttpError(404, "없는 API 입니다.")
        kind = data.get("kind")
        if set(data) != {"kind"} or kind not in AccountProvider.connection_kinds:
            raise ConfigError("연결을 해제할 계좌 유형을 확인해 주세요.")
        if self.scope_profile is not None and kind != self.scope_profile.kind:
            raise HttpError(404, "이 계좌에서 사용할 수 없는 API입니다.", "account_route")
        self._require_available_account(kind)
        connection = self.account_provider.account_connection(kind)
        if connection is None:
            raise HttpError(409, "아직 연결된 계좌가 없습니다.", "account_not_connected")
        if kind == "us":
            self._require_editable()
        if kind in kr_orders.KINDS:
            try:
                self.kr_orders.blocked_account(kr_orders.account_identity(connection.credentials))
            except ConfigError as exc:
                raise HttpError(409, str(exc), "account_unlink_busy") from exc

        result = dispatch.unlink_profile(self.scope_profile) if self.scope_profile else dispatch.unlink_base(kind)
        if kind == "us":
            self.latest = None
        self.kr_orders.plans.pop(kind, None)
        self._fill_cache.pop(kind, None)
        self._latest_overview = None
        self.order_changes.tickets = {
            token: ticket for token, ticket in self.order_changes.tickets.items() if ticket.kind != kind
        }
        return result

    def _reconnect_account(self, kind: str, data: dict) -> dict:
        if not self._account_connect_enabled():
            raise HttpError(403, "로그인 보호가 적용된 계좌 화면에서 다시 연결할 수 있습니다.", "connection_disabled")
        connection = self.account_provider.account_connection(kind)
        if connection is None:
            raise ConfigError("아직 연결된 계좌가 없습니다. 계좌를 먼저 연결해 주세요.")
        if connection.reconnect_reason:
            raise ConfigError(connection.reconnect_reason)

        affected = {kind, connection.shared_with} if connection.shared_with else {kind}
        if "us" in affected:
            self._require_editable()
        if affected.intersection(kr_orders.KINDS):
            self.kr_orders.blocked_account(kr_orders.account_identity(connection.credentials))

        result = self.account_provider.reconnect_account(kind, connection, data)
        if "us" in affected:
            self.latest = None
        for account_kind in affected:
            self.kr_orders.plans.pop(account_kind, None)
            self._fill_cache.pop(account_kind, None)
        self.order_changes.tickets = {
            token: ticket for token, ticket in self.order_changes.tickets.items() if ticket.kind not in affected
        }
        self._latest_overview = None
        return result

    def account_snapshot(self, kind: str) -> dict:
        if kind not in ACCOUNT_TITLES:
            raise HttpError(404, "없는 계좌 조회 화면입니다.", "not_found")
        if kind not in self._provided_kinds():
            profile = unconfigured_account(kind)
            return {**profile, "status": "unconfigured", "currency": "KRW", "as_of": None,
                    "totals": None, "holdings": [], "notes": []}
        try:
            snapshot = self.account_provider.snapshot(kind)
            if not snapshot["configured"] and self._account_connect_enabled():
                return {**snapshot, "can_connect": True,
                        "setup_message": "계좌번호와 이 계좌에 발급된 App Key, App Secret을 입력해 주세요."}
            return snapshot
        except KISError as exc:
            if exc.invalid_app_credentials:
                raise self._balance_credentials_error() from exc
            raise
        except requests.RequestException as exc:
            # 네트워크 예외 문자열에는 계좌 쿼리가 포함될 수 있어 화면에 그대로 노출하지 않습니다.
            raise HttpError(502, "계좌 잔고를 조회하지 못했습니다. 연결 상태를 확인하고 다시 조회하세요.", "account_connection") from exc

    @staticmethod
    def _balance_credentials_error() -> HttpError:
        return HttpError(502, "한투 인증에 실패했습니다. 새 App Key와 App Secret으로 다시 연결해 주세요.",
                         "kis_credentials_invalid")

    def _overview_kr(self, kind: str) -> dict:
        try:
            snapshot = self.account_snapshot(kind)
            totals = snapshot.get("totals") or {}
            holdings = _overview_number(totals.get("holdings_value"))
            cash = _overview_number(settlement_cash(totals))
            configured = snapshot["configured"]
            # 일반계좌 총평가에는 다른 통화/시장 자산이 포함될 수 있습니다.
            # 체결된 주식과 아직 정산되지 않은 매수대금을 중복으로 합산하지 않습니다.
            return {
                **{key: snapshot.get(key) for key in (
                    "kind", "title", "broker", "source", "env", "account", "configured", "as_of", "setup_message",
                )},
                "currency": "KRW",
                "status": ("ok" if holdings is not None and cash is not None else "partial") if configured else "unconfigured",
                "totals": _overview_totals(holdings, cash, totals.get("purchase_value"), totals.get("pnl")) if configured else None,
                "cash_label": "D+2 정산예수금" if "cash_d2" in totals else "원화 예수금",
                "cash_note": "정산예수금과 주문가능금액은 다를 수 있습니다.",
                "holding_count": len(snapshot.get("holdings", [])) if configured else None,
                "notes": snapshot.get("notes", []),
            }
        except Exception:
            # 외부 예외에는 원문 계좌번호와 URL이 포함될 수 있습니다.
            return _overview_error(kind, ACCOUNT_TITLES[kind], "KRW")

    def overview(self, *, include_profiles: bool = False) -> dict:
        """계좌별 읽기 전용 잔고와 환산 총액을 조회합니다."""
        self._require_active_scope()
        visible = set(AccountProvider.connection_kinds) if self.scope_profile else set(self.visible_base_kinds())
        accounts = []
        exchange_rate = None
        if "us" in visible:
            us = self._overview_us()
            exchange_rate = us.pop('exchange_rate', None)
            accounts.append(us)
        for kind in ACCOUNT_TITLES:
            if kind in visible:
                accounts.append(self._overview_kr(kind))

        # The home reads each independent account. Daily records still use only the base
        # rows (or a single scoped app) because their schema is keyed by account kind.
        profile_accounts = []
        if include_profiles and self.account_dispatch is not None:
            profile_accounts, profile_rate = self.account_dispatch.overview_accounts()
            exchange_rate = exchange_rate or profile_rate
        all_accounts = accounts + profile_accounts

        currencies = []
        for currency in ("USD", "KRW"):
            group = [account for account in all_accounts if account["currency"] == currency]
            available = [account for account in group if account["status"] in ("ok", "partial")]
            sums = {}
            for field_name in ("holdings_value", "cash"):
                amounts = [_overview_number(account["totals"].get(field_name)) for account in available]
                known = [amount for amount in amounts if amount is not None]
                sums[field_name] = sum(known, Decimal(0)) if known else None
            currencies.append({
                "currency": currency,
                **_overview_totals(sums["holdings_value"], sums["cash"]),
                "partial": any(account["status"] != "ok" for account in group),
                "available_count": len(available), "expected_count": len(group),
            })
        combined_total = None
        usd_total, krw_total = (_overview_number(item['total_value']) for item in currencies)
        configured_currencies = {account["currency"] for account in all_accounts if account["configured"]}
        # A currency with only drafts has no connected assets. A connected account whose
        # balance is unavailable is unknown and must not be treated as zero.
        if usd_total is not None or krw_total is not None:
            partial = any(item['partial'] for item in currencies)
            usd = Decimal(0) if "USD" not in configured_currencies else usd_total
            krw = Decimal(0) if "KRW" not in configured_currencies else krw_total
            if exchange_rate and usd is not None and krw is not None:
                rate = Decimal(exchange_rate['krw_per_usd'])
                combined_total = {'KRW': str(usd * rate + krw), 'USD': str(usd + krw / rate), 'partial': partial}
            elif configured_currencies == {"KRW"} and krw_total is not None:
                combined_total = {'KRW': str(krw_total), 'USD': None, 'partial': partial}
            elif configured_currencies == {"USD"} and usd_total is not None:
                combined_total = {'KRW': None, 'USD': str(usd_total), 'partial': partial}
        result = {
            "as_of": datetime.now(timezone.utc).isoformat(), "accounts": accounts,
            "profile_accounts": profile_accounts,
            "currency_totals": currencies,
            "exchange_rate": exchange_rate, "combined_total": combined_total,
            # 미국·국내가 같은 일반계좌일 수 있으므로 물리적 계좌 수가 아닌 조회 영역 수입니다.
            "summary": {
                "available_count": sum(account["status"] in ("ok", "partial") for account in all_accounts),
                "configured_count": sum(bool(account["configured"]) for account in all_accounts),
                "error_count": sum(account["status"] == "error" for account in all_accounts),
                "unconfigured_count": sum(account["status"] == "unconfigured" for account in all_accounts),
            },
        }

        self._latest_overview = result
        return result

    def execution_history(self, kind, *, refresh=False):
        self._require_active_scope()
        self._require_available_account(kind)
        if self.kr_orders.demo and kind in kr_orders.KINDS:
            broker = self.kr_orders.client(kind)
            entries = broker.executions()
            orders = trade_history.confirmed_orders(entries, broker.open_orders(), [], kind=kind,
                                                     account=broker.creds.masked_account, env="demo",
                                                     identity=kr_orders.identity(broker))
            return {"env": "demo", "entries": entries, "status": "ok", "open_status": "ok",
                    "orders": [{**order, "channel": "데모 주문"} for order in orders]}
        cached = self._fill_cache.get(kind)
        if not refresh and cached and self.clock() - cached[0] < 60:
            return cached[1]
        client = broker = None
        try:
            if kind == "us":
                broker = self.broker_factory(Settings())
                client = getattr(broker, "client", None)
            elif self.account_provider is not None:
                client = self.account_provider.execution_client(kind)
            if client is None:
                result = {"entries": [], "status": "unavailable", "message": "이 계좌는 체결 조회가 연결되지 않았습니다."}
            else:
                result = self.fill_store.sync(client, kind)
        except ConfigError:
            result = {"entries": [], "status": "unconfigured", "message": "계좌 연결 설정을 확인해 주세요. 아직 체결 내역을 조회하지 않았습니다."}
        except Exception as exc:
            saved = {"entries": [], "as_of": None}
            if client is not None:
                try:
                    saved = self.fill_store.load(kind, client.creds)
                except (OSError, ValueError):
                    pass
            code = getattr(exc, "msg_cd", "")
            message = "한투 체결 내역을 조회하지 못했습니다."
            if isinstance(exc, ValueError) and "pagination" in str(exc):
                message = "한투 연속조회 응답이 반복돼 체결 내역을 확인하지 못했습니다."
            message += " 마지막 저장 기록만 표시합니다." if saved["entries"] else " 거래가 없다는 뜻은 아닙니다."
            result = {**saved, "status": "error", "message": message + (f" ({code})" if code else "")}
        if client is not None:
            result.update(self._confirmed_order_history(kind, client, broker, result['entries']))
        self._fill_cache[kind] = (self.clock(), result)
        return result

    def _with_execution_fills(self, kind, result):
        """오늘 실행한 주문에 한투 체결 수량을 붙입니다. 접수만으로 체결을 추정하지 않습니다."""
        execution = result.get("execution")
        if (execution or {}).get("fills_status") == "ok":  # 데모는 모의 체결을 이미 표시합니다.
            return result
        records = (execution or {}).get("records") or []
        today = datetime.now(kr_orders.KST).date().isoformat()
        if not records or not all(r.get("at", "").startswith(today) and r.get("order_no") for r in records):
            return result
        fills = self.execution_history(kind)
        if fills.get("status") not in (None, "ok"):
            execution["fills_status"] = "unavailable"
            return result
        amended = {}
        for sale in ((execution.get("deferred") or {}).get("sales") or []):
            amended[sale["order_no"].lstrip("0")] = [n.lstrip("0") for n in sale.get("amended_order_nos", [])]
        filled = {}
        for entry in fills.get("entries", []):
            if entry.get("date") == today:
                key = (entry["side"], entry["symbol"], str(entry["order_no"]).lstrip("0"))
                filled[key] = filled.get(key, Decimal(0)) + Decimal(str(entry["filled_qty"]))
        for record in records:
            number = record["order_no"].lstrip("0")
            numbers = [number, *amended.get(number, [])] if record["side"] == "sell" else [number]
            total = sum((filled.get((record["side"], record["symbol"], n), Decimal(0)) for n in numbers), Decimal(0))
            record["filled_qty"] = int(min(total, Decimal(record["qty"])))
        execution["fills_status"] = "ok"
        return result

    def _confirmed_order_history(self, kind, client, broker, entries):
        open_orders, attempts = [], []
        open_status = None
        if kind == 'us' or kind in kr_orders.KINDS:
            try:
                open_orders = ([order_json(row) for row in broker.open_orders()] if kind == 'us'
                               else self.kr_orders.broker_factory(client).open_orders())
                open_status = 'ok'
            except (KISError, ConfigError, ValueError, requests.RequestException):
                open_status = 'error'
        if entries or open_orders:
            if kind == 'us':
                attempts = [row for row in trade_history.read(self.log_dir, for_matching=True)['entries'] if row['kind'] == kind]
            elif kind in kr_orders.KINDS:
                try:
                    attempts = [row for row in self.kr_orders.load() if row['kind'] == kind]
                except ConfigError:
                    pass
        return {'orders': trade_history.confirmed_orders(entries, open_orders, attempts, kind=kind,
                                                         account=client.creds.masked_account, env=client.creds.env,
                                                         identity=kr_orders.identity(client)),
                'open_status': open_status}

    def history_summary(self) -> dict:
        """저장한 일별 평가액과 기준일 환율로 기간별 변화를 계산합니다."""
        base = {"enabled": self.history is not None,
                "record_time": history_mod.RECORD_AFTER.strftime("%H:%M")}
        if self.history is None:
            return {**base, **history_mod.summarize([])}
        try:
            unlinked = self._unlinked_base_kinds()
            records = self.history.load(with_rates="us" not in unlinked)
        except ValueError as exc:
            raise HttpError(500, str(exc), "history") from exc
        if unlinked:
            records = [{**record, "accounts": {kind: account for kind, account in record.get("accounts", {}).items()
                                                if kind not in unlinked}} for record in records]
        return {**base, **history_mod.summarize(records), "accounts": history_mod.account_returns(records, self._latest_overview)}

    def _overview_us(self) -> dict:
        base = {"kind": "us", "title": "한국투자 미국주식", "broker": "한국투자증권", "source": "kis",
                "currency": "USD", "env": None, "account": None, "configured": False, "as_of": None,
                "setup_message": "", "cash_label": "USD 주문가능금액", "cash_note": "원화 환전 포함 금액은 제외합니다.",
                "holding_count": None, "notes": [], "totals": None}
        try:
            try:
                targets, settings = self._targets()
            except (ConfigError, PlanError):
                # 목표 설정이 없어도 잔고 조회 자체는 가능합니다.
                targets, settings = [], Settings()
            # 통합증거금의 원화 환산분을 KRW 예수금과 중복 합산하지 않습니다.
            broker = self.broker_factory(replace(settings, cash_source="usd"))
            base.update(configured=True, env=env_of(broker), account=broker.account_label)
            snapshot = broker.snapshot(cash_reference=targets[0] if targets else None)
            positions = [position for position in snapshot.positions.values() if position.qty > 0]
            prices_known = all(position.price.is_finite() and position.price > 0 for position in positions)
            holdings = sum((position.value for position in positions), Decimal(0)) if prices_known else None
            purchase_known = all(position.avg_price.is_finite() and position.avg_price > 0 for position in positions)
            purchase = sum((position.avg_price * position.qty for position in positions), Decimal(0)) if purchase_known else None
            cash = _overview_number(snapshot.cash)
            pnl = holdings - purchase if holdings is not None and purchase is not None else None
            exchange_rate = None
            try:
                if base['env'] == 'demo':
                    rate = Decimal('1400')
                else:
                    lookup = getattr(broker, 'usd_krw_valuation_rate', None)
                    rate = _overview_number(lookup()) if lookup else None
                if rate is not None and rate > 0:
                    exchange_rate = {'krw_per_usd': str(rate), 'as_of': datetime.now(timezone.utc).isoformat(),
                                     'source': '데모 환율' if base['env'] == 'demo' else '한투 최초고시환율'}
            except (KISError, ConfigError, ValueError, AttributeError, TypeError, requests.RequestException):
                pass  # Native balances are still available when the valuation quote fails.
            return {
                **base, "status": "ok" if holdings is not None and cash is not None else "partial",
                "as_of": datetime.now(timezone.utc).isoformat(), "holding_count": len(positions),
                "totals": _overview_totals(holdings, cash, purchase, pnl),
                "exchange_rate": exchange_rate,
                "cash_label": "USD 예수금" if "USD 예수금" in snapshot.cash_note else base["cash_label"],
                "cash_note": snapshot.cash_note or base["cash_note"],
                "notes": ["미국주식 보유 전체 종목을 포함합니다. 리밸런싱에 사용할 현금 설정은 적용하지 않습니다.",
                          "달러 현금의 조회 기준은 cash_label에 표시하며, 주문가능금액과 예수금은 다를 수 있습니다."],
            }
        except ConfigError:
            return {**base, "configured": False, "status": "unconfigured", "setup_message": "한국투자증권 미국주식 계좌 연결 설정을 확인해 주세요."}
        except Exception:
            return {**base, **_overview_error("us", base["title"], "USD"), "env": base["env"], "account": base["account"]}

    def status(self) -> dict:
        active = self._active()
        latest = next(reversed(self.executions.values()), None)
        out: dict = {
            "login_enabled": self.auth is not None,
            "targets_file": self.targets_path.name,
            "portfolio_name": portfolio_name(self.targets_path),
            "market_note": market_status_note(),
            "env": None,
            "account": None,
            "setup_error": None,
            "targets_error": None,
            "executing": active is not None,
            "active_execution": self._execution_json(active) if active else None,
            "latest_execution": self._execution_json(latest) if latest else None,
        }
        try:
            _, settings = self._targets()
        except (ConfigError, PlanError) as e:
            out["targets_error"] = str(e)
            settings = Settings()
        try:
            broker = self.broker_factory(settings)
            out["env"], out["account"] = env_of(broker), broker.account_label
        except ConfigError as e:
            out["setup_error"] = str(e)
            if self._account_connect_enabled() and self.account_provider.connection_open("us"):
                out["can_connect"] = True
        return out

    def _require_editable(self) -> None:
        if active := self._active():
            raise HttpError(
                409, "이전 실행 기록을 확인하고 실행을 종료한 뒤 다시 계산하세요.", "busy",
                exec_id=active.id, state=active.state, execution=self._execution_json(active),
            )

    def get_preferences(self) -> dict:
        targets, _ = self._targets()
        allow_empty = self.scope_profile is not None
        default = preferences.defaults(targets, allow_empty=allow_empty).to_json()
        try:
            chosen, saved = preferences.load(self.targets_path, targets, allow_empty=allow_empty)
        except preferences.PreferencesError as exc:
            raise HttpError(400, str(exc), "preferences", defaults=default) from exc
        return {**chosen.to_json(), "defaults": default, "saved": saved}

    def save_preferences(self, data: dict) -> dict:
        self._require_editable()
        self.latest = None
        targets, _ = self._targets()
        allow_empty = self.scope_profile is not None
        chosen = preferences.resolve(self.targets_path, targets, data, allow_empty=allow_empty)
        preferences.save(self.targets_path, chosen)
        return {**chosen.to_json(), "defaults": preferences.defaults(targets, allow_empty=allow_empty).to_json(), "saved": True}

    def _scoped_us_balance(self) -> dict:
        _, settings = self._targets()
        try:
            snapshot = self.broker_factory(settings).snapshot()
        except KISError as exc:
            if exc.invalid_app_credentials:
                raise self._balance_credentials_error() from exc
            raise
        except requests.RequestException as exc:
            raise HttpError(502, "계좌 잔고를 조회하지 못했습니다. 연결 상태를 확인하고 다시 조회하세요.", "account_connection") from exc
        holdings = sum((position.value for position in snapshot.positions.values()), Decimal(0))
        return {"cash": str(snapshot.cash), "holdings_value": str(holdings),
                "total_value": str(holdings + snapshot.cash), "holding_count": len(snapshot.positions)}

    def create_plan(self, *, no_sell: bool, overrides: dict | None = None) -> dict:
        self._require_editable()
        self.latest = None
        targets, settings = self._targets()
        chosen = preferences.resolve(self.targets_path, targets, overrides or {}, allow_empty=self.scope_profile is not None)
        settings = chosen.apply_settings(settings)
        broker = self.broker_factory(settings)
        try:
            # make_plan은 시세 오류를 자체 처리하므로 KISError는 잔고 조회 단계에서 전달됩니다.
            plan = make_plan(broker, chosen.apply(targets), settings, allow_sell=not no_sell,
                             cash_usage=chosen.cash_usage, buy_limit=chosen.buy_limit, price_mode=chosen.price_mode or "offset")
        except KISError as exc:
            if exc.invalid_app_credentials:
                raise self._balance_credentials_error() from exc
            raise
        rec = PlanRecord(secrets.token_hex(8), plan, settings, broker, self.clock(), not no_sell, chosen.to_json())
        blocking = blocking_orders(broker, plan) if plan.has_trades and not plan.simulation else []
        self.latest = rec
        return {
            **plan_json(rec),
            "env": env_of(broker),
            "account": broker.account_label,
            "market_note": market_status_note(),
            "blocking_orders": [order_json(o) for o in blocking],
        }

    def orders(self) -> dict:
        _, settings = self._targets()
        broker = self.broker_factory(settings)
        return {"orders": [order_json(o) for o in broker.open_orders()],
                "account": broker.account_label,
                "management_enabled": env_of(broker) != "demo" and hasattr(broker, "change_order")}

    def _order_change_context(self, kind):
        if kind == "us":
            _, settings = self._targets()
            broker = self.broker_factory(settings)
            if env_of(broker) != "demo" and hasattr(broker, "change_order"):
                return broker, self._us_broker_key(broker)
        else:
            client = self.kr_orders.client(kind)
            if client.creds.is_real:
                return self.kr_orders.broker_factory(client), kr_orders.identity(client)
        raise ConfigError("이 계좌에서 미체결 주문을 정정·취소할 수 없습니다.")

    @staticmethod
    def _same_order(numbers, order_no):
        return order_no.lstrip("0") in {str(number).lstrip("0") for number in numbers}

    def _waiting_us_sale(self, identity, target):
        active = self._active()
        if (active and active.state == "awaiting_buys" and self._us_broker_key(active.record.broker) == identity
                and self._same_order(active.sell_order_nos, target.order_no)):
            return active
        return None

    def _waiting_kr_sales(self, identity, target):
        for job in self.kr_orders.queued():
            if job["identity"] != identity or job["state"] != "waiting":
                continue
            for sale in job["sales"]:
                if sale["symbol"] == target.symbol and self._same_order(
                        [sale["order_no"], *sale.get("amended_order_nos", [])], target.order_no):
                    yield job, sale

    def _guard_order_change(self, kind, identity, target, action):
        if target.side != "sell" or action != "cancel":
            # 가격·시장가 정정은 자동 매수가 새 주문번호를 따라가므로 막지 않습니다.
            return
        waiting = (self._waiting_us_sale(identity, target) if kind == "us"
                   else next(self._waiting_kr_sales(identity, target), None))
        if waiting:
            raise ConfigError("이 매도를 기다리는 자동 매수가 있습니다. 취소하려면 사이트에서 자동 매수 대기를 먼저 취소하세요. "
                              "가격 정정과 시장가 정정은 바로 할 수 있습니다.")

    def _link_amended_sale(self, kind, identity, target, receipt):
        if target.side != "sell":
            return
        if kind == "us":
            active = self._waiting_us_sale(identity, target)
            if active:
                active.sell_order_nos.add(receipt)
                active.log.setdefault("amended_sell_order_nos", []).append(receipt)
                self._save(active)
            return
        for job, sale in list(self._waiting_kr_sales(identity, target)):
            sale.setdefault("amended_order_nos", []).append(receipt)
            self.kr_orders.save(job, queue=True)

    def _active(self) -> Execution | None:
        return next((e for e in self.executions.values() if e.state != "done"), None)

    def _execution(self, exec_id: str) -> Execution:
        ex = self.executions.get(exec_id)
        if ex is None:
            raise HttpError(404, "주문 기록을 찾을 수 없습니다.", "not_found")
        return ex

    def execution_fills(self, exec_id: str) -> dict:
        """미국주식 실행의 매수 체결 수량. 접수만으로 체결을 추정하지 않습니다."""
        ex = self._execution(exec_id)
        buys = [r for r in ex.results if r.ok and r.order_no and r.side is Side.BUY]
        if not buys:
            return {"status": "ok", "fills": {}}
        history = self.execution_history("us")
        if history.get("status") not in (None, "ok"):
            return {"status": "unavailable", "fills": {}}
        started = datetime.fromisoformat(ex.log["started_at"]).date()
        # 한국 시간 밤의 미국 주문은 미국 날짜로 기록될 수 있어 전후 하루를 봅니다. 주문번호는 날마다 다시 쓰입니다.
        days = {(started + timedelta(days=d)).isoformat() for d in (-1, 0, 1)}
        numbers = {r.order_no.lstrip("0") for r in buys}
        filled: dict[str, Decimal] = {}
        for entry in history.get("entries", []):
            number = str(entry.get("order_no", "")).lstrip("0")
            if entry.get("side") == "buy" and number in numbers and entry.get("date") in days:
                filled[number] = filled.get(number, Decimal(0)) + Decimal(str(entry["filled_qty"]))
        return {"status": "ok", "fills": {r.order_no: int(min(filled.get(r.order_no.lstrip("0"), Decimal(0)), r.qty))
                                          for r in buys}}

    def _save(self, ex: Execution) -> str:
        ex.log["state"] = ex.state
        write_log(ex.path, ex.log, ex.results)
        return str(ex.path)

    def _execution_json(self, ex: Execution, pending: list[OpenOrder] | None = None) -> dict:
        if ex.state == "awaiting_buys":
            wait = bool(ex.sell_order_nos) if pending is None else bool(pending)
            nxt = "wait" if wait else "buys"
        elif ex.state in ("error", "interrupted"):
            nxt = "finish"
        else:
            nxt = ex.state  # running / done
        return {
            "exec_id": ex.id,
            "state": ex.state,
            "plan_id": ex.record.id,
            "env": env_of(ex.record.broker),
            "account": ex.record.broker.account_label,
            "results": [result_json(r) for r in ex.results],
            "next": nxt,
            "plan": plan_json(ex.record),
            "log_path": str(ex.path),
            "error": ex.log.get("error"),
            "pending_order": ex.log.get("pending_order"),
            "phase": ex.log.get("phase"),
            "failure_phase": ex.log.get("failure_phase"),
            "failure_kind": ex.log.get("failure_kind"),
            "auto_buy": ex.log.get("auto_buy", False),
            "auto_status": ex.log.get("auto_status"),
            "auto_sell_filled": ex.log.get("auto_sell_filled", False),
            "auto_cash": ex.log.get("auto_cash"),
            "auto_one_batch": ex.log.get("auto_one_batch", False),
            "excluded_buys": excluded_buys_json(ex.record.plan, ex.log.get("selected_buys")),
            "auto_remaining": [
                {"symbol": row.symbol, "qty": row.trade_qty, "limit_price": num(row.limit_price)}
                for row in self._us_remaining_buys(ex)
            ] if ex.log.get("auto_buy") else [],
            "auto_check_error": ex.log.get("auto_check_error", False),
            "can_reuse_sale_proceeds": self.can_reuse_sale_proceeds(ex),
        }

    def _failed_execution(self, ex: Execution, exc: BaseException) -> HttpError:
        ex.state = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        ex.log["error"] = {"type": type(exc).__name__, "message": str(exc)}
        ex.log["failure_phase"] = ex.log.get("phase")
        if "pending_order" in ex.log:
            rejected = ex.log["pending_order"].get("status") == "rejected"
            ex.log["pending_order"]["status"] = "rejected" if rejected else "unknown"
            ex.log["failure_kind"] = "rejected" if rejected else "unknown"
        else:
            ex.log["failure_kind"] = "processing"
        try:
            self._save(ex)
        except OSError as save_error:
            ex.log["log_error"] = str(save_error)
        if ex.log["failure_kind"] == "rejected":
            accepted = sum(bool(r.ok and r.order_no) for r in ex.results)
            status_text = f"앞서 {accepted}건이 접수됐으니 주문 결과를 확인하세요." if accepted else "이번 실행에서 접수된 주문은 없습니다."
            message = f"증권사에서 주문을 거부해 실행을 중단했습니다. {status_text} 같은 주문은 자동으로 다시 보내지 않습니다. ({exc})"
        else:
            message = (
                "실행을 중단했습니다. 이미 접수된 주문이 있을 수 있으니 결과와 HTS/MTS를 확인하세요. "
                f"같은 주문은 자동으로 다시 보내지 않습니다. ({type(exc).__name__}: {exc})"
            )
        return HttpError(
            502,
            message,
            "execution_error", exec_id=ex.id, state=ex.state, execution=self._execution_json(ex),
        )

    def _place_rows(self, ex: Execution, rows: list[PlanRow]) -> list[OrderResult]:
        batch_results = []
        for row in rows:
            ex.log.setdefault("attempt_times", []).append(datetime.now().astimezone().isoformat())
            ex.log["pending_order"] = {
                "symbol": row.symbol, "side": row.side.value, "qty": abs(row.trade_qty),
                "limit_price": str(row.limit_price), "exchange": row.exchange, "status": "submitting",
            }
            self._save(ex)
            result = place_one(ex.record.broker, row)
            ex.results.append(result)
            batch_results.append(result)
            if result.ok and result.order_no:
                ex.log.pop("pending_order", None)
                if result.side is Side.SELL:
                    ex.sell_order_nos.add(result.order_no)
            else:
                # 접수 거부와 통신 결과 불확실성을 모두 중단 처리합니다. 후속 주문도 보내지 않습니다.
                known_rejection = not result.ok and not result.order_no and result.message.startswith("[APBK1664]")
                ex.log["pending_order"]["status"] = "rejected" if known_rejection else "unconfirmed"
            self._save(ex)
            if not result.ok or not result.order_no:
                raise RuntimeError(result.message or "주문번호를 확인하지 못했습니다.")
        return batch_results

    def start_execution(self, plan_id: str, confirm: str, *, auto_buy: bool = False, reuse_sale_proceeds: bool = False) -> dict:
        if confirm.strip().lower() != "yes":
            raise HttpError(400, "확인 문구로 yes 를 입력해야 주문합니다.", "confirm")
        if active := self._active():
            raise HttpError(
                409, "이미 진행 중이거나 확인이 필요한 주문이 있습니다.", "busy",
                exec_id=active.id, state=active.state, execution=self._execution_json(active),
            )
        rec = self.latest
        if rec is None or not hmac.compare_digest(rec.id, plan_id):
            raise HttpError(409, "화면의 계획이 최신이 아닙니다. 다시 계산한 뒤 확인하세요.", "stale_plan")
        if self.clock() - rec.created > PLAN_TTL:
            raise HttpError(409, f"계산한 지 {PLAN_TTL / 60:.0f}분이 지났습니다. 시세가 바뀌었을 수 있으니 다시 계산하세요.", "stale_plan")
        plan = rec.plan
        if plan.simulation:
            raise HttpError(400, "가상 입금 비교는 주문할 수 없습니다. 실제 현금으로 다시 비교하세요.", "simulation")
        if not plan.has_trades:
            raise HttpError(400, "거래할 내용이 없습니다.", "no_trades")
        existing = blocking_orders(rec.broker, plan)
        if existing:
            raise HttpError(
                409,
                "리밸런싱 대상 종목에 미체결 주문이 있어서 중단했습니다. HTS/MTS 에서 정리한 뒤 다시 계산하세요.",
                "open_orders",
                orders=[order_json(o) for o in existing],
            )

        auto_buy = (auto_buy or plan.sale_proceeds_only) and env_of(rec.broker) != 'demo' and bool(plan.sells and plan.buys)
        reuse_sale_proceeds = (reuse_sale_proceeds or plan.sale_proceeds_only) and rec.settings.cash_source == 'usd'
        reserve = plan.reserved_cash
        if auto_buy:
            if market_status_note():
                raise HttpError(409, '자동 매수가 포함된 주문은 미국 정규장에 시작하세요.', 'market_closed')
            try:
                balances = self._us_buying_balances(rec.broker, plan.buys, reuse_sale_proceeds)
            except (KISError, requests.RequestException) as exc:
                raise HttpError(409, '매도 전 주문가능금액을 확인하지 못했습니다. 다시 시도해 주세요.', 'buying_power') from exc
            if any(not balance.is_finite() or balance < 0 for balance in balances):
                raise HttpError(409, '매도 전 주문가능금액을 확인하지 못했습니다.', 'buying_power')
            if plan.sale_proceeds_only and reuse_sale_proceeds:
                reserve = max(reserve, max(balances))
        self.latest = None  # 같은 계획으로 두 번 주문하지 않도록
        ex = Execution(
            id=secrets.token_hex(8),
            record=rec,
            state="running",
            sell_order_nos=set(),
            results=[],
            log=new_log(plan, interface="web", kind="us", account=rec.broker.account_label, env=env_of(rec.broker),
                        broker_key=self._us_broker_key(rec.broker), preferences=rec.preferences),
            path=log_path(self.log_dir),
        )
        if auto_buy:
            ex.log.update(auto_buy=True, auto_day=datetime.now(NY).date().isoformat(), exec_id=ex.id,
                          auto_one_batch=True, auto_cash_before_sales=str(min(balances)),
                          plan_id=rec.id,
                          auto_plan=json.loads(json.dumps(asdict(plan), default=str)),
                          auto_settings=json.loads(json.dumps(asdict(rec.settings), default=str)),
                          allow_sell=rec.allow_sell,
                          reuse_sale_proceeds=reuse_sale_proceeds)
            if plan.sale_proceeds_only:
                ex.log['auto_cash_reserve'] = str(reserve)
        self.executions[ex.id] = ex

        try:
            ex.log["phase"] = "sells"
            self._save(ex)  # 기록을 만들 수 없으면 첫 주문 전에 중단합니다.
            sell_results = self._place_rows(ex, plan.sells)
            ex.state = "awaiting_buys" if plan.buys else "done"
            if auto_buy:
                ex.log['auto_status'] = '매도 전량 체결 대기 중'
            self._save(ex)
        except (Exception, KeyboardInterrupt) as exc:
            raise self._failed_execution(ex, exc) from exc
        metadata = self._execution_json(ex)
        return {
            **metadata,
            "results": [result_json(r) for r in sell_results],
            "buy_count": len(plan.buys),
            "execution": metadata,
        }

    def execution_status(self, exec_id: str) -> dict:
        ex = self._execution(exec_id)
        if ex.log.get("auto_buy"):
            return {**self._execution_json(ex), "pending": []}
        try:
            if ex.state == "awaiting_buys":
                ex.log["phase"] = "wait"
            pending = pending_among(ex.record.broker, ex.sell_order_nos) if ex.state == "awaiting_buys" else []
        except (Exception, KeyboardInterrupt) as exc:
            raise self._failed_execution(ex, exc) from exc
        return {**self._execution_json(ex, pending), "pending": [order_json(o) for o in pending]}

    def place_buys(self, exec_id: str, *, proceed_unfilled: bool) -> dict:
        ex = self._execution(exec_id)
        if ex.state != "awaiting_buys":
            raise HttpError(
                409, "이미 실행했거나 중단된 매수 단계입니다. 같은 주문을 다시 보낼 수 없습니다.", "done",
                exec_id=ex.id, state=ex.state, execution=self._execution_json(ex),
            )
        if ex.log.get('auto_buy'):
            raise HttpError(409, '서버가 매도 체결과 주문가능금액을 확인하고 있습니다.', 'auto_buy',
                            execution=self._execution_json(ex))
        rec = ex.record
        try:
            ex.log["phase"] = "wait"
            pending = pending_among(rec.broker, ex.sell_order_nos)
        except (Exception, KeyboardInterrupt) as exc:
            raise self._failed_execution(ex, exc) from exc
        if pending and not proceed_unfilled:
            raise HttpError(
                409, f"매도 {len(pending)}건이 아직 체결되지 않았습니다.", "unfilled",
                pending=[order_json(o) for o in pending], exec_id=ex.id, state=ex.state,
                execution=self._execution_json(ex, pending),
            )
        # 현금 재조회나 일부 매수 후 실패하더라도 이 단계를 재전송하지 못하도록 먼저 잠급니다.
        ex.state = "running"
        try:
            ex.log["phase"] = "buys"
            if pending:
                ex.log["buys_with_unfilled_sells"] = [o.order_no for o in pending]
            self._save(ex)
            buys, cash, changes = refit_buys(rec.broker, rec.plan, rec.settings)
            ex.log['selected_buys'] = {row.symbol: row.trade_qty for row in buys}
            buy_results = self._place_rows(ex, buys)
            ex.state = "done"
            self._save(ex)
        except (Exception, KeyboardInterrupt) as exc:
            raise self._failed_execution(ex, exc) from exc
        metadata = self._execution_json(ex)
        return {
            **metadata,
            "cash": num(cash),
            "changes": [{"symbol": c.symbol, "before": c.before, "after": c.after} for c in changes],
            "results": [result_json(r) for r in buy_results],
            "execution": metadata,
        }

    @staticmethod
    def _us_broker_key(broker):
        client = getattr(broker, 'client', None)
        if getattr(client, 'creds', None) is None:
            return f'{env_of(broker)}:{broker.account_label}'
        return kr_orders.identity(client)

    def restore_auto_execution(self):
        """Restore only orders explicitly authorised for automatic follow-up."""
        if not self._scope_active() or "us" in self._unlinked_base_kinds():
            return
        for path in sorted(self.log_dir.glob('rebalance-*.json'), reverse=True):
            try:
                log = json.loads(path.read_text())
                if not log.get('auto_buy') or log.get('interface') != 'web':
                    continue
                options = log['auto_settings']
                settings = Settings(**{k: Decimal(v) if isinstance(getattr(Settings(), k), Decimal) else v
                                       for k, v in options.items()})
                broker = self.broker_factory(settings)
                if self._us_broker_key(broker) != log['broker_key']:
                    continue
                raw = log['auto_plan']
                if raw.get('simulation'):
                    continue
                rows = [PlanRow(**{k: Decimal(v) if v is not None and k in (
                    'price', 'target_weight', 'current_weight', 'limit_price') else v for k, v in row.items()})
                        for row in raw['rows']]
                plan = Plan(rows=rows, **{k: Decimal(raw[k]) for k in (
                    'total_value', 'cash', 'cash_target_weight', 'est_cash_after', 'reserved_cash')},
                    buy_limit=Decimal(raw['buy_limit']) if raw.get('buy_limit') is not None else None,
                    sale_proceeds_only=bool(raw.get('sale_proceeds_only')),
                    price_mode=raw.get('price_mode', 'offset'),
                    excluded_buys=raw.get('excluded_buys', {}),
                    warnings=raw['warnings'], cash_note=raw['cash_note'],
                    account_cash=Decimal(raw['account_cash']) if raw['account_cash'] is not None else None,
                    ignored=[Position(**{**r, 'avg_price': Decimal(r['avg_price']), 'price': Decimal(r['price'])})
                             for r in raw['ignored']])
                record = PlanRecord(log['plan_id'], plan, settings, broker, self.clock(), log['allow_sell'], log['preferences'])
                results = [OrderResult(**{**r, 'side': Side(r['side']), 'limit_price': Decimal(r['limit_price'])})
                           for r in log['results']]
                ex = Execution(log['exec_id'], record, log['state'],
                               {r.order_no for r in results if r.side is Side.SELL and r.ok}
                               | set(log.get('amended_sell_order_nos', [])), results, log, path)
                self.executions[ex.id] = ex
                if ex.state == 'running' or (ex.state == 'awaiting_buys' and log.get('pending_order')):
                    self._failed_execution(ex, KeyboardInterrupt('서버 재시작 전 접수 여부를 확인하세요.'))
                return
            except (OSError, ValueError, KeyError, TypeError, ConfigError):
                # Incomplete journals cannot authorize submission.
                continue

    @staticmethod
    def _submitted_us_buys(ex: Execution) -> Counter[str]:
        submitted: Counter[str] = Counter()
        for result in ex.results:
            if result.side is Side.BUY and result.ok and result.order_no:
                submitted[result.symbol] += result.qty
        return submitted

    def _us_remaining_buys(self, ex: Execution) -> list[PlanRow]:
        submitted = self._submitted_us_buys(ex)
        selected = ex.log.get('selected_buys')
        remaining = []
        for row in ex.record.plan.buys:
            target = row.trade_qty if selected is None else min(row.trade_qty, selected.get(row.symbol, 0))
            if target > submitted[row.symbol]:
                remaining.append(replace(row, qty=row.qty + submitted[row.symbol], trade_qty=target - submitted[row.symbol]))
        return remaining

    @staticmethod
    def _us_buying_balances(broker, rows: list[PlanRow], reuse_sale_proceeds: bool) -> list[Decimal]:
        if reuse_sale_proceeds:
            return [broker.overseas_buying_power_usd(row.symbol, row.exchange, row.limit_price) for row in rows]
        first = rows[0]
        return [broker.snapshot(cash_reference=Target(first.symbol, first.target_weight, exchange=first.exchange)).cash]

    def _complete_us_auto_buy(self, ex: Execution):
        ex.state = 'done'
        if self._submitted_us_buys(ex):
            ex.log['auto_status'] = '자동 매수 접수 완료 · 체결은 거래 이력에서 확인하세요.'
        else:
            ex.log['auto_status'] = '주문가능금액이 1주 매수 비용에 미달해 종료했습니다.'
        self._save(ex)

    def process_us_auto_buy(self, now=None):
        if not self._scope_active() or "us" in self._unlinked_base_kinds():
            return
        ex = self._active()
        if not ex or ex.state != 'awaiting_buys' or not ex.log.get('auto_buy'):
            return
        remaining = self._us_remaining_buys(ex)
        if not remaining:
            self._complete_us_auto_buy(ex)
            return
        now = (now or datetime.now(NY)).astimezone(NY)
        if now.date().isoformat() != ex.log['auto_day'] or now.hour >= 16:
            ex.log['auto_status'] = '미국 정규장 마감으로 자동 매수 대기를 종료했습니다.'
            self.finish_execution(ex.id)
            return
        if market_status_note(now):
            return
        rec = ex.record
        broker = self.broker_factory(rec.settings)
        if self._us_broker_key(broker) != ex.log['broker_key']:
            ex.log['auto_status'] = '계좌 설정이 바뀌어 자동 매수 대기를 종료했습니다.'
            self.finish_execution(ex.id)
            return
        ex.log['auto_cash'] = None
        ex.log['auto_sell_filled'] = self._us_sales_filled(ex, now.date())
        ex.log['auto_check_error'] = False
        if not ex.log['auto_sell_filled']:
            ex.log['auto_status'] = '매도 전량 체결 대기 중'
            return
        submitted = {(r.symbol, r.order_no.lstrip('0')) for r in ex.results
                     if r.side is Side.BUY and r.ok and r.order_no}
        if any(o.side is not Side.BUY or (o.symbol, o.order_no.lstrip('0')) not in submitted
               for o in blocking_orders(broker, rec.plan)):
            ex.log['auto_status'] = '리밸런싱 종목의 미체결 주문 정리 대기 중'
            return
        balances = self._us_buying_balances(broker, remaining, ex.log.get('reuse_sale_proceeds', False))
        if any(not balance.is_finite() or balance < 0 for balance in balances):
            ex.log['auto_check_error'] = True
            return
        cash = min(balances)
        reserve = Decimal(ex.log.get('auto_cash_reserve', rec.plan.reserved_cash))
        spendable = max(Decimal(0), cash - reserve)
        available = max(Decimal(0), spendable - rec.settings.cash_buffer_usd)
        fee = 1 + rec.settings.fee_rate
        if rec.plan.buy_limit is not None:
            accepted_cost = sum(r.qty * r.limit_price * fee for r in ex.results
                                if r.side is Side.BUY and r.ok and r.order_no)
            available = min(available, max(Decimal(0), rec.plan.buy_limit - accepted_cost))
            spendable = available + rec.settings.cash_buffer_usd
        required = sum(row.trade_amount for row in remaining) * fee
        ex.log['auto_cash'] = {'available': str(available), 'required': str(required),
                               'shortfall': str(max(Decimal(0), required - available))}
        ex.log['auto_status'] = '남은 매수 주문가능금액 대기 중'
        one_batch = ex.log.get('auto_one_batch')
        if one_batch and 'selected_buys' not in ex.log and cash <= Decimal(ex.log['auto_cash_before_sales']):
            ex.log['auto_status'] = '매도대금이 주문가능금액에 반영되기를 기다립니다.'
            return
        if not one_batch and available < min(row.limit_price * fee for row in remaining):
            return
        batch = fit_partial_buys(remaining, spendable, rec.plan.total_value, rec.settings)
        if market_status_note():
            return
        ex.log['phase'] = 'buys'
        ex.log['auto_cash'] = None
        try:
            if one_batch:
                # 확정한 수량 안에서만 재개하도록 주문 전에 기록합니다.
                selected = self._submitted_us_buys(ex)
                selected.update({row.symbol: row.trade_qty for row in batch})
                ex.log['selected_buys'] = dict(selected)
                self._save(ex)
            self._place_rows(ex, batch)
            if not self._us_remaining_buys(ex):
                self._complete_us_auto_buy(ex)
        except (Exception, KeyboardInterrupt) as exc:
            self._failed_execution(ex, exc)
        finally:
            self._fill_cache.pop('us', None)

    @staticmethod
    def _us_sales_filled(ex, day):
        client = getattr(ex.record.broker, 'client', None)
        sales = [r for r in ex.results if r.side is Side.SELL and r.ok and r.order_no]
        if client is None or not sales or len(sales) != len(ex.record.plan.sells):
            return False
        entries, _, _ = fills.fetch(client, 'us', today=day, start=day)
        for sale in sales:
            matches = [r for r in entries if r['date'] == day.isoformat() and r['side'] == 'sell'
                       and r['symbol'] == sale.symbol and r['order_no'].lstrip('0') == sale.order_no.lstrip('0')]
            if len(matches) != 1 or Decimal(matches[0]['filled_qty']) < sale.qty:
                return False
        return True

    @staticmethod
    def can_reuse_sale_proceeds(ex, now=None):
        now = (now or datetime.now(NY)).astimezone(NY)
        cash = ex.log.get('auto_cash') or {}
        return bool(ex.state == 'awaiting_buys' and ex.log.get('auto_buy')
                    and not ex.log.get('reuse_sale_proceeds') and ex.record.settings.cash_source == 'usd'
                    and ex.log.get('auto_sell_filled') and not ex.log.get('auto_check_error')
                    and Decimal(cash.get('shortfall', '0')) > 0
                    and ex.log.get('auto_day') == now.date().isoformat() and not market_status_note(now)
                    and not ex.log.get('pending_order'))

    def enable_auto_sale_proceeds(self, exec_id, confirm):
        ex = self._execution(exec_id)
        if confirm is not True:
            raise HttpError(400, '변경된 자금 기준을 확인해 주세요.', 'confirm')
        if not self.can_reuse_sale_proceeds(ex):
            raise HttpError(409, '자금 기준을 바꿀 수 있는 매수 대기 주문이 없습니다.', 'invalid_auto_state',
                            execution=self._execution_json(ex))
        broker = self.broker_factory(ex.record.settings)
        if self._us_broker_key(broker) != ex.log['broker_key']:
            raise HttpError(409, '계좌 설정이 바뀌었습니다. 주문 상태를 확인해 주세요.', 'account_changed')
        previous_log = ex.log.copy()
        ex.log.update(reuse_sale_proceeds=True, reuse_confirmed_at=datetime.now(timezone.utc).isoformat(),
                      auto_cash=None, auto_status='매도대금 반영 기준으로 주문가능금액 확인 중')
        try:
            self._save(ex)
        except BaseException:
            ex.log = previous_log
            raise
        return self._execution_json(ex)

    def finish_execution(self, exec_id: str) -> dict:
        ex = self._execution(exec_id)
        if ex.state == "done":
            return self._execution_json(ex)
        if ex.state == "running":
            raise HttpError(409, "주문 요청을 처리 중입니다. 결과를 확인한 뒤 종료하세요.", "busy", exec_id=ex.id)
        ex.log["ended_from"] = ex.state
        ex.state = "done"
        ex.log["buys_skipped"] = True
        if ex.log.get("auto_buy") and ex.log.get("ended_from") == "awaiting_buys" and not ex.log.get("auto_status", "").endswith("종료했습니다."):
            ex.log["auto_status"] = "자동 매수 대기를 취소했습니다. 이미 접수된 주문은 유지됩니다."
        try:
            self._save(ex)
        except (Exception, KeyboardInterrupt) as exc:
            raise self._failed_execution(ex, exc) from exc
        return self._execution_json(ex)


# ---------------------------------------------------------------- 서버


def make_handler(app: WebApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "kis-rebalancer"
        sys_version = ""

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def do_GET(self):  # noqa: N802
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            lengths = self.headers.get_all("Content-Length", [])
            raw_length = lengths[0].strip() if lengths else "0"
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1
                    or len(self.headers.get_all("Host", [])) != 1
                    or len(raw_length) > 10 or not re.fullmatch(r"[0-9]+", raw_length)):
                self.close_connection = True
                resp = WebApp._json(400, {"error": "요청 형식이 올바르지 않습니다."})
            elif int(raw_length) > MAX_BODY:
                self.close_connection = True
                resp = WebApp._json(413, {"error": "요청이 너무 큽니다."})
            else:
                length = int(raw_length)
                try:
                    body = self.rfile.read(length) if length else b""
                    if len(body) != length:
                        self.close_connection = True
                        resp = WebApp._json(400, {"error": "요청 내용이 완전하지 않습니다."})
                    else:
                        resp = app.handle(method, self.path, dict(self.headers.items()), body)
                except (TimeoutError, OSError):
                    self.close_connection = True
                    resp = WebApp._json(408, {"error": "요청 시간이 초과되었습니다."})
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(resp.body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, fmt, *args):  # 요청마다 찍지 않음
            pass

    return Handler


def kis_factory(env_file: str | Path) -> BrokerFactory:
    cache: dict[str, Broker] = {}

    def factory(settings: Settings) -> Broker:
        broker = cache.get("kis")
        credentials = load_credentials(env_file)
        if broker is None or broker.creds != credentials:
            from .kis import KISOverseasBroker

            broker = KISOverseasBroker(credentials, cash_source=settings.cash_source)
            if not credentials.is_real and (sell_tr_id := read_mock_sell_tr_id(env_file)):
                broker.tr["sell"] = sell_tr_id
            cache["kis"] = broker
        broker.cash_source = settings.cash_source  # targets.yaml 을 고치면 바로 반영
        return broker

    return factory


def demo_factory() -> BrokerFactory:
    from .demo import DemoBroker

    broker = DemoBroker()
    return lambda settings: broker


def bind(port: int, tries: int = 10) -> ThreadingHTTPServer:
    last: OSError | None = None
    for p in range(port, port + tries):
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), BaseHTTPRequestHandler)
        except OSError as e:
            last = e
    raise OSError(f"{port}~{port + tries - 1} 포트를 모두 쓸 수 없습니다: {last}")


def serve(*, targets_path: str, env_file: str, demo: bool, port: int, open_browser: bool,
          public_origin: str | None = None, require_password: bool = False) -> int:
    from rich.console import Console

    console = Console()
    try:
        public_origin = validate_public_origin(public_origin)
        auth_path = Path(targets_path).parent / ".web-auth.json"
        auth = PasswordAuth.from_file(auth_path) if require_password or public_origin or auth_path.exists() else None
    except ConfigError as e:
        console.print(f"[red]로그인 설정 오류:[/] {e}")
        return 2
    factory = demo_factory() if demo else kis_factory(env_file)

    def history_rates(start, end):
        from .kis import KISOverseasBroker

        with app._lock:
            if "us" in app._unlinked_base_kinds():
                return {}
            try:
                return KISOverseasBroker(load_credentials(env_file)).usd_krw_daily_rates(start, end)
            except (ConfigError, KISError, requests.RequestException):
                return {}  # 원본 통화 기록은 환율 조회가 실패해도 보여 줍니다.

    # 데모는 예시 추이를 메모리에만 두고 파일에 쓰지 않습니다.
    history_store = (None if demo else history_mod.HistoryStore(Path(targets_path).parent / "history" / "daily.json",
                                                               lookup_rates=history_rates))
    try:
        server = bind(port, tries=1) if public_origin else bind(port)
    except OSError as e:
        console.print(f"[red]오류:[/] {e}")
        return 2
    actual = server.server_address[1]
    app = WebApp(
        targets_path=targets_path,
        broker_factory=factory,
        allowed_hosts={f"127.0.0.1:{actual}", f"localhost:{actual}"},
        auth=auth,
        public_origin=public_origin,
        account_provider=AccountProvider(env_file=env_file, demo=demo),
        history=history_store,
    )
    if demo:
        app.history = history_mod.MemoryHistoryStore(history_mod.demo_records(
            datetime.now(history_mod.KST).date(), closing_accounts=history_mod.entries_from_overview(app.overview()),
        ))
    if auth is not None and not demo:
        from .account_dispatch import AccountDispatch

        app.account_dispatch = AccountDispatch(app)

    def take_daily_snapshot():
        with app._lock:
            overview = app.overview()
            if any(row['kind'] == 'irp' and row['configured'] for row in overview['accounts']):
                # The broker only exposes the current IRP day, so capture it before rollover.
                app.execution_history('irp', refresh=True)
        return overview

    recorder = None if demo else history_mod.DailyRecorder(
        history_store, take_daily_snapshot, log=lambda message: console.print(f"[dim]{message}[/]"))
    stop_deferred = threading.Event()

    def follow_orders(current: WebApp):
        with current._lock:
            if not current._scope_active():
                return
            try:
                current.process_us_auto_buy()
            except Exception:
                active = current._active()
                if active and active.log.get('auto_buy'):
                    active.log['auto_check_error'] = True
                print("미국주식 자동 매수 조회를 완료하지 못했습니다.", file=sys.stderr)
            try:
                current.kr_orders.process_deferred(excluded_kinds=current._unlinked_base_kinds())
            except Exception:
                # Read failures leave the waiting orders intact. No order POST is retried.
                print('자동 매수 상태를 확인하지 못했습니다. 다음 조회에서 다시 확인합니다.', file=sys.stderr)

    def scoped_apps() -> tuple[WebApp, ...]:
        if app.account_dispatch is None:
            return ()
        try:
            return app.account_dispatch.apps()
        except (ConfigError, OSError):
            print("추가 계좌 저장소를 열지 못했습니다. 다음 조회에서 다시 확인합니다.", file=sys.stderr)
            return ()

    def watch_deferred():
        while not stop_deferred.wait(10):
            follow_orders(app)
            for scoped_app in scoped_apps():
                follow_orders(scoped_app)

    def take_scoped_snapshot(scoped_app: WebApp) -> dict:
        with scoped_app._lock:
            data = scoped_app.overview()
            if scoped_app.scope_profile.kind == "irp" and any(
                row["kind"] == "irp" and row["configured"] for row in data["accounts"]
            ):
                scoped_app.execution_history("irp", refresh=True)
            return data

    def watch_scoped_history():
        while not stop_deferred.is_set():
            for scoped_app in scoped_apps():
                if stop_deferred.is_set():
                    return
                try:
                    connection = scoped_app.account_provider.account_connection(scoped_app.scope_profile.kind)
                except ConfigError:
                    print("추가 계좌 연결 정보를 확인하지 못했습니다.", file=sys.stderr)
                    continue
                if connection is not None:
                    history_mod.DailyRecorder(
                        scoped_app.history, lambda: take_scoped_snapshot(scoped_app),
                        log=lambda message: console.print(f"[dim]{message}[/]"),
                    ).check()
            stop_deferred.wait(600)

    if not demo:
        app.restore_auto_execution()
        if app.account_dispatch is not None:
            try:
                app.account_dispatch.restore()
            except (ConfigError, OSError):
                print("추가 계좌 주문 기록을 복구하지 못했습니다.", file=sys.stderr)
            threading.Thread(target=watch_scoped_history, name='account-history', daemon=True).start()
        threading.Thread(target=watch_deferred, name='order-followup', daemon=True).start()
    server.RequestHandlerClass = make_handler(app)
    url = f"http://127.0.0.1:{actual}/"

    console.print(f"리밸런싱 화면: [bold]{url}[/]" + ("  [cyan](데모 계좌, 실제 주문 없음)[/]" if demo else ""))
    if public_origin:
        console.print(f"외부 접속 주소: [bold]{public_origin}[/] (HTTPS 프록시 연결 필요 · 비밀번호 로그인)")
    console.print("[dim]이 창을 닫거나 Ctrl+C 를 누르면 화면도 꺼집니다.[/]")
    if recorder is not None:
        console.print(f"[dim]자산 기록: 매일 {history_mod.RECORD_AFTER:%H:%M}(한국시간) 이후 하루 한 번 history/daily.json에 저장합니다.[/]")
        recorder.start()
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\n화면을 껐습니다.")
    finally:
        stop_deferred.set()
        if recorder is not None:
            recorder.stop()
        server.server_close()
    return 0
