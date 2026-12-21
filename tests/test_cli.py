"""가짜 broker 로 CLI 흐름(계획 → 확인 → 매도 → 체결 대기 → 매수)을 검증합니다."""

import json
from decimal import Decimal as D

import pytest

from kis_rebalancer import __version__, cli
from kis_rebalancer.kis_client import KISError
from kis_rebalancer.models import AccountSnapshot, OpenOrder, OrderResult, Position, Side

HOLDINGS = {
    # symbol: (qty, price, exchange)
    "IEF": (90, "90.24", "NASD"),
    "IAU": (250, "72.34", "AMEX"),  # 초과 보유 → 매도 대상
    "SPYM": (142, "87.10", "AMEX"),
    "VNQ": (48, "96.23", "AMEX"),
    "VGSH": (105, "57.60", "NASD"),
    "ASHR": (100, "29.90", "AMEX"),
}


class FakeBroker:
    is_real = False
    account_label = "TEST-01"

    def __init__(self, cash="100", fill_sells=True):
        self.positions = {s: [q, D(p), ex] for s, (q, p, ex) in HOLDINGS.items()}
        self.cash = D(cash)
        self.fill_sells = fill_sells
        self.orders: list[tuple[Side, str, int, D]] = []
        self.pending: list[OpenOrder] = []

    def snapshot(self, *, cash_reference=None):
        pos = {s: Position(s, s, ex, q, q, p, p) for s, (q, p, ex) in self.positions.items() if q}
        return AccountSnapshot(pos, self.cash)

    def quote(self, symbol, exchange=None):
        q, p, ex = self.positions[symbol]
        return p, ex

    def place_order(self, side, symbol, exchange, qty, limit_price):
        self.orders.append((side, symbol, qty, limit_price))
        no = f"{len(self.orders):04d}"
        pos = self.positions[symbol]
        if side is Side.SELL:
            if self.fill_sells:
                pos[0] -= qty
                self.cash += limit_price * qty
            else:
                self.pending.append(OpenOrder(no, symbol, side, qty, 0, qty, limit_price, exchange))
        else:
            cost = limit_price * qty
            if cost > self.cash:
                return OrderResult(symbol, side, qty, limit_price, False, message="주문가능금액 부족")
            pos[0] += qty
            self.cash -= cost
        return OrderResult(symbol, side, qty, limit_price, True, order_no=no)

    def open_orders(self):
        return list(self.pending)


@pytest.fixture(autouse=True)
def _tty_and_tmp(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "targets.yaml").write_text(
        "targets:\n"
        + "".join(
            f"  - {{symbol: {s}, weight: {w}}}\n"
            for s, w in [("IEF", 0.17), ("IAU", 0.30), ("SPYM", 0.25), ("VNQ", 0.10), ("VGSH", 0.12), ("ASHR", 0.06)]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "market_status_note", lambda now=None: None)


def answer(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr(cli.console, "input", lambda prompt="": next(it))


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as result:
        cli.main(["--version"])
    assert result.value.code == 0
    assert capsys.readouterr().out.strip() == f"Rebalance Kit {__version__}"


def test_plan_places_no_orders():
    b = FakeBroker()
    assert cli.main(["plan"], broker=b) == 0
    assert b.orders == []


def test_execute_cancelled(monkeypatch):
    b = FakeBroker()
    answer(monkeypatch, "no")
    assert cli.main(["execute"], broker=b) == 1
    assert b.orders == []


def test_execute_sells_then_buys(monkeypatch, tmp_path):
    b = FakeBroker()
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == 0
    sides = [o[0] for o in b.orders]
    assert sides[0] is Side.SELL and sides.count(Side.SELL) == 1  # IAU 매도가 먼저
    assert Side.BUY in sides[1:]
    assert b.cash >= 0
    assert list((tmp_path / "logs").glob("rebalance-*.json"))

    # 실행 후에는 모든 종목이 목표 비중 ±0.2%p 안에 있어야 함
    plan = cli.make_plan(b, *cli.load_targets("targets.yaml"), allow_sell=True)
    assert all(abs(r.current_weight - r.target_weight) < D("0.002") for r in plan.rows)


def test_unfilled_sell_asks_again(monkeypatch):
    b = FakeBroker(fill_sells=False)
    answer(monkeypatch, "yes", "no")
    assert cli.main(["execute", "--wait", "0"], broker=b) == 0
    assert [o[0] for o in b.orders] == [Side.SELL]  # 매수는 진행 안 함


def test_aborts_when_open_orders_exist(monkeypatch):
    b = FakeBroker()
    b.pending.append(OpenOrder("9999", "IAU", Side.SELL, 1, 0, 1, D("80"), "AMEX"))
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == 1
    assert b.orders == []


def test_no_sell_mode_only_buys(monkeypatch):
    b = FakeBroker(cash="3000")
    answer(monkeypatch, "yes")
    assert cli.main(["execute", "--no-sell"], broker=b) == 0
    assert b.orders and all(o[0] is Side.BUY for o in b.orders)
    assert b.cash >= 0


def read_execution_log(tmp_path):
    paths = list((tmp_path / "logs").glob("rebalance-*.json"))
    assert len(paths) == 1
    return json.loads(paths[0].read_text(encoding="utf-8"))


@pytest.mark.parametrize("stage", ["fills", "cash"])
@pytest.mark.parametrize("interrupt", [False, True], ids=["api_error", "ctrl_c"])
def test_sell_results_survive_followup_failure(monkeypatch, tmp_path, stage, interrupt):
    class FailingBroker(FakeBroker):
        def fail_after_sell(self):
            # 조회가 실패하기 전부터 접수 결과가 디스크에 있어야 합니다.
            saved = read_execution_log(tmp_path)
            assert saved["state"] == "running"
            assert saved["results"][0]["order_no"] == "0001"
            if interrupt:
                raise KeyboardInterrupt
            raise KISError("TEST", "매도 후 조회 실패")

        def open_orders(self):
            if self.orders and stage == "fills":
                self.fail_after_sell()
            return super().open_orders()

        def snapshot(self, *, cash_reference=None):
            if self.orders and stage == "cash":
                self.fail_after_sell()
            return super().snapshot(cash_reference=cash_reference)

    b = FailingBroker()
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == (130 if interrupt else 3)
    assert [o[0] for o in b.orders] == [Side.SELL]
    saved = read_execution_log(tmp_path)
    assert saved["state"] == ("interrupted" if interrupt else "error")
    assert saved["error"]["type"] == ("KeyboardInterrupt" if interrupt else "KISError")
    assert [(r["side"], r["order_no"], r["ok"]) for r in saved["results"]] == [("sell", "0001", True)]


@pytest.mark.parametrize("prior_orders", [1, 2])
def test_results_saved_before_next_order(monkeypatch, tmp_path, prior_orders):
    class FailingBroker(FakeBroker):
        def place_order(self, side, symbol, exchange, qty, limit_price):
            if len(self.orders) == prior_orders:
                saved = read_execution_log(tmp_path)
                assert [r["order_no"] for r in saved["results"]] == [
                    f"{i:04d}" for i in range(1, prior_orders + 1)
                ]
                raise KISError("TEST", "다음 주문 전 중단")
            return super().place_order(side, symbol, exchange, qty, limit_price)

    b = FailingBroker()
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == 3
    assert len(b.orders) == prior_orders
    saved = read_execution_log(tmp_path)
    assert len(saved["results"]) == prior_orders
    assert saved["state"] == "error"


def test_normal_execution_updates_one_log_without_duplicate_results(monkeypatch, tmp_path):
    b = FakeBroker()
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == 0
    saved = read_execution_log(tmp_path)
    assert saved["state"] == "done"
    assert "pending_order" not in saved
    assert len(saved["results"]) == len(b.orders)
    assert [r["order_no"] for r in saved["results"]] == [f"{i:04d}" for i in range(1, len(b.orders) + 1)]


def test_log_creation_failure_prevents_orders(monkeypatch):
    b = FakeBroker()
    answer(monkeypatch, "yes")

    def fail_write(*args):
        raise OSError("로그를 저장할 수 없음")

    monkeypatch.setattr(cli, "write_log", fail_write)
    with pytest.raises(OSError, match="로그를 저장할 수 없음"):
        cli.main(["execute"], broker=b)
    assert b.orders == []


def test_interrupt_during_order_records_unknown_submission(monkeypatch, tmp_path):
    class InterruptedBroker(FakeBroker):
        def place_order(self, side, symbol, exchange, qty, limit_price):
            saved = read_execution_log(tmp_path)
            assert saved["pending_order"]["symbol"] == symbol
            assert saved["pending_order"]["status"] == "submitting"
            # 증권사에는 접수됐지만 응답을 받기 전에 사용자가 중단한 상황입니다.
            super().place_order(side, symbol, exchange, qty, limit_price)
            raise KeyboardInterrupt

    b = InterruptedBroker()
    answer(monkeypatch, "yes")
    assert cli.main(["execute"], broker=b) == 130
    assert len(b.orders) == 1  # 응답이 없었던 주문을 다시 전송하지 않습니다.
    saved = read_execution_log(tmp_path)
    assert saved["state"] == "interrupted"
    assert saved["results"] == []  # 확인하지 못한 주문을 접수 성공으로 꾸미지 않습니다.
    assert saved["pending_order"] == {
        "symbol": b.orders[0][1],
        "side": "sell",
        "qty": b.orders[0][2],
        "limit_price": str(b.orders[0][3]),
        "exchange": "AMEX",
        "status": "unknown",
    }
