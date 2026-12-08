"""터미널 출력 (rich)."""

from __future__ import annotations

from decimal import Decimal

from rich.console import Console
from rich.table import Table

from .models import OrderResult, Plan, Side


def usd(x: Decimal | None, places: int = 2) -> str:
    if x is None:
        return "-"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.{places}f}"


def pct(x: Decimal) -> str:
    return f"{x * 100:.2f}%"


def render_plan(console: Console, plan: Plan, *, title: str = "리밸런싱 계획") -> None:
    t = Table(title=title, title_justify="left", header_style="bold", show_footer=False)
    for col, kw in [
        ("분류", {}),
        ("종목", {"style": "bold"}),
        ("현재가", {"justify": "right"}),
        ("보유", {"justify": "right"}),
        ("현재비중", {"justify": "right"}),
        ("목표비중", {"justify": "right"}),
        ("목표수량", {"justify": "right"}),
        ("거래", {"justify": "right"}),
        ("지정가", {"justify": "right"}),
        ("거래금액", {"justify": "right"}),
        ("거래후비중", {"justify": "right"}),
        ("비고", {"style": "dim"}),
    ]:
        t.add_column(col, **kw)

    for r in plan.rows:
        if r.side is Side.BUY:
            trade = f"[green]매수 {r.trade_qty}[/]"
        elif r.side is Side.SELL:
            trade = f"[red]매도 {-r.trade_qty}[/]"
        else:
            trade = "[dim]-[/]"
        t.add_row(
            r.label,
            r.symbol,
            usd(r.price),
            f"{r.qty:,}",
            pct(r.current_weight),
            pct(r.target_weight),
            f"{r.target_qty:,}",
            trade,
            usd(r.limit_price) if r.trade_qty else "",
            usd(r.trade_amount) if r.trade_qty else "",
            pct(plan.post_weight(r)),
            r.note,
        )
    console.print(t)

    cash_now = plan.cash / plan.total_value if plan.total_value else Decimal(0)
    cash_after = plan.est_cash_after / plan.total_value if plan.total_value else Decimal(0)
    console.print(
        f"총평가액(관리 대상) [bold]{usd(plan.total_value)}[/]  ·  "
        f"현금 {usd(plan.cash)} ({pct(cash_now)}, 목표 {pct(plan.cash_target_weight)})  ·  "
        f"거래 후 예상 현금 {usd(plan.est_cash_after)} ({pct(cash_after)})"
    )
    if plan.sells or plan.buys:
        sell_amt = sum((r.trade_amount for r in plan.sells), Decimal(0))
        buy_amt = sum((r.trade_amount for r in plan.buys), Decimal(0))
        console.print(
            f"매도 {len(plan.sells)}건 {usd(sell_amt)}  ·  매수 {len(plan.buys)}건 {usd(buy_amt)}  "
            "[dim](지정가 기준, 수수료 제외)[/]"
        )
    if plan.cash_note:
        console.print(f"[dim]{plan.cash_note}[/]")
    if plan.ignored:
        names = ", ".join(f"{p.symbol} {p.qty}주" for p in plan.ignored)
        console.print(f"[dim]목표에 없는 보유 종목(계산에서 제외): {names}[/]")
    for w in plan.warnings:
        console.print(f"[yellow]⚠ {w}[/]")


def render_results(console: Console, results: list[OrderResult]) -> None:
    if not results:
        return
    t = Table(title="주문 결과", title_justify="left", header_style="bold")
    for col in ["구분", "종목", "수량", "지정가", "결과", "주문번호 / 메시지"]:
        t.add_column(col)
    for r in results:
        side = "[green]매수[/]" if r.side is Side.BUY else "[red]매도[/]"
        status = "[green]접수[/]" if r.ok else "[red]실패[/]"
        t.add_row(side, r.symbol, str(r.qty), usd(r.limit_price), status, r.order_no or r.message)
    console.print(t)
