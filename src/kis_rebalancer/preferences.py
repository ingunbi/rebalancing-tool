"""웹 편집 설정. 원본 targets.yaml 은 보존하고 별도 JSON 파일만 저장합니다."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import ConfigError
from .models import CashUsage, Settings, Target
from .rebalance import validate_targets

US_TICKER = re.compile(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*")
MAX_WEB_TARGETS = 30


class PreferencesError(ConfigError):
    pass


@dataclass(frozen=True)
class Preferences:
    weights: dict[str, Decimal]  # 사용자가 입력한 백분율: 17 = 17%
    cash_usage: CashUsage
    buy_limit: Decimal | None = None
    symbols: tuple[str, ...] | None = None
    fee_pct: Decimal | None = None
    band_pp: Decimal | None = None
    min_trade: Decimal | None = None
    unmanaged: str | None = None
    price_mode: str | None = None

    def to_json(self) -> dict:
        return {
            "weights": {symbol: str(value) for symbol, value in self.weights.items()},
            "cash_usage": {"mode": self.cash_usage.mode, "value": str(self.cash_usage.value)},
            **({"buy_limit": str(self.buy_limit)} if self.buy_limit is not None else {}),
            **({"symbols": list(self.symbols)} if self.symbols is not None else {}),
            **({"fee_pct": str(self.fee_pct)} if self.fee_pct is not None else {}),
            **({"band_pp": str(self.band_pp)} if self.band_pp is not None else {}),
            **({"min_trade": str(self.min_trade)} if self.min_trade is not None else {}),
            **({"unmanaged": self.unmanaged} if self.unmanaged is not None else {}),
            **({"price_mode": self.price_mode} if self.price_mode is not None else {}),
        }

    def apply(self, targets: list[Target]) -> list[Target]:
        configured = {target.symbol: target for target in targets}
        selected = []
        for symbol in self.symbols or configured:
            weight = self.weights[symbol] / Decimal("100")
            target = configured.get(symbol)
            selected.append(replace(target, weight=weight) if target else Target(symbol, weight))
        return selected

    def apply_settings(self, settings: Settings) -> Settings:
        return replace(settings,
                       fee_rate=settings.fee_rate if self.fee_pct is None else self.fee_pct / 100,
                       band_pct=settings.band_pct if self.band_pp is None else self.band_pp,
                       min_trade_usd=settings.min_trade_usd if self.min_trade is None else self.min_trade,
                       unmanaged=self.unmanaged or settings.unmanaged)


def _decimal(value, label: str) -> Decimal:
    if isinstance(value, bool) or value is None or not isinstance(value, (str, int, float, Decimal)):
        raise PreferencesError(f"{label}은 숫자로 입력하세요.")
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise PreferencesError(f"{label}은 숫자로 입력하세요.") from exc
    if not result.is_finite() or result < 0:
        raise PreferencesError(f"{label}은 0 이상의 유한한 숫자여야 합니다.")
    return result


def _symbols(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_WEB_TARGETS:
        raise PreferencesError(f"목표 종목은 1~{MAX_WEB_TARGETS}개를 입력하세요.")
    if any(not isinstance(symbol, str) or len(symbol) > 15 or not US_TICKER.fullmatch(symbol) for symbol in value):
        raise PreferencesError("미국주식 종목코드를 영문 대문자로 올바르게 입력하세요.")
    if len(set(value)) != len(value):
        raise PreferencesError("같은 목표 종목을 두 번 추가할 수 없습니다.")
    return tuple(value)


def _weights(value, symbols: tuple[str, ...]) -> dict[str, Decimal]:
    if not isinstance(value, dict) or set(value) != set(symbols):
        raise PreferencesError("목표 비중에는 선택한 종목을 한 번씩 모두 포함해야 합니다.")
    weights = {symbol: _decimal(value[symbol], f"{symbol} 비중") for symbol in symbols}
    if any(weight > 100 for weight in weights.values()):
        raise PreferencesError("종목별 목표 비중은 0~100% 사이여야 합니다.")
    if sum(weights.values(), Decimal("0")) > 100:
        raise PreferencesError("목표 비중 합계는 100% 이하여야 합니다.")
    return weights


def _cash_usage(value) -> CashUsage:
    if not isinstance(value, dict) or set(value) - {"mode", "value"}:
        raise PreferencesError("현금 사용 설정 형식이 올바르지 않습니다.")
    mode = value.get("mode")
    if mode not in ("all", "amount", "percent", "simulation"):
        raise PreferencesError("현금 사용 방식을 확인하세요.")
    amount = _decimal(value.get("value", "0" if mode == "all" else None), "현금 사용 값")
    if mode == "percent" and amount > 100:
        raise PreferencesError("현금 사용 비율은 0~100% 사이여야 합니다.")
    if mode == "simulation" and (amount > Decimal("1000000000000") or amount != amount.quantize(Decimal("0.01"))):
        raise PreferencesError("입금 예정 금액은 소수 둘째 자리까지 1조 달러 이하로 입력하세요.")
    return CashUsage(mode, Decimal("0") if mode == "all" else amount)


def defaults(targets: list[Target], *, allow_empty: bool = False) -> Preferences:
    if targets or not allow_empty:
        validate_targets(targets)
    weight_map = {target.symbol: target.weight * Decimal("100") for target in targets}
    weights = _weights(weight_map, tuple(weight_map))
    return Preferences(weights, CashUsage())


def parse(data: dict, base: Preferences) -> Preferences:
    symbols = _symbols(data["symbols"]) if "symbols" in data else base.symbols
    order = symbols or tuple(base.weights)
    if order != tuple(base.weights) and "weights" not in data:
        raise PreferencesError("목표 종목을 바꿀 때는 각 종목의 비중을 함께 입력하세요.")
    buy_limit = data.get("buy_limit", base.buy_limit)
    if buy_limit is not None:
        buy_limit = _decimal(buy_limit, "총매수 한도")
        if buy_limit > Decimal("1000000000000") or buy_limit != buy_limit.quantize(Decimal("0.01")):
            raise PreferencesError("총매수 한도는 소수 둘째 자리까지 1조 달러 이하로 입력하세요.")

    def optional_amount(key, label, maximum):
        value = data.get(key, getattr(base, key))
        if value is None:
            return None
        result = _decimal(value, label)
        if result > maximum:
            raise PreferencesError(f"{label}은(는) {maximum} 이하여야 합니다.")
        return result

    unmanaged = data.get("unmanaged", base.unmanaged)
    if unmanaged not in (None, "require", "ignore", "sell"):
        raise PreferencesError("목표 외 보유 종목 처리 방식을 확인하세요.")
    price_mode = data.get("price_mode", base.price_mode)
    if "price_mode" in data and price_mode not in ("offset", "current", "best"):
        raise PreferencesError("주문 가격 방식을 확인하세요.")
    return Preferences(
        _weights(data.get("weights", base.weights), order),
        _cash_usage(data["cash_usage"]) if "cash_usage" in data else base.cash_usage,
        buy_limit,
        symbols,
        fee_pct=optional_amount("fee_pct", "예상 매매 비용률", 1),
        band_pp=optional_amount("band_pp", "허용 비중 오차", 100),
        min_trade=optional_amount("min_trade", "최소 거래금액", Decimal("1000000000000")),
        unmanaged=unmanaged,
        price_mode=price_mode,
    )


def path_for(targets_path: str | Path) -> Path:
    return Path(f"{targets_path}.web.json")


def _constant(_value):
    raise ValueError("유한하지 않은 JSON 숫자")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("중복 JSON 항목")
        result[key] = value
    return result


def decode_json(raw: str | bytes):
    """소수는 Decimal로 보존하고 중복 항목·NaN·Infinity는 거부합니다."""
    return json.loads(raw, parse_float=Decimal, parse_constant=_constant, object_pairs_hook=_unique_pairs)


def load(targets_path: str | Path, targets: list[Target], *, allow_empty: bool = False) -> tuple[Preferences, bool]:
    base = defaults(targets, allow_empty=allow_empty)
    path = path_for(targets_path)
    try:
        if path.stat().st_size > 64 * 1024:
            raise ValueError("저장 설정 파일이 너무 큼")
        data = decode_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return base, False
    except (OSError, ValueError, UnicodeError) as exc:
        raise PreferencesError(f"저장한 화면 설정({path.name})을 읽을 수 없습니다. 초기값을 다시 적용하고 저장하세요.") from exc
    if (not isinstance(data, dict) or not {"weights", "cash_usage"} <= set(data)
            or set(data) - {"weights", "cash_usage", "buy_limit", "symbols", "fee_pct", "band_pp",
                            "min_trade", "unmanaged", "price_mode"}):
        raise PreferencesError("저장한 화면 설정 형식이 올바르지 않습니다. 초기값을 다시 적용하고 저장하세요.")
    return parse(data, base), True


def resolve(targets_path: str | Path, targets: list[Target], overrides: dict, *, allow_empty: bool = False) -> Preferences:
    # A complete draft can replace a damaged preferences file.
    complete = {"weights", "cash_usage"} <= overrides.keys()
    if complete and {"buy_limit", "symbols"} <= overrides.keys():
        base = defaults(targets, allow_empty=allow_empty)
    else:
        try:
            base, _ = load(targets_path, targets, allow_empty=allow_empty)
        except PreferencesError:
            if not complete:
                raise
            base = defaults(targets, allow_empty=allow_empty)
    return parse(overrides, base)


def save(targets_path: str | Path, preferences: Preferences) -> None:
    path = path_for(targets_path)
    temporary: str | None = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(preferences.to_json(), out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
        temporary = None
    except OSError as exc:
        raise PreferencesError("화면 설정을 저장하지 못했습니다. 파일 쓰기 권한과 저장 공간을 확인하세요.") from exc
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
