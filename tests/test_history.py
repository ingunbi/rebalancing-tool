"""하루 한 번 자산 기록: 파일·계산·자동 기록만 확인하며 계좌 API는 부르지 않습니다."""

import json
import os
import stat
from datetime import date, datetime
from decimal import Decimal

import pytest

from kis_rebalancer import history, web
from kis_rebalancer.history import KST, DailyRecorder, HistoryStore, MemoryHistoryStore, entries_from_overview, summarize

HOST = "127.0.0.1:8766"


def account(kind, currency, total, pnl, status="ok"):
    return {"kind": kind, "currency": currency, "status": status, "holding_count": 1,
            "totals": {"holdings_value": total, "cash": "0", "total_value": total, "purchase_value": "0", "pnl": pnl}}


def record(day, **accounts):
    return {"date": day, "recorded_at": None,
            "accounts": {kind: {"currency": cur, "total_value": total, "pnl": pnl} for kind, (cur, total, pnl) in accounts.items()}}


def test_entries_keep_only_successful_accounts_and_never_mix_currencies():
    overview = {"accounts": [
        account("us", "USD", "1300.50", "100"),
        account("domestic", "KRW", "1000000", "-5000"),
        {**account("pension", "KRW", None, None), "status": "unconfigured", "totals": None},
        {**account("irp", "KRW", "1", "0"), "status": "error"},
    ]}
    entries = entries_from_overview(overview)
    assert set(entries) == {"us", "domestic"}
    assert entries["us"]["currency"] == "USD" and entries["us"]["total_value"] == "1300.50"
    assert entries["domestic"]["pnl"] == "-5000"


def test_store_writes_private_file_and_overwrites_same_day(tmp_path):
    store = HistoryStore(tmp_path / "history" / "daily.json")
    now = datetime(2026, 11, 27, 16, 40, tzinfo=KST)
    store.record(date(2026, 11, 27), {"us": {"currency": "USD", "total_value": "1"}}, recorded_at=now)
    store.record(date(2026, 11, 27), {"us": {"currency": "USD", "total_value": "2"}}, recorded_at=now)
    store.record(date(2026, 11, 26), {"us": {"currency": "USD", "total_value": "0.5"}}, recorded_at=now)
    records = store.load()
    assert [r["date"] for r in records] == ["2026-11-26", "2026-11-27"]
    assert records[1]["accounts"]["us"]["total_value"] == "2"
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert store.has(date(2026, 11, 27)) and not store.has(date(2026, 11, 28))
    with pytest.raises(ValueError, match="조회된 계좌"):
        store.record(date(2026, 11, 28), {}, recorded_at=now)


def test_corrupt_history_file_is_reported_not_treated_as_empty(tmp_path):
    path = tmp_path / "daily.json"
    path.write_text("{not json")
    with pytest.raises(ValueError, match="읽지 못했습니다"):
        HistoryStore(path).load()


def test_summary_compares_only_accounts_present_on_both_days():
    records = [
        record("2026-11-01", us=("USD", "1000", "100"), domestic=("KRW", "500000", "0")),
        record("2026-11-20", us=("USD", "1050", "150"), domestic=("KRW", "510000", "10000")),
        # 국내 조회가 실패한 날: 합계는 부분 표시
        record("2026-11-25", us=("USD", "1080", "180")),
        record("2026-11-27", us=("USD", "1100", "160"), domestic=("KRW", "530000", "30000"), isa=("KRW", "2000000", "0")),
    ]
    summary = summarize(records)
    assert summary["record_count"] == 4 and summary["last_date"] == "2026-11-27"
    usd, krw = summary["currencies"]
    assert [p["total_value"] for p in usd["series"]] == ["1000", "1050", "1080", "1100"]
    assert [p["partial"] for p in krw["series"]] == [True, True, False]  # ISA가 늦게 연결됨
    week = next(p for p in usd["periods"] if p["key"] == "1w")
    assert week["base_date"] == "2026-11-20"
    assert week["value_change"] == "50" and week["pnl_change"] == "10"
    assert Decimal(week["value_change_pct"]) == Decimal("50") / Decimal("1050") * 100
    krw_week = next(p for p in krw["periods"] if p["key"] == "1w")
    # 새로 연결된 ISA 200만원을 수익으로 세지 않습니다.
    assert krw_week["value_change"] == "20000" and krw_week["excluded"] == ["isa"]
    everything = next(p for p in usd["periods"] if p["key"] == "all")
    assert everything["base_date"] == "2026-11-01" and everything["value_change"] == "100"
    three_months = next(p for p in usd["periods"] if p["key"] == "3m")
    assert three_months["base_date"] == "2026-11-01"  # 기록이 짧으면 첫 기록부터


def test_ytd_uses_last_record_before_new_year():
    records = [record("2025-12-31", us=("USD", "900", "0")), record("2026-01-02", us=("USD", "950", "50")),
               record("2026-11-27", us=("USD", "1000", "100"))]
    ytd = next(p for p in summarize(records)["currencies"][0]["periods"] if p["key"] == "ytd")
    assert ytd["base_date"] == "2025-12-31" and ytd["value_change"] == "100"


def test_single_record_has_no_period_change():
    summary = summarize([record("2026-11-27", us=("USD", "1000", "0"))])
    assert all(p["base_date"] is None for p in summary["currencies"][0]["periods"])
    assert summarize([]) == {"record_count": 0, "first_date": None, "last_date": None, "currencies": []}


def test_combined_history_applies_each_dates_rate_and_keeps_native_balances(tmp_path):
    date_a, date_b, date_c = date(2026, 11, 27), date(2026, 11, 29), date(2026, 11, 30)
    new_quote = {"krw_per_usd": "1500", "source": "한투 최초고시환율"}
    calls = []

    def rates(start, end):
        calls.append((start, end))
        return {date_a: Decimal(1250), date_c: Decimal(1400)}

    store = HistoryStore(tmp_path / "daily.json", lookup_rates=rates)
    for day, quote in ((date_a, None), (date_b, None), (date_c, new_quote)):
        accounts = record(day.isoformat(), us=("USD", "100", "10"), irp=("KRW", "75000", "0"))["accounts"]
        store.record(day, accounts, recorded_at=datetime(2026, 11, day.day, 16, 40, tzinfo=KST), exchange_rate=quote)
    native = store.path.read_bytes()
    records = store.load(with_rates=True)
    krw, usd = summarize(records)["combined"]
    assert [point["exchange_rate"].get("date") for point in krw["series"]] == ["2026-11-27", "2026-11-27", None]
    assert [Decimal(point["total_value"]) for point in krw["series"]] == [200000, 200000, 225000]
    assert [Decimal(point["total_value"]) for point in usd["series"]] == [160, 160, 150]
    assert Decimal(krw["periods"][-1]["value_change"]) == 25000
    assert Decimal(usd["periods"][-1]["value_change"]) == -10
    assert store.load(with_rates=True) == records and len(calls) == 1
    assert store.path.read_bytes() == native


# ------------------------------------------------------------------ 자동 기록


def test_recorder_waits_until_after_close_and_records_once_per_day():
    store = MemoryHistoryStore()
    clock = {"now": datetime(2026, 11, 27, 16, 29, tzinfo=KST)}
    taken = []

    def take():
        taken.append(clock["now"])
        return {"accounts": [account("us", "USD", "1000", "10")]}

    recorder = DailyRecorder(store, take, now=lambda: clock["now"], log=lambda m: None)
    assert recorder.check() is None and taken == []
    clock["now"] = datetime(2026, 11, 27, 16, 31, tzinfo=KST)
    assert recorder.check()["date"] == "2026-11-27"
    clock["now"] = datetime(2026, 11, 27, 23, 0, tzinfo=KST)
    assert recorder.check() is None and len(taken) == 1  # 장중 값으로 덮어쓰지 않습니다.


def test_recorder_failure_is_retried_and_does_not_leak_details():
    store = MemoryHistoryStore()
    logs = []
    attempts = []

    def take():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("account 12345678 failed")
        return {"accounts": [account("domestic", "KRW", "1000", "0")]}

    now = datetime(2026, 11, 27, 17, 0, tzinfo=KST)
    recorder = DailyRecorder(store, take, now=lambda: now, log=logs.append)
    assert recorder.check() is None
    assert "12345678" not in " ".join(logs) and "실패" in logs[0]
    assert recorder.check()["date"] == "2026-11-27"


def test_recorder_skips_days_without_any_successful_account():
    store = MemoryHistoryStore()
    now = datetime(2026, 11, 27, 17, 0, tzinfo=KST)
    recorder = DailyRecorder(store, lambda: {"accounts": [{**account("us", "USD", "1", "0"), "status": "error"}]},
                             now=lambda: now, log=lambda m: None)
    assert recorder.check() is None and store.load() == []


# ------------------------------------------------------------------ 웹 API


def call(app, method, path):
    response = app.handle(method, path, {"Host": HOST, "X-Rebalancer-Token": "test"}, b"{}")
    return response.status, json.loads(response.body)


def forbidden(_):
    raise AssertionError("History must not query a broker")


def test_history_api_is_read_only_and_requires_token(tmp_path):
    store = MemoryHistoryStore([record("2026-11-26", us=("USD", "1000", "0")), record("2026-11-27", us=("USD", "1010", "10"))])
    app = web.WebApp(targets_path=tmp_path / "t.yaml", broker_factory=forbidden, token="test",
                     allowed_hosts={HOST}, history=store)
    status, result = call(app, "GET", "/api/history")
    assert status == 200 and result["enabled"] and result["record_time"] == "16:30"
    assert result["currencies"][0]["series"][-1]["total_value"] == "1010"
    assert call(app, "POST", "/api/history")[0] == 404
    assert app.handle("GET", "/api/history", {"Host": HOST}, b"").status == 403


def test_history_api_without_store_and_with_broken_file(tmp_path):
    app = web.WebApp(targets_path=tmp_path / "t.yaml", broker_factory=forbidden, token="test", allowed_hosts={HOST})
    status, result = call(app, "GET", "/api/history")
    assert status == 200 and not result["enabled"] and result["record_count"] == 0
    broken = tmp_path / "daily.json"
    broken.write_text("[]")
    app.history = HistoryStore(broken)
    status, result = call(app, "GET", "/api/history")
    assert status == 500 and "형식" in result["error"]


def test_demo_history_is_deterministic_and_in_memory():
    today = date(2026, 11, 27)
    first, second = history.demo_records(today), history.demo_records(today)
    assert first == second and first[-1]["date"] == "2026-11-27" and len(first) == 150
    assert first[-1]["accounts"]["us"]["total_value"] == "117000.00"
    summary = summarize(first)
    assert [c["currency"] for c in summary["currencies"]] == ["USD", "KRW"]


@pytest.mark.parametrize("demo", [True, False])
def test_server_wires_history_without_writing_in_demo(tmp_path, monkeypatch, demo):
    captured = {}

    class Server:
        server_address = ("127.0.0.1", 8766)
        def serve_forever(self):
            pass
        def server_close(self):
            pass

    started = []
    monkeypatch.setattr(web, "bind", lambda _: Server())
    monkeypatch.setattr(web, "make_handler", lambda app: captured.setdefault("app", app))
    monkeypatch.setattr(history.DailyRecorder, "start", lambda self: started.append(self))
    assert web.serve(targets_path=str(tmp_path / "targets.yaml"), env_file=str(tmp_path / "absent.env"),
                     demo=demo, port=8766, open_browser=False) == 0
    store = captured["app"].history
    if demo:
        assert isinstance(store, MemoryHistoryStore) and store.load() and started == []
        balances = entries_from_overview(captured["app"].overview())
        closing = store.load()[-1]["accounts"]
        assert closing.keys() == balances.keys()
        assert all(Decimal(closing[kind]["total_value"]) == Decimal(balances[kind]["total_value"]) for kind in balances)
    else:
        assert isinstance(store, HistoryStore) and store.path == tmp_path / "history" / "daily.json"
        assert len(started) == 1
        observed = []
        overview = {"accounts": [{"kind": "irp", "configured": True}]}
        monkeypatch.setattr(captured["app"], "overview", lambda: overview)
        monkeypatch.setattr(captured["app"], "execution_history", lambda kind, **kwargs: observed.append((kind, kwargs)))
        assert started[0].take() == overview
        assert observed == [("irp", {"refresh": True})]
    assert not (tmp_path / "history").exists()
