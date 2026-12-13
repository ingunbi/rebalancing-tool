"""계좌별 평가액을 하루 한 번 기록하고 기간별 변화를 계산합니다.

- 기록은 조회 전용입니다. 주문·계획·화면 설정과 관계없습니다.
- 통화별 원본 기록과 날짜별 환율로 환산한 총자산을 표시합니다.
- 기간 변화는 시작일과 마지막 날 모두 조회된 계좌끼리만 비교합니다.
  하루 조회에 실패한 계좌가 있어도 합계가 갑자기 줄어든 것처럼 보이지 않게 하기 위해서입니다.
"""

from __future__ import annotations

import json
import os
import random
import threading
from bisect import bisect_right
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
# 국내 장 마감(15:30) 뒤, 미국은 전날 종가가 반영된 시각에 하루 한 번 기록합니다.
RECORD_AFTER = time(16, 30)
RECORD_FIELDS = ("holdings_value", "cash", "total_value", "purchase_value", "pnl")
PERIODS = (("1w", "1주", 7), ("1m", "1개월", 30), ("3m", "3개월", 91), ("ytd", "올해", None), ("all", "전체", None))
FORMAT_VERSION = 1


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _rate(record: dict) -> Decimal | None:
    rate = _decimal((record.get("exchange_rate") or {}).get("krw_per_usd"))
    return rate if rate is not None and rate > 0 else None


def entries_from_overview(overview: dict) -> dict[str, dict]:
    """GET /api/overview 응답에서 조회에 성공한 계좌의 금액만 뽑습니다."""
    entries = {}
    for account in overview.get("accounts", []):
        if account.get("status") not in ("ok", "partial") or not account.get("totals"):
            continue
        totals = account["totals"]
        if _decimal(totals.get("total_value")) is None:
            continue
        entries[account["kind"]] = {
            "currency": account.get("currency"),
            **{name: _text(_decimal(totals.get(name))) for name in RECORD_FIELDS},
            "holding_count": account.get("holding_count"),
        }
    return entries


class HistoryStore:
    """history/daily.json 에 날짜별 기록을 저장합니다 (권한 0600, 같은 날은 덮어씀)."""

    def __init__(self, path: str | Path, *,
                 lookup_rates: Callable[[date, date], dict[date, Decimal]] | None = None):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._lookup_rates = lookup_rates
        self._rate_lock = threading.Lock()
        self._rates = {}
        self._retry_rates_at = 0.0

    def load(self, *, with_rates: bool = False) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ValueError(f"자산 기록 파일을 읽지 못했습니다: {self.path.name}") from exc
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            raise ValueError(f"자산 기록 파일 형식이 올바르지 않습니다: {self.path.name}")
        records = sorted((r for r in records if isinstance(r, dict) and r.get("date")), key=lambda r: r["date"])
        return self._with_rates(records) if with_rates and self._lookup_rates else records

    def _with_rates(self, records: list[dict]) -> list[dict]:
        missing = {r["date"]: date.fromisoformat(r["date"]) for r in records
                   if _rate(r) is None and _accounts(r, "USD") and _accounts(r, "KRW")}
        if not missing:
            return records
        with self._rate_lock:
            unresolved = set(missing.values()) - self._rates.keys()
            if unresolved and monotonic() >= self._retry_rates_at:
                self._retry_rates_at = monotonic() + 3600
                lookback = timedelta(days=7)
                rates = self._lookup_rates(min(unresolved) - lookback, max(unresolved))
                quote_days = sorted(rates)
                for day in unresolved:
                    index = bisect_right(quote_days, day) - 1
                    if index >= 0 and day - quote_days[index] <= lookback:
                        quote_day = quote_days[index]
                        self._rates[day] = {"krw_per_usd": _text(rates[quote_day]), "date": quote_day.isoformat(),
                                            "source": "한투 원·달러 종가"}
            return [{**r, "exchange_rate": self._rates[missing[r["date"]]]}
                    if r["date"] in missing and missing[r["date"]] in self._rates else r for r in records]

    def has(self, day: date) -> bool:
        return any(record["date"] == day.isoformat() for record in self.load())

    def record(self, day: date, entries: dict[str, dict], *, recorded_at: datetime,
               exchange_rate: dict | None = None) -> dict:
        if not entries:
            raise ValueError("조회된 계좌가 없어 기록하지 않았습니다.")
        record = {"date": day.isoformat(), "recorded_at": recorded_at.isoformat(), "accounts": entries}
        if exchange_rate:
            record["exchange_rate"] = exchange_rate
        with self._lock:
            records = [r for r in self.load() if r["date"] != record["date"]]
            records.append(record)
            records.sort(key=lambda r: r["date"])
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": FORMAT_VERSION, "records": records}, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        return record


class MemoryHistoryStore:
    """데모용: 파일에 쓰지 않습니다."""

    def __init__(self, records: list[dict] | None = None):
        self.records = sorted(records or [], key=lambda r: r["date"])

    def load(self, *, with_rates: bool = False) -> list[dict]:
        return list(self.records)

    def has(self, day: date) -> bool:
        return any(record["date"] == day.isoformat() for record in self.records)

    def record(self, day: date, entries: dict[str, dict], *, recorded_at: datetime,
               exchange_rate: dict | None = None) -> dict:
        if not entries:
            raise ValueError("조회된 계좌가 없어 기록하지 않았습니다.")
        record = {"date": day.isoformat(), "recorded_at": recorded_at.isoformat(), "accounts": entries}
        if exchange_rate:
            record["exchange_rate"] = exchange_rate
        self.records = sorted([r for r in self.records if r["date"] != record["date"]] + [record], key=lambda r: r["date"])
        return record


# ------------------------------------------------------------------ 요약


def _sum(records_accounts: list[dict], field: str) -> Decimal | None:
    values = [_decimal(account.get(field)) for account in records_accounts]
    known = [value for value in values if value is not None]
    return sum(known, Decimal(0)) if known else None


def _accounts(record: dict, currency: str | None = None) -> dict[str, dict]:
    return {kind: account for kind, account in record.get("accounts", {}).items()
            if account.get("currency") in ((currency,) if currency else ("USD", "KRW"))
            and _decimal(account.get("total_value")) is not None}


def _amount(accounts: list[dict], field: str, currency: str, rate: Decimal | None) -> Decimal | None:
    if rate is None:
        return _sum(accounts, field)
    usd = _sum([a for a in accounts if a["currency"] == "USD"], field)
    krw = _sum([a for a in accounts if a["currency"] == "KRW"], field)
    if usd is None and krw is None:
        return None
    return (usd or 0) + (krw or 0) / rate if currency == "USD" else (usd or 0) * rate + (krw or 0)


def _base_record(records: list[dict], end: date, key: str, days: int | None) -> dict | None:
    if not records:
        return None
    if key == "all":
        return records[0]
    if key == "ytd":
        start = date(end.year, 1, 1)
        before = [r for r in records if date.fromisoformat(r["date"]) < start]
        return before[-1] if before else next((r for r in records if date.fromisoformat(r["date"]) >= start), None)
    target = end - timedelta(days=days)
    before = [r for r in records if date.fromisoformat(r["date"]) <= target]
    # 기록이 기간보다 짧으면 첫 기록부터 비교하고 화면에 시작일을 표시합니다.
    return before[-1] if before else records[0]


def _change(base: dict, end: dict, currency: str, *, combined: bool = False) -> dict:
    start_accounts, end_accounts = (_accounts(r, None if combined else currency) for r in (base, end))
    start_rate, end_rate = (_rate(r) if combined else None for r in (base, end))
    common = sorted(set(start_accounts) & set(end_accounts))
    start_value = _amount([start_accounts[k] for k in common], "total_value", currency, start_rate)
    end_value = _amount([end_accounts[k] for k in common], "total_value", currency, end_rate)
    value_change = end_value - start_value if start_value is not None and end_value is not None else None
    pnl_pairs = [(start_accounts[k], end_accounts[k]) for k in common
                 if _decimal(start_accounts[k].get("pnl")) is not None and _decimal(end_accounts[k].get("pnl")) is not None]
    start_pnl = _amount([a for a, _ in pnl_pairs], "pnl", currency, start_rate)
    end_pnl = _amount([b for _, b in pnl_pairs], "pnl", currency, end_rate)
    pnl_change = end_pnl - start_pnl if pnl_pairs else None
    return {
        "base_date": base["date"], "end_date": end["date"],
        "start_value": _text(start_value), "end_value": _text(end_value),
        "value_change": _text(value_change),
        "value_change_pct": _text(value_change / start_value * 100) if value_change is not None and start_value else None,
        "pnl_change": _text(pnl_change),
        "pnl_change_pct": _text(pnl_change / start_value * 100) if pnl_change is not None and start_value else None,
        "accounts": common,
        # 마지막 날에는 있지만 시작일에 없던 계좌는 비교에서 빠집니다.
        "excluded": sorted(set(end_accounts) - set(common)),
    }


def _combined(records: list[dict]) -> list[dict]:
    if not any(_accounts(record, "USD") for record in records) or not any(_accounts(record, "KRW") for record in records):
        return []
    usable = [r for r in records if _rate(r) is not None and _accounts(r, "USD") and _accounts(r, "KRW")]
    latest_kinds = set(_accounts(records[-1]))
    result = []
    for currency in ("KRW", "USD"):
        series, periods = [], []
        for record in usable:
            accounts, rate = _accounts(record), _rate(record)
            series.append({
                "date": record["date"],
                "total_value": _text(_amount(list(accounts.values()), "total_value", currency, rate)),
                "partial": bool(latest_kinds - accounts.keys()),
                "exchange_rate": record["exchange_rate"],
            })
        if usable:
            last = usable[-1]
            end = date.fromisoformat(last["date"])
            for key, label, days in PERIODS:
                base = _base_record(usable, end, key, days)
                change = _change(base, last, currency, combined=True) if base["date"] != last["date"] else {"base_date": None}
                periods.append({"key": key, "label": label, "end_date": last["date"], **change})
        result.append({"currency": currency, "series": series, "periods": periods})
    return result


def summarize(records: list[dict]) -> dict:
    if not records:
        return {"record_count": 0, "first_date": None, "last_date": None, "currencies": []}
    last = records[-1]
    end = date.fromisoformat(last["date"])
    currencies = []
    for currency in ("USD", "KRW"):
        if not any(_accounts(record, currency) for record in records):
            continue
        latest_kinds = set(_accounts(last, currency))
        series = []
        for record in records:
            accounts = _accounts(record, currency)
            if not accounts:
                continue
            series.append({
                "date": record["date"],
                "total_value": _text(_sum(list(accounts.values()), "total_value")),
                "pnl": _text(_sum(list(accounts.values()), "pnl")),
                # 마지막 기록에 있는 계좌 중 이날 빠진 계좌가 있으면 합계가 작게 보입니다.
                "partial": bool(latest_kinds - set(accounts)),
            })
        periods = []
        for key, label, days in PERIODS:
            base = _base_record([r for r in records if _accounts(r, currency)], end, key, days)
            if base is None or base["date"] == last["date"]:
                periods.append({"key": key, "label": label, "base_date": None, "end_date": last["date"]})
                continue
            periods.append({"key": key, "label": label, **_change(base, last, currency)})
        currencies.append({"currency": currency, "series": series, "periods": periods})
    return {"record_count": len(records), "first_date": records[0]["date"], "last_date": last["date"],
            "currencies": currencies, "combined": _combined(records)}


# ------------------------------------------------------------------ 자동 기록


def due(store, now: datetime) -> bool:
    now = now.astimezone(KST)
    return now.time() >= RECORD_AFTER and not store.has(now.date())


class DailyRecorder:
    """서버가 켜져 있는 동안 10분마다 확인해서 16:30 이후 하루 한 번 기록합니다."""

    def __init__(self, store, take: Callable[[], dict], *, interval: float = 600,
                 now: Callable[[], datetime] | None = None, log: Callable[[str], None] = print):
        self.store, self.take, self.interval = store, take, interval
        self.now = now or (lambda: datetime.now(KST))
        self.log = log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> dict | None:
        now = self.now()
        try:
            if not due(self.store, now):
                return None
            overview = self.take()
            entries = entries_from_overview(overview)
            if not entries:
                raise ValueError("조회된 계좌가 없어 기록하지 않았습니다.")
            record = self.store.record(now.astimezone(KST).date(), entries, recorded_at=now,
                                       exchange_rate=overview.get("exchange_rate"))
        except Exception as exc:  # 다음 확인 때 다시 시도합니다. 계좌번호가 섞일 수 있어 원문은 남기지 않습니다.
            self.log(f"자산 기록 실패({type(exc).__name__}). 다음 확인 때 다시 시도합니다.")
            return None
        self.log(f"자산 기록 저장: {record['date']} ({len(record['accounts'])}개 계좌)")
        return record

    def _run(self) -> None:
        while True:
            self.check()
            if self._stop.wait(self.interval):
                return

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="daily-history", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


# ------------------------------------------------------------------ 데모


DEMO_ACCOUNTS = {
    "us": ("USD", Decimal("117000"), Decimal("18000")),
    "domestic": ("KRW", Decimal("1840000"), Decimal("50000")),
    "pension": ("KRW", Decimal("4501000"), Decimal("551000")),
    "irp": ("KRW", Decimal("3000000"), Decimal("140000")),
    "isa": ("KRW", Decimal("2860000"), Decimal("260000")),
}


def demo_records(today: date, days: int = 150, *, closing_accounts: dict[str, dict] | None = None) -> list[dict]:
    """가짜 계좌용 예시 추이. 매번 같은 값이 나오도록 고정된 난수를 씁니다."""
    if closing_accounts is None:
        closing_accounts = {
            kind: {"currency": currency, "holdings_value": _text(value), "cash": "0",
                   "purchase_value": _text(value - pnl), "holding_count": None}
            for kind, (currency, value, pnl) in DEMO_ACCOUNTS.items()
        }
    anchors = {
        kind: (Decimal(account["holdings_value"]), Decimal(account["cash"]), Decimal(account["purchase_value"]))
        for kind, account in closing_accounts.items()
    }
    rng = random.Random(20261127)
    paths = {kind: [Decimal(1)] for kind in closing_accounts}
    for _ in range(days - 1):
        for kind in closing_accounts:
            step = Decimal(str(round(rng.gauss(0.0006, 0.009), 5)))
            paths[kind].append(paths[kind][-1] * (1 + step))
    records = []
    for i in range(days):
        day = today - timedelta(days=days - 1 - i)
        accounts = {}
        for kind, account in closing_accounts.items():
            scale = paths[kind][i] / paths[kind][-1]
            final_holdings, cash, cost = anchors[kind]
            unit = Decimal("0.01") if account["currency"] == "USD" else Decimal(1)
            value = (final_holdings * scale).quantize(unit)
            accounts[kind] = {**account, "total_value": _text(value + cash),
                              "holdings_value": _text(value), "pnl": _text(value - cost)}
        records.append({"date": day.isoformat(), "recorded_at": None, "accounts": accounts,
                        "exchange_rate": {"krw_per_usd": "1400", "date": day.isoformat(), "source": "데모 환율"}})
    return records


def account_returns(records: list[dict], latest: dict | None = None) -> list[dict]:
    """Holding P/L divided by acquisition cost, not cash-flow-adjusted total return."""
    titles = {'us': '미국주식', 'domestic': '국내주식', 'pension': '연금저축', 'irp': '퇴직연금 IRP', 'isa': 'ISA'}
    by_day = {record['date']: dict(record.get('accounts', {})) for record in records}
    if latest:
        day = datetime.fromisoformat(latest['as_of']).astimezone(KST).date().isoformat()
        by_day.setdefault(day, {}).update(entries_from_overview(latest))
    result = []
    for kind, title in titles.items():
        series, currency = [], 'USD' if kind == 'us' else 'KRW'
        for day, accounts in sorted(by_day.items()):
            account = accounts.get(kind)
            if account is None:
                continue
            cost, pnl = _decimal(account.get('purchase_value')), _decimal(account.get('pnl'))
            rate = pnl / cost * 100 if cost is not None and cost > 0 and pnl is not None else None
            series.append({'date': day, 'return_pct': _text(rate), 'pnl': _text(pnl),
                           'purchase_value': _text(cost), 'total_value': account.get('total_value')})
        result.append({'kind': kind, 'title': title, 'currency': currency, 'series': series})
    return result
