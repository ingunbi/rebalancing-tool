"""Bind an authenticated request to exactly one added account workspace."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode

from . import kr_orders, shared_settings
from .account_profiles import BaseUnlinkedAccounts, Profile, ProfileAccountProvider, ProfileStore, ProtectedProfile
from .config import ConfigError, account_connection_credentials, read_account_credentials
from .domestic import AccountProvider
from .history import HistoryStore
from .kis import KISOverseasBroker, TR

if TYPE_CHECKING:
    from .web import WebApp


def _identity(credentials):
    return credentials.env, credentials.account_no, credentials.product_code


def _scope_broker_factory(provider):
    broker = None

    def factory(settings):
        nonlocal broker
        if provider.profile.kind != "us":
            raise ConfigError("미국주식 계좌가 아닙니다.")
        credentials = provider.credentials()
        if broker is None or broker.creds != credentials:
            broker = KISOverseasBroker(credentials, client=provider.client_factory(credentials))
            # The legacy process-wide mock override belongs to the primary account.
            if not credentials.is_real:
                broker.tr["sell"] = TR["mock"]["sell"]
        broker.cash_source = settings.cash_source
        return broker

    return factory


def _scope_allows(kind: str, method: str, path: str) -> bool:
    if path == "/":
        return method == "GET"
    if path == "/auth/logout":
        return method == "POST"
    if not path.startswith("/api/"):
        return False
    route = tuple(path.removeprefix("/api/").rstrip("/").split("/"))
    if route in {("settings",), ("account-navigation",)}:
        return method in {"GET", "POST"}
    if route in {("account-profile", "delete"), ("account-unlink",)}:
        return method == "POST"
    if route in {("history",), ("trade-history",), ("fills", kind), ("fills", kind, "refresh")}:
        return method == "GET"
    if route == ("accounts", kind, "connection"):
        return method == "GET"
    if route in {("accounts", kind, "connect"), ("accounts", kind, "reconnect")}:
        return method == "POST"
    if (kind == "us" or kind in kr_orders.KINDS) and route[:3] == (kind, "orders", "change"):
        return method == "POST" and len(route) == 4 and route[3] in {"quote", "prepare", "execute"}
    if kind == "us":
        if route in {("status",), ("orders",), ("account-balance",)}:
            return method == "GET"
        if route == ("preferences",):
            return method in {"GET", "POST"}
        if route in {("plan",), ("execute",)}:
            return method == "POST"
        if route[0] == "execute" and len(route) > 1 and route[1]:
            if method == "GET":
                return len(route) == 2 or route[2:] == ("fills",)
            return method == "POST" and route[2:] in {("buys",), ("reuse-sale-proceeds",), ("finish",)}
        return False
    if route == ("accounts", kind):
        return method == "GET"
    if route == (kind, "compare"):
        return method == "POST"
    if kind not in kr_orders.KINDS:
        return False
    if method == "GET":
        return route in {(kind, "orders"), (kind, "orders", "open")}
    return (method == "POST" and route[:2] == (kind, "orders")
            and len(route) == 3 and route[2] in {"prepare", "execute", "acknowledge", "cancel-deferred"})


class AccountDispatch:
    def __init__(self, parent: WebApp, *, store=None, client_factory=None, broker_factory_for=None):
        if parent.auth is None:
            raise ConfigError("추가 계좌는 로그인이 설정된 서버에서 사용할 수 있습니다.")
        self.parent = parent
        self.store = store if store is not None else ProfileStore(parent.targets_path.parent / ".balance-accounts")
        self._base_unlinked = BaseUnlinkedAccounts(parent.targets_path)
        self.client_factory = client_factory
        self.broker_factory_for = broker_factory_for or _scope_broker_factory
        self._cache_lock = threading.Lock()
        self._connections = threading.RLock()
        self._apps: dict[str, WebApp] = {}

    def _app(self, profile):
        from .web import WebApp

        with self._cache_lock:
            if not self.store.active(profile):
                return None
            if profile.id not in self._apps:
                provider = ProfileAccountProvider(
                    profile, client_factory=self.client_factory,
                    identity_guard=lambda credentials: self._guard_identity(credentials, ignore_id=profile.id),
                )
                self._apps[profile.id] = WebApp(
                    targets_path=profile.targets_path,
                    broker_factory=self.broker_factory_for(provider),
                    account_provider=provider,
                    log_dir=profile.directory / "logs",
                    history=HistoryStore(profile.directory / "history" / "daily.json"),
                    auth=self.parent.auth,
                    allowed_hosts=self.parent.allowed_hosts,
                    public_origin=self.parent.public_origin,
                    clock=self.parent.clock,
                    scope_profile=profile,
                    navigation_dispatch=self,
                )
            return self._apps[profile.id]

    def apps(self) -> tuple[WebApp, ...]:
        # A damaged profile must not suspend automatic followup for other accounts.
        return tuple(app for profile in self.store.list(strict=False) if (app := self._app(profile)) is not None)

    def restore(self) -> None:
        for app in self.apps():
            if app.scope_profile.kind == "us":
                app.restore_auto_execution()

    def _profile_identity(self, profile: Profile, *, load_saved: bool = True) -> dict:
        name = profile.default_name
        if load_saved:
            labels = shared_settings.load(profile.targets_path)
            name = labels.get(f"balance.account-name.v1.{profile.kind}", {}).get("value") or name
        return {"id": profile.id, "kind": profile.kind, "name": name, "default_name": profile.default_name,
                "href": f"/?account={profile.id}#{profile.kind}"}

    def _profile_details(self, profile) -> dict | None:
        app = self._app(profile)
        if app is None:
            return None
        provider = app.account_provider
        connected = provider.account_connection(profile.kind)
        return {
            **self._profile_identity(profile),
            "configured": connected is not None,
            "can_delete": connected is None and self.store.can_delete(profile),
        }

    def profiles(self) -> dict:
        return {"profiles": [details for profile in self.store.list()
                             if (details := self._profile_details(profile)) is not None]}

    def overview_accounts(self) -> tuple[list[dict], dict | None]:
        from .web import ACCOUNT_TITLES, _overview_error

        accounts = []
        exchange_rate = None
        for profile in self.store.list(strict=False):
            app = self._app(profile)
            if app is None:
                continue
            kind = profile.kind
            currency = "USD" if kind == "us" else "KRW"
            title = "한국투자 미국주식" if kind == "us" else ACCOUNT_TITLES[kind]
            # _app() releases the registry lock before the scoped lock is acquired.
            # Scoped connection/unlink operations acquire these in the opposite order.
            with app._lock:
                if not self.store.active(profile):
                    continue
                identity = self._profile_identity(profile, load_saved=False)
                try:
                    identity = self._profile_identity(profile)
                    connection = app.account_provider.account_connection(kind)
                    if connection is None:
                        row = {**_overview_error(kind, title, currency), "configured": False,
                               "status": "unconfigured", "error": "", "setup_message": "계좌를 연결해 주세요."}
                    else:
                        row = app._overview_us() if kind == "us" else app._overview_kr(kind)
                        if not row["configured"]:
                            row = _overview_error(kind, title, currency)
                except Exception:
                    row = _overview_error(kind, title, currency)
                rate = row.pop("exchange_rate", None)
                exchange_rate = exchange_rate or rate
                accounts.append({**row, **identity})
        return accounts, exchange_rate

    def navigation(self, method: str, data: dict) -> dict:
        from .web import HttpError

        # All account pages share the primary menu. Only this endpoint uses its
        # lock and settings path, even when the request came from a scoped page.
        with self.parent._lock:
            if method == "POST":
                if set(data) != {"value", "version"}:
                    raise ConfigError("메뉴 순서와 설정 버전을 확인해 주세요.")
                try:
                    entry = shared_settings.save(self.parent.targets_path, shared_settings.MENU,
                                                 data["value"], data["version"])
                except shared_settings.Conflict as exc:
                    raise HttpError(409, str(exc), "settings_conflict") from exc
                return {"entry": entry}

            entries = shared_settings.load(self.parent.targets_path)
            base_names = {}
            for key, entry in entries.items():
                match = shared_settings.ACCOUNT_NAME.fullmatch(key)
                if match:
                    base_names[match.group(1)] = entry["value"]
            return {**self.profiles(), "base_names": base_names, "order": entries.get(shared_settings.MENU),
                    "base_unlinked": sorted(self._base_unlinked.kinds),
                    "base_visible": list(self.parent.visible_base_kinds(entries))}

    def create(self, data: dict) -> dict:
        if set(data) != {"kind", "name"}:
            raise ConfigError("계좌 유형과 이름을 확인해 주세요.")
        return self._profile_details(self.store.create(
            data["kind"], data["name"], base_visible=data["kind"] in self.parent.visible_base_kinds(),
        ))

    def delete_draft(self, id: str) -> dict:
        from .web import HttpError

        with self._cache_lock:
            try:
                if not self.store.delete_draft(id):
                    raise HttpError(404, "등록된 추가 계좌를 찾을 수 없습니다.", "account_not_found")
            except ProtectedProfile as exc:
                raise HttpError(409, str(exc), "account_delete_protected") from exc
            self._apps.pop(id, None)
        return {"deleted": True}

    def base_unlinked(self, kind: str) -> bool:
        return kind in self._base_unlinked.kinds

    def unlink_base(self, kind: str) -> dict:
        self._base_unlinked.unlink(kind)
        return {"unlinked": True}

    def unlink_profile(self, profile: Profile) -> dict:
        from .web import HttpError

        with self._cache_lock:
            if not self.store.unlink(profile):
                raise HttpError(404, "등록된 추가 계좌를 찾을 수 없습니다.", "account_not_found")
            self._apps.pop(profile.id, None)
        return {"unlinked": True}

    def _guard_identity(self, candidate, *, ignore_id: str | None = None) -> None:
        marker = _identity(candidate)
        primary_env = getattr(self.parent.account_provider, "env_file", None)
        if primary_env is not None:
            for kind in AccountProvider.connection_kinds:
                if self.base_unlinked(kind):
                    continue
                try:
                    old = read_account_credentials(primary_env, kind)
                except ConfigError:
                    continue  # Legacy slots without verifiable credentials are unconfigured.
                if old is not None and _identity(old) == marker:
                    raise ConfigError("이미 등록된 한투 계좌입니다. 기존 계좌 화면을 이용해 주세요.")
        for profile in self.store.list():
            if profile.id == ignore_id:
                continue
            app = self._app(profile)
            if app is None:
                continue
            provider = app.account_provider
            connection = provider.account_connection(profile.kind)
            if connection is not None and _identity(connection.credentials) == marker:
                raise ConfigError("이미 등록된 한투 계좌입니다. 기존 계좌 화면을 이용해 주세요.")

    def connect_primary(self, kind, data, callback):
        """Give existing slots the same duplicate check as newly added slots."""
        with self._connections:
            required = {"account", "app_key", "app_secret"}
            if required <= data.keys() and set(data) <= required | {"env"} and all(
                    isinstance(value, str) for value in data.values()):
                candidate = account_connection_credentials(kind, data["app_key"].strip(), data["app_secret"].strip(),
                                                           data["account"].strip(), data.get("env"))
                self._guard_identity(candidate)
            return callback()

    def route(self, method, parts, headers, body):
        """Run after the parent checks Host and session; the child checks its own CSRF token."""
        from .web import HttpError

        if not parts.query:
            return None
        try:
            fields = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=32)
        except ValueError as exc:
            raise HttpError(400, "계좌 요청 주소를 확인해 주세요.", "invalid_account") from exc
        ids = [value for key, value in fields if key == "account"]
        if not ids:
            return None
        if len(ids) != 1 or not ids[0]:
            raise HttpError(400, "계좌 요청 주소를 확인해 주세요.", "invalid_account")
        profile = self.store.get(ids[0])
        if profile is None:
            raise HttpError(404, "등록된 추가 계좌를 찾을 수 없습니다.", "account_not_found")
        if not _scope_allows(profile.kind, method, parts.path):
            raise HttpError(404, "이 계좌에서 사용할 수 없는 API입니다.", "account_route")
        app = self._app(profile)
        if app is None:
            raise HttpError(404, "등록된 추가 계좌를 찾을 수 없습니다.", "account_not_found")
        if method == "POST" and parts.path.rstrip("/") == "/api/settings":
            key = app._json_body(body).get("key")
            if not isinstance(key, str) or (
                key not in {shared_settings.MENU, f"balance.account-name.v1.{profile.kind}"}
                and not key.startswith(f"balance.{profile.kind}.draft.v1.")
            ):
                raise HttpError(400, "이 계좌에서 사용하는 설정이 아닙니다.", "account_setting")
        query = urlencode([(key, value) for key, value in fields if key != "account"])
        path = parts.path + ("?" + query if query else "")
        if method == "POST" and parts.path.rstrip("/") == f"/api/accounts/{profile.kind}/connect":
            with self._connections:
                return app.handle(method, path, headers, body)
        return app.handle(method, path, headers, body)
