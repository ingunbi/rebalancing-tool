"""주문 기록을 갱신하는 도중 중단되어도 기존 접수 결과가 보존되는지 확인합니다."""

import json
from datetime import datetime
from decimal import Decimal

import pytest

from kis_rebalancer import engine
from kis_rebalancer.models import OrderResult, Side


def test_interrupted_log_update_preserves_accepted_orders(tmp_path, monkeypatch):
    path = tmp_path / "rebalance.json"
    accepted = OrderResult("AAA", Side.SELL, 1, Decimal("100"), True, order_no="FAKE-1")
    log = {"state": "running"}
    engine.write_log(path, log, [accepted])
    before = path.read_bytes()

    def interrupt_replace(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(engine.os, "replace", interrupt_replace)
    with pytest.raises(KeyboardInterrupt):
        engine.write_log(path, {"state": "interrupted"}, [accepted])

    assert path.read_bytes() == before
    assert json.loads(path.read_text())["results"][0]["order_no"] == "FAKE-1"
    assert list(tmp_path.iterdir()) == [path]


def test_log_marks_completion_only_after_execution_ends(tmp_path):
    path = tmp_path / "rebalance.json"
    log = {"state": "running"}
    engine.write_log(path, log, [])
    running = json.loads(path.read_text())
    assert "updated_at" in running and "finished_at" not in running

    log["state"] = "done"
    engine.write_log(path, log, [])
    done = json.loads(path.read_text())
    assert done["finished_at"] == done["updated_at"]


def test_distinct_executions_keep_logs_even_at_same_timestamp(tmp_path, monkeypatch):
    class FrozenDatetime:
        @staticmethod
        def now():
            return datetime(2026, 11, 27, 12, 0, 0)

    monkeypatch.setattr(engine, "datetime", FrozenDatetime)
    first, second = engine.log_path(tmp_path), engine.log_path(tmp_path)
    engine.write_log(first, {"state": "done", "execution": "first"}, [])
    engine.write_log(second, {"state": "done", "execution": "second"}, [])
    assert first != second
    assert json.loads(first.read_text())["execution"] == "first"
    assert json.loads(second.read_text())["execution"] == "second"
