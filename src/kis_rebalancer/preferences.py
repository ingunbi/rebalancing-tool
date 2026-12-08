"""웹 편집 설정. 원본 targets.yaml 은 보존하고 별도 JSON 파일만 저장합니다."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import ConfigError
from .models import CashUsage, Target
from .rebalance import validate_targets


class PreferencesError(ConfigError):
    pass


@dataclass(frozen=True)
class Preferences:
    weights: dict[str, Decimal]  # 사용자가 입력한 백분율: 17 = 17%
    cash_usage: CashUsage
    buy_limit: Decimal | None = None

    def to_json(self) -> dict:
        return {
            "weights": {symbol: str(value) for symbol, value in self.weights.items()},
            "cash_usage": {"mode": self.cash_usage.mode, "value": str(self.cash_usage.value)},
            **({"buy_limit": str(self.buy_limit)} if self.buy_limit is not None else {}),
        }

    def apply(self, targets: list[Target]) -> list[Target]:
        return [replace(t, weight=self.weights[t.symbol] / Decimal("100")) for t in targets]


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


def _weights(value, targets: list[Target]) -> dict[str, Decimal]:
    symbols = {t.symbol for t in targets}
    if not isinstance(value, dict) or set(value) != symbols:
        raise PreferencesError("목표 비중은 기존 목표 종목을 모두 포함해야 하며 종목을 추가하거나 삭제할 수 없습니다.")
    weights = {t.symbol: _decimal(value[t.symbol], f"{t.symbol} 비중") for t in targets}
    if any(weight > 100 for weight in weights.values()):
        raise PreferencesError("종목별 목표 비중은 0~100% 사이여야 합니다.")
    if sum(weights.values(), Decimal("0")) > 100:
        raise PreferencesError("목표 비중 합계는 100% 이하여야 합니다.")
    return weights


def _cash_usage(value) -> CashUsage:
    if not isinstance(value, dict) or set(value) - {"mode", "value"}:
        raise PreferencesError("현금 사용 설정 형식이 올바르지 않습니다.")
    mode = value.get("mode")
    if mode not in ("all", "amount", "percent"):
        raise PreferencesError("현금 사용 방식은 all, amount, percent 중 하나여야 합니다.")
    amount = _decimal(value.get("value", "0" if mode == "all" else None), "현금 사용 값")
    if mode == "percent" and amount > 100:
        raise PreferencesError("현금 사용 비율은 0~100% 사이여야 합니다.")
    return CashUsage(mode, Decimal("0") if mode == "all" else amount)


def defaults(targets: list[Target]) -> Preferences:
    validate_targets(targets)
    weights = _weights({t.symbol: t.weight * Decimal("100") for t in targets}, targets)
    return Preferences(weights, CashUsage())


def parse(data: dict, targets: list[Target], base: Preferences) -> Preferences:
    buy_limit = data.get("buy_limit", base.buy_limit)
    if buy_limit is not None:
        buy_limit = _decimal(buy_limit, "총매수 한도")
        if buy_limit > Decimal("1000000000000") or buy_limit != buy_limit.quantize(Decimal("0.01")):
            raise PreferencesError("총매수 한도는 소수 둘째 자리까지 1조 달러 이하로 입력하세요.")
    return Preferences(
        _weights(data["weights"], targets) if "weights" in data else dict(base.weights),
        _cash_usage(data["cash_usage"]) if "cash_usage" in data else base.cash_usage,
        buy_limit,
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


def load(targets_path: str | Path, targets: list[Target]) -> tuple[Preferences, bool]:
    base = defaults(targets)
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
            or set(data) - {"weights", "cash_usage", "buy_limit"}):
        raise PreferencesError("저장한 화면 설정 형식이 올바르지 않습니다. 초기값을 다시 적용하고 저장하세요.")
    return parse(data, targets, base), True


def resolve(targets_path: str | Path, targets: list[Target], overrides: dict) -> Preferences:
    # A complete draft can replace a damaged preferences file.
    complete = {"weights", "cash_usage"} <= overrides.keys()
    if complete and "buy_limit" in overrides:
        base = defaults(targets)
    else:
        try:
            base, _ = load(targets_path, targets)
        except PreferencesError:
            if not complete:
                raise
            base = defaults(targets)
    return parse(overrides, targets, base)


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
