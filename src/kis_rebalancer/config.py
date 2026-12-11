"""설정 로딩: .env (API 인증 정보) + targets.yaml (목표 비중)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path

import yaml
from dotenv import dotenv_values, load_dotenv, set_key

from .models import Settings, Target

VALID_EXCHANGES = {"NASD", "NYSE", "AMEX"}
DOMESTIC_CREDENTIAL_FIELDS = ("KIS_DOMESTIC_APP_KEY", "KIS_DOMESTIC_APP_SECRET", "KIS_DOMESTIC_ACCOUNT")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Credentials:
    env: str  # "real" | "mock"
    app_key: str
    app_secret: str
    account_no: str  # 앞 8자리 (CANO)
    product_code: str  # 뒤 2자리 (ACNT_PRDT_CD)

    @property
    def is_real(self) -> bool:
        return self.env == "real"

    @property
    def masked_account(self) -> str:
        return f"{self.account_no[:2]}****{self.account_no[-2:]}-{self.product_code}"

    def __repr__(self) -> str:  # 로그에 키가 찍히지 않도록
        return f"Credentials(env={self.env!r}, account={self.masked_account})"


def load_credentials(env_file: str | Path | None = None) -> Credentials:
    load_dotenv(env_file or ".env", override=False)
    return _overseas_credentials(os.getenv)


def read_overseas_credentials(env_file: str | Path | None = None) -> Credentials:
    """웹 연결 전후에 .env를 다시 읽으며 프로세스 환경에는 쓰지 않습니다."""
    values = dotenv_values(env_file or ".env")
    return _overseas_credentials(lambda key, default="": os.getenv(key, values.get(key, default) or ""))


def read_mock_sell_tr_id(env_file: str | Path) -> str:
    values = dotenv_values(env_file, interpolate=False)
    return (os.getenv("KIS_MOCK_SELL_TR_ID", values.get("KIS_MOCK_SELL_TR_ID") or "")).strip()


def _overseas_credentials(read) -> Credentials:
    env = read("KIS_ENV", "mock").strip().lower()
    if env not in ("real", "mock"):
        raise ConfigError("KIS_ENV 는 real 또는 mock 이어야 합니다.")

    app_key = read("KIS_APP_KEY", "").strip()
    app_secret = read("KIS_APP_SECRET", "").strip()
    account = read("KIS_ACCOUNT", "").strip()
    missing = [n for n, v in [("KIS_APP_KEY", app_key), ("KIS_APP_SECRET", app_secret), ("KIS_ACCOUNT", account)] if not v]
    if missing:
        raise ConfigError(f".env 에 {', '.join(missing)} 값이 없습니다. .env.example 을 참고하세요.")

    m = re.fullmatch(r"(\d{8})-?(\d{2})", account)
    if not m:
        raise ConfigError("KIS_ACCOUNT 는 '12345678-01' 형식(8자리-2자리)이어야 합니다.")
    return Credentials(env, app_key, app_secret, m.group(1), m.group(2))


def load_domestic_credentials(env_file: str | Path | None = None) -> Credentials:
    """국내 일반계좌 전용 설정. 미입력 시에만 기존 일반계좌를 사용합니다.

    파일 값을 직접 읽어 국내 키 수정이 다음 조회에 반영되게 합니다.
    process 환경을 변경하지 않아 해외 거래용 인증 정보와 섞이지 않습니다.
    """
    values = dotenv_values(env_file or ".env", interpolate=False)

    def read(name: str) -> str:
        value = values[name] if name in values else os.getenv(name, "")
        return str(value or "").strip()

    app_key, app_secret, account = (read(name) for name in DOMESTIC_CREDENTIAL_FIELDS)
    if not any((app_key, app_secret, account)):
        return read_overseas_credentials(env_file)
    missing = [name for name, value in zip(DOMESTIC_CREDENTIAL_FIELDS, (app_key, app_secret, account)) if not value]
    if missing:
        raise ConfigError(f"국내 계좌 설정에 {', '.join(missing)} 값이 없습니다. 국내 키·시크릿·계좌번호를 모두 입력해 주세요.")
    env = (read("KIS_DOMESTIC_ENV") or "mock").lower()
    if env not in ("real", "mock"):
        raise ConfigError("KIS_DOMESTIC_ENV 는 real 또는 mock 이어야 합니다.")
    match = re.fullmatch(r"(\d{8})-?(\d{2})", account)
    if not match:
        raise ConfigError("KIS_DOMESTIC_ACCOUNT 는 '12345678-01' 형식(8자리-2자리)이어야 합니다.")
    if match.group(2) != "01":
        raise ConfigError("국내주식 일반계좌 설정에는 상품코드 01 계좌를 입력해 주세요. 연금·IRP는 별도 연결이 필요합니다.")
    return Credentials(env, app_key, app_secret, match.group(1), match.group(2))


@dataclass(frozen=True)
class LinkedAccount:
    """연금저축·IRP·ISA처럼 별도 App Key로 연결하는 조회 전용 계좌."""

    kind: str
    prefix: str
    label: str
    product_codes: frozenset[str] | None  # None 이면 금지 코드만 검사합니다.
    forbidden_codes: frozenset[str] = frozenset()


LINKED_ACCOUNTS = {
    "pension": LinkedAccount("pension", "KIS_PENSION", "연금저축", frozenset({"22"})),
    "irp": LinkedAccount("irp", "KIS_IRP", "퇴직연금 IRP", frozenset({"29"})),
    # 공식 예제에 ISA 상품코드가 명시되어 있지 않아 계좌번호 뒤 2자리를 그대로 사용합니다.
    "isa": LinkedAccount("isa", "KIS_ISA", "ISA", None, frozenset({"22", "29", "55"})),
}


def linked_account_fields(kind: str) -> tuple[str, str, str]:
    prefix = LINKED_ACCOUNTS[kind].prefix
    return f"{prefix}_APP_KEY", f"{prefix}_APP_SECRET", f"{prefix}_ACCOUNT"


def load_linked_credentials(env_file: str | Path | None, kind: str) -> Credentials | None:
    """연금저축·IRP·ISA 전용 설정. 세 항목이 모두 비어 있으면 None(미연결)입니다.

    다른 계좌의 키나 계좌번호로 대체하지 않습니다. 한국투자 모의투자는 이 계좌들을
    지원하지 않으므로 항상 실전 서버로 조회합니다(조회 API만 사용).
    """
    values = dotenv_values(env_file or ".env", interpolate=False)

    def read(name: str) -> str:
        value = values[name] if name in values else os.getenv(name, "")
        return str(value or "").strip()

    fields = linked_account_fields(kind)
    app_key, app_secret, account = (read(name) for name in fields)
    if not any((app_key, app_secret, account)):
        return None
    return linked_credentials(kind, app_key, app_secret, account)


def linked_credentials(kind: str, app_key: str, app_secret: str, account: str) -> Credentials:
    spec = LINKED_ACCOUNTS[kind]
    fields = linked_account_fields(kind)
    missing = [name for name, value in zip(fields, (app_key, app_secret, account)) if not value]
    if missing:
        raise ConfigError(f"{spec.label} 계좌 설정에 {', '.join(missing)} 값이 없습니다. 키·시크릿·계좌번호를 모두 입력해 주세요.")
    match = re.fullmatch(r"(\d{8})-?(\d{2})", account)
    if not match:
        raise ConfigError(f"{fields[2]} 는 '12345678-22' 형식(8자리-2자리)이어야 합니다.")
    code = match.group(2)
    if spec.product_codes is not None and code not in spec.product_codes:
        expected = ", ".join(sorted(spec.product_codes))
        raise ConfigError(f"{spec.label} 계좌는 상품코드 {expected} 계좌를 입력해 주세요. 입력한 상품코드: {code}")
    if code in spec.forbidden_codes:
        raise ConfigError(f"{spec.label} 설정에 연금저축·퇴직연금 계좌(상품코드 {code})를 입력할 수 없습니다.")
    return Credentials("real", app_key, app_secret, match.group(1), code)


GENERAL_ACCOUNT_PREFIX = {"us": "KIS", "domestic": "KIS_DOMESTIC"}
RECONNECT_MANAGED_ENV = "이 계좌의 API 키는 서버 환경 변수에서 관리됩니다. 서버에서 키를 변경해 주세요."


def account_connection_credentials(kind: str, app_key: str, app_secret: str, account: str,
                                   env: str | None = None) -> Credentials:
    if kind in LINKED_ACCOUNTS:
        if env not in (None, "real"):
            raise ConfigError("이 계좌는 실전 환경으로 연결해 주세요.")
        return linked_credentials(kind, app_key, app_secret, account)
    if env not in ("real", "mock"):
        raise ConfigError("실전 또는 모의 환경을 선택해 주세요.")
    match = re.fullmatch(r"(\d{8})-?(01)", account)
    if not match:
        raise ConfigError("일반계좌의 계좌번호를 '12345678-01' 형식으로 입력해 주세요.")
    return Credentials(env, app_key, app_secret, match.group(1), match.group(2))


def read_account_credentials(env_file: str | Path, kind: str) -> Credentials | None:
    if kind == "us":
        return read_overseas_credentials(env_file)
    if kind == "domestic":
        return load_domestic_credentials(env_file)
    return load_linked_credentials(env_file, kind)


@dataclass(frozen=True)
class AccountConnection:
    credentials: Credentials
    source_kind: str
    shared_with: str | None
    original_env: bytes | None = field(repr=False)
    reconnect_reason: str | None = None


def _env_contents(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _account_key_fields(kind: str) -> tuple[str, str]:
    if kind in GENERAL_ACCOUNT_PREFIX:
        prefix = GENERAL_ACCOUNT_PREFIX[kind]
        return f"{prefix}_APP_KEY", f"{prefix}_APP_SECRET"
    app_key, app_secret, _ = linked_account_fields(kind)
    return app_key, app_secret


def read_account_connection(env_file: str | Path, kind: str) -> AccountConnection | None:
    """Read the credential source without making a broker request."""
    path = Path(env_file).resolve()
    original = _env_contents(path)
    try:
        credentials = read_account_credentials(path, kind)
    except ConfigError:
        return None
    if credentials is None:
        return None
    if _env_contents(path) != original:
        raise ConfigError("계좌 설정 파일이 동시에 변경됐습니다. 다시 시도해 주세요.")

    values = dotenv_values(stream=StringIO((original or b"").decode("utf-8")), interpolate=False)
    shared = not any(str(values.get(name, os.getenv(name, "")) or "").strip()
                     for name in DOMESTIC_CREDENTIAL_FIELDS)
    source_kind = "us" if kind == "domestic" and shared else kind
    shared_with = None
    if shared and kind in GENERAL_ACCOUNT_PREFIX:
        shared_with = "domestic" if kind == "us" else "us"
    managed = any(name in os.environ and (source_kind == "us" or name not in values)
                  for name in _account_key_fields(source_kind))
    return AccountConnection(credentials, source_kind, shared_with, original,
                             RECONNECT_MANAGED_ENV if managed else None)


def save_linked_credentials(env_file: str | Path, kind: str, credentials: Credentials) -> None:
    save_account_credentials(env_file, kind, credentials)


def save_account_credentials(env_file: str | Path, kind: str, credentials: Credentials) -> None:
    path = Path(env_file).resolve()
    original = _env_contents(path)
    try:
        existing = read_account_credentials(path, kind)
    except ConfigError:
        existing = None  # A verified registration can repair an incomplete entry.
    if existing is not None:
        raise ConfigError("이미 계좌가 연결돼 있습니다. 화면을 새로고침해 확인하세요.")
    values = credentials.app_key, credentials.app_secret, f"{credentials.account_no}-{credentials.product_code}"
    if kind in GENERAL_ACCOUNT_PREFIX:
        prefix = GENERAL_ACCOUNT_PREFIX[kind]
        fields = (f"{prefix}_APP_KEY", f"{prefix}_APP_SECRET", f"{prefix}_ACCOUNT", f"{prefix}_ENV")
        values = (*values, credentials.env)
    else:
        fields = linked_account_fields(kind)
    _write_account_env(path, original, kind, credentials, fields, values)


def save_reconnected_credentials(env_file: str | Path, connection: AccountConnection,
                                 app_key: str, app_secret: str) -> None:
    if connection.reconnect_reason:
        raise ConfigError(connection.reconnect_reason)
    path = Path(env_file).resolve()
    credentials = replace(connection.credentials, app_key=app_key, app_secret=app_secret)
    _write_account_env(path, connection.original_env, connection.source_kind, credentials,
                       _account_key_fields(connection.source_kind), (app_key, app_secret))


def _write_account_env(path: Path, original: bytes | None, kind: str, credentials: Credentials,
                       fields: tuple[str, ...], values: tuple[str, ...]) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".kis-env-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(original or b"")
        for field, value in zip(fields, values):
            set_key(temp, field, value, encoding="utf-8")
        if read_account_credentials(temp, kind) != credentials:
            raise ConfigError("계좌 설정을 저장하지 못했습니다. 키와 시크릿의 형식을 확인하세요.")
        os.chmod(temp, 0o600)
        with temp.open("rb") as stream:
            os.fsync(stream.fileno())
        if _env_contents(path) != original:
            raise ConfigError("계좌 설정 파일이 동시에 변경됐습니다. 다시 제출해 주세요.")
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _dec(value, field: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as e:
        raise ConfigError(f"{field} 값이 숫자가 아닙니다: {value!r}") from e


def portfolio_name(path: str | Path) -> str:
    """targets.yaml 의 name (화면 제목용). 없거나 읽을 수 없으면 빈 문자열."""
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    return str(data.get("name") or "") if isinstance(data, dict) else ""


def load_targets(path: str | Path) -> tuple[list[Target], Settings]:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"목표 비중 파일이 없습니다: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    targets: list[Target] = []
    for i, item in enumerate(data.get("targets") or []):
        symbol = str(item.get("symbol", "")).strip().upper()
        if not symbol:
            raise ConfigError(f"targets[{i}] 에 symbol 이 없습니다.")
        exchange = item.get("exchange")
        if exchange:
            exchange = str(exchange).strip().upper()
            if exchange not in VALID_EXCHANGES:
                raise ConfigError(f"{symbol} exchange 는 {sorted(VALID_EXCHANGES)} 중 하나여야 합니다.")
        targets.append(
            Target(
                symbol=symbol,
                weight=_dec(item.get("weight"), f"{symbol}.weight"),
                label=str(item.get("label", "")),
                exchange=exchange or None,
            )
        )

    s = data.get("settings") or {}
    unmanaged = str(s.get("unmanaged", "ignore")).lower()
    if unmanaged not in ("ignore", "sell"):
        raise ConfigError("settings.unmanaged 는 ignore 또는 sell 이어야 합니다.")
    cash_source = str(s.get("cash_source", "usd")).lower()
    if cash_source not in ("usd", "usd+krw"):
        raise ConfigError("settings.cash_source 는 usd 또는 usd+krw 이어야 합니다.")
    settings = Settings(
        cash_source=cash_source,
        band_pct=_dec(s.get("band_pct", 0), "band_pct"),
        min_trade_usd=_dec(s.get("min_trade_usd", 0), "min_trade_usd"),
        cash_buffer_usd=_dec(s.get("cash_buffer_usd", 0), "cash_buffer_usd"),
        fee_rate=_dec(s.get("fee_rate", "0.0025"), "fee_rate"),
        limit_offset_pct=_dec(s.get("limit_offset_pct", "0.5"), "limit_offset_pct"),
        unmanaged=unmanaged,
    )
    if not (0 <= settings.fee_rate < Decimal("0.05")):
        raise ConfigError("fee_rate 는 0 이상 0.05 미만이어야 합니다 (0.0025 = 0.25%).")
    if not (0 <= settings.limit_offset_pct <= 5):
        raise ConfigError("limit_offset_pct 는 0~5 사이여야 합니다.")
    return targets, settings
