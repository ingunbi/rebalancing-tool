"""rebalance CLI.

    rebalance ui                브라우저 화면 열기 (계획 확인 → 주문까지 화면에서)
    rebalance plan              현재 잔고 기준 리밸런싱 계획만 출력 (주문 안 함)
    rebalance execute           계획 출력 → 'yes' 입력 시 매도 → 체결 대기 → 매수
    rebalance orders            미체결 주문 조회

--demo 를 붙이면 API 키 없이 가짜 계좌로 실행합니다.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import __version__
from .broker import Broker
from .config import ConfigError, load_credentials, load_targets
from .display import render_plan, render_results, usd
from .engine import (
    blocking_orders,
    log_path,
    make_plan,
    market_status_note,
    new_log,
    pending_among,
    place_one,
    write_log,
)
from .engine import refit_buys as _refit_buys
from .kis_client import KISError
from .models import OrderResult, Plan, PlanRow, Settings, Side
from .rebalance import PlanError

__all__ = ["main", "make_plan", "load_targets", "market_status_note"]

console = Console()


# ---------------------------------------------------------------- 명령


def cmd_plan(broker: Broker, targets, settings, args) -> int:
    plan = make_plan(broker, targets, settings, allow_sell=not args.no_sell)
    render_plan(console, plan, title=f"리밸런싱 계획 · {broker.account_label}")
    if not plan.has_trades:
        console.print("[green]목표 비중과 일치합니다. 거래할 내용이 없습니다.[/]")
    else:
        console.print("[dim]계산만 했습니다. 주문하려면 `rebalance execute` 를 실행하세요.[/]")
    return 0


def confirm(broker: Broker, prompt: str) -> bool:
    if not sys.stdin.isatty():
        console.print("[red]대화형 터미널에서만 주문을 실행할 수 있습니다.[/]")
        return False
    env = "[bold red]실전투자[/]" if broker.is_real else "[bold cyan]모의투자[/]"
    console.print(f"\n{env} 계좌 {broker.account_label}")
    answer = console.input(f"{prompt} 진행하려면 [bold]yes[/] 를 입력하세요: ").strip().lower()
    return answer == "yes"


def wait_for_fills(broker: Broker, order_nos: set[str], timeout: float, interval: float = 3.0) -> list:
    """주문번호들이 미체결 목록에서 사라질 때까지 기다립니다. 남은 미체결 주문을 돌려줍니다."""
    deadline = time.monotonic() + timeout
    with console.status("매도 체결 대기 중…") as status:
        while True:
            pending = pending_among(broker, order_nos)
            if not pending or time.monotonic() >= deadline:
                return pending
            status.update(f"매도 체결 대기 중… 미체결 {len(pending)}건")
            time.sleep(interval)


def place(
    broker: Broker,
    rows: list[PlanRow],
    *,
    on_submit: Callable[[PlanRow], None],
    on_result: Callable[[OrderResult], None],
) -> list[OrderResult]:
    results = []
    for r in rows:
        on_submit(r)
        res = place_one(broker, r)
        results.append(res)
        on_result(res)  # 다음 주문이나 화면 출력 전에 접수 결과를 보존합니다.
        mark = "[green]✓[/]" if res.ok else "[red]✗[/]"
        label = "매수" if res.side is Side.BUY else "매도"
        console.print(f"  {mark} {label} {r.symbol} {abs(r.trade_qty)}주 @ {usd(r.limit_price)}  {res.order_no or res.message}")
    return results


def cmd_execute(broker: Broker, targets, settings, args) -> int:
    plan = make_plan(broker, targets, settings, allow_sell=not args.no_sell)
    render_plan(console, plan, title=f"리밸런싱 계획 · {broker.account_label}")
    if not plan.has_trades:
        console.print("[green]목표 비중과 일치합니다. 거래할 내용이 없습니다.[/]")
        return 0

    if note := market_status_note():
        console.print(f"[yellow]⚠ {note}[/]")

    existing = blocking_orders(broker, plan)
    if existing:
        console.print("[red]리밸런싱 대상 종목에 미체결 주문이 있어서 중단합니다. 중복 주문을 막기 위해서입니다.[/]")
        render_open_orders(existing)
        console.print("HTS/MTS 에서 정리한 뒤 다시 실행하세요.")
        return 1

    if not confirm(broker, f"매도 {len(plan.sells)}건, 매수 {len(plan.buys)}건을 지정가로 주문합니다."):
        console.print("취소했습니다. 주문하지 않았습니다.")
        return 1

    results: list[OrderResult] = []
    log = new_log(plan, interface="cli", state="running")
    path = log_path()
    write_log(path, log, results)  # 기록을 만들 수 없는 경우 첫 주문 전에 중단합니다.

    def record_submission(row: PlanRow) -> None:
        log["pending_order"] = {
            "symbol": row.symbol,
            "side": row.side.value,
            "qty": abs(row.trade_qty),
            "limit_price": str(row.limit_price),
            "exchange": row.exchange,
            "status": "submitting",
        }
        write_log(path, log, results)

    def record_result(result: OrderResult) -> None:
        results.append(result)
        log.pop("pending_order", None)
        write_log(path, log, results)

    try:
        if plan.sells:
            console.print("\n[bold]1) 매도 주문[/]")
            sell_results = place(broker, plan.sells, on_submit=record_submission, on_result=record_result)
            placed = {r.order_no for r in sell_results if r.ok and r.order_no}

            if plan.buys and placed:
                pending = wait_for_fills(broker, placed, args.wait)
                if pending:
                    console.print(f"[yellow]⚠ {args.wait:.0f}초 안에 매도 {len(pending)}건이 체결되지 않았습니다.[/]")
                    render_open_orders(pending)
                    if not confirm(broker, "매도가 다 체결되지 않았지만, 지금 주문 가능한 현금 안에서 매수를 진행합니다."):
                        console.print("매수를 진행하지 않았습니다. 매도 주문은 접수된 상태입니다.")
                        return finish(results, log, path)

        if plan.buys:
            console.print("\n[bold]2) 매수 주문[/]")
            buys = refit_buys(broker, plan, settings)
            if buys:
                place(broker, buys, on_submit=record_submission, on_result=record_result)
            else:
                console.print("[yellow]주문 가능한 현금이 부족해서 매수할 수 있는 종목이 없습니다.[/]")

        return finish(results, log, path)
    except (Exception, KeyboardInterrupt) as exc:
        log["state"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        log["error"] = {"type": type(exc).__name__, "message": str(exc)}
        if "pending_order" in log:
            log["pending_order"]["status"] = "unknown"
        try:
            write_log(path, log, results)
        except OSError as log_error:
            console.print(f"[red]주문 기록을 갱신하지 못했습니다: {log_error}[/]")
        console.print(f"[dim]주문 기록: {path}[/]")
        console.print("[yellow]이미 접수된 주문이 있을 수 있습니다. 체결 여부를 HTS/MTS 에서 확인하세요.[/]")
        raise


def refit_buys(broker: Broker, plan: Plan, settings: Settings) -> list[PlanRow]:
    buys, cash, changes = _refit_buys(broker, plan, settings)
    console.print(f"  주문 가능 현금 {usd(cash)}")
    for c in changes:
        console.print(f"  [yellow]{c.symbol} 매수 {c.before}주 → {c.after}주 (현금 부족)[/]")
    return buys


def finish(results: list[OrderResult], log: dict, path: Path) -> int:
    log["state"] = "done"
    write_log(path, log, results)
    console.print()
    render_results(console, results)
    console.print(f"[dim]주문 기록: {path}[/]")
    console.print("[dim]체결 여부는 `rebalance orders` 또는 HTS/MTS 에서 확인하세요.[/]")
    return 0 if all(r.ok for r in results) else 1


def render_open_orders(orders) -> None:
    t = Table(header_style="bold")
    for col in ["주문번호", "구분", "종목", "주문수량", "체결", "미체결", "주문가"]:
        t.add_column(col)
    for o in orders:
        side = "[green]매수[/]" if o.side is Side.BUY else "[red]매도[/]"
        t.add_row(o.order_no, side, o.symbol, str(o.qty), str(o.filled_qty), str(o.remaining_qty), usd(o.price))
    console.print(t)


def cmd_orders(broker: Broker, targets, settings, args) -> int:
    orders = broker.open_orders()
    if not orders:
        console.print("미체결 주문이 없습니다.")
    else:
        render_open_orders(orders)
    return 0


def cmd_ui(args) -> int:
    from .web import serve

    return serve(
        targets_path=args.targets,
        env_file=args.env_file,
        demo=args.demo,
        port=args.port,
        open_browser=not args.no_browser,
        public_origin=args.public_origin,
        require_password=args.require_password,
    )


# ---------------------------------------------------------------- 진입점


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rebalance", description="한국투자증권 미국주식 리밸런싱")
    p.add_argument("--version", action="version", version=f"Rebalance Kit {__version__}")
    p.add_argument("--targets", default="targets.yaml", help="목표 비중 파일 (기본: targets.yaml)")
    p.add_argument("--env-file", default=".env", help="API 인증 정보 파일 (기본: .env)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--demo", action="store_true", help="API 키 없이 가짜 계좌로 실행 (실제 주문 없음)")
    sub = p.add_subparsers(dest="command", required=True)

    su = sub.add_parser("ui", parents=[common], help="브라우저 화면 열기")
    su.add_argument("--port", type=int, default=8765, help="화면 주소 포트 (기본 8765)")
    su.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    su.add_argument("--public-origin", help="허용할 외부 HTTPS 주소 (예: https://host.ts.net, 비밀번호 필수)")
    su.add_argument("--require-password", action="store_true", help=".web-auth.json이 없거나 잘못되면 서버를 시작하지 않음")

    sp = sub.add_parser("plan", parents=[common], help="리밸런싱 계획만 계산 (주문 안 함)")
    sp.add_argument("--no-sell", action="store_true", help="매도 없이 현금으로 매수만")
    sp.set_defaults(func=cmd_plan)

    se = sub.add_parser("execute", parents=[common], help="계획 확인 후 주문 실행")
    se.add_argument("--no-sell", action="store_true", help="매도 없이 현금으로 매수만")
    se.add_argument("--wait", type=float, default=60, help="매도 체결을 기다릴 최대 시간(초), 기본 60")
    se.set_defaults(func=cmd_execute)

    so = sub.add_parser("orders", parents=[common], help="미체결 주문 조회")
    so.set_defaults(func=cmd_orders)
    return p


def main(argv: list[str] | None = None, broker: Broker | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "ui":
        return cmd_ui(args)
    try:
        targets, settings = load_targets(args.targets)
        if broker is None and args.demo:
            from .demo import DemoBroker

            broker = DemoBroker()
        if broker is None:
            from .kis import KISOverseasBroker  # 테스트에서는 가짜 broker 주입

            broker = KISOverseasBroker(load_credentials(args.env_file), cash_source=settings.cash_source)
        return args.func(broker, targets, settings, args)
    except (ConfigError, PlanError) as e:
        console.print(f"[red]오류:[/] {e}")
        return 2
    except KISError as e:
        console.print(f"[red]한국투자증권 API 오류:[/] {e}")
        return 3
    except KeyboardInterrupt:
        console.print("\n중단했습니다.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
