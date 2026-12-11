"""한국투자증권 해외(미국)주식 API → Broker 인터페이스.

참고: github.com/koreainvestment/open-trading-api  examples_llm/overseas_stock/*
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import requests

from .config import ConfigError, Credentials
from .fills import order_date
from .kis_client import KISClient, KISError
from .models import AccountSnapshot, ChangeTarget, OpenOrder, OrderResult, Position, Side, Target

US_EXCHANGES = ("NASD", "NYSE", "AMEX")
# 주문/잔고용 코드 → 시세용 코드
QUOTE_CODE = {"NASD": "NAS", "NYSE": "NYS", "AMEX": "AMS"}
_NORMALIZE = {"NAS": "NASD", "NASD": "NASD", "NYS": "NYSE", "NYSE": "NYSE", "AMS": "AMEX", "AMEX": "AMEX"}

TR = {
    "real": {
        "balance": "TTTS3012R",
        "present_balance": "CTRP6504R",
        "psamount": "TTTS3007R",
        "buy": "TTTT1002U",
        "sell": "TTTT1006U",
        "nccs": "TTTS3018R",
        "ccnl": "TTTS3035R",
    },
    "mock": {
        "balance": "VTTS3012R",
        "present_balance": "VTRP6504R",
        "psamount": "VTTS3007R",
        "buy": "VTTT1002U",
        # 공식 문서는 VTTT1001U, 샘플 코드의 자동 변환은 VTTT1006U. 문서 값을 기본으로 쓰고,
        # 모의투자 매도가 TR ID 오류로 거부되면 .env 에 KIS_MOCK_SELL_TR_ID=VTTT1006U 를 넣으세요.
        "sell": "VTTT1001U",
        "nccs": "VTTS3018R",
        "ccnl": "VTTS3035R",
    },
}
PRICE_TR = "HHDFS00000300"  # 실전·모의 공통

PATH = {
    "balance": "/uapi/overseas-stock/v1/trading/inquire-balance",
    "present_balance": "/uapi/overseas-stock/v1/trading/inquire-present-balance",
    "psamount": "/uapi/overseas-stock/v1/trading/inquire-psamount",
    "order": "/uapi/overseas-stock/v1/trading/order",
    "nccs": "/uapi/overseas-stock/v1/trading/inquire-nccs",
    "ccnl": "/uapi/overseas-stock/v1/trading/inquire-ccnl",
    "price": "/uapi/overseas-price/v1/quotations/price",
}


def _d(x, default: str = "0") -> Decimal:
    try:
        s = str(x).strip().replace(",", "")
        return Decimal(s) if s else Decimal(default)
    except (InvalidOperation, TypeError):
        return Decimal(default)


def _qty(x) -> int:
    return int(_d(x))  # 소수점 이하는 버림


def format_price(p: Decimal) -> str:
    return f"{p:.2f}" if p >= 1 else f"{p:.4f}"


class KISOverseasBroker:
    def __init__(self, creds: Credentials, *, cash_source: str = "usd", client: KISClient | None = None):
        self.creds = creds
        self.client = client or KISClient(creds)
        self.tr = dict(TR[creds.env])
        if not creds.is_real and os.getenv("KIS_MOCK_SELL_TR_ID"):
            self.tr["sell"] = os.environ["KIS_MOCK_SELL_TR_ID"].strip()
        self.cash_source = cash_source  # usd | usd+krw
        # 가격은 저장하지 않고, 판별한 거래소만 재사용합니다.
        self._exchange_cache: dict[str, str] = {}

    # Broker 속성
    @property
    def is_real(self) -> bool:
        return self.creds.is_real

    @property
    def account_label(self) -> str:
        return self.creds.masked_account

    def _acct(self) -> dict[str, str]:
        return {"CANO": self.creds.account_no, "ACNT_PRDT_CD": self.creds.product_code}

    # ------------------------------------------------------------ 잔고

    def positions(self) -> dict[str, Position]:
        # 실전: NASD = 미국 전체 / 모의: NASD = 나스닥만 → 거래소별로 따로 조회
        exchanges = ("NASD",) if self.is_real else US_EXCHANGES
        positions: dict[str, Position] = {}
        for ex in exchanges:
            rows, _ = self.client.get_all(
                PATH["balance"],
                self.tr["balance"],
                {**self._acct(), "OVRS_EXCG_CD": ex, "TR_CRCY_CD": "USD", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""},
            )
            for r in rows:
                symbol = str(r.get("ovrs_pdno", "")).strip().upper()
                qty = _qty(r.get("ovrs_cblc_qty"))
                if not symbol or qty <= 0:
                    continue
                exchange = _NORMALIZE.get(str(r.get("ovrs_excg_cd", "")).strip().upper(), ex)
                positions[symbol] = Position(
                    symbol=symbol,
                    name=str(r.get("ovrs_item_name") or symbol).strip(),
                    exchange=exchange,
                    qty=qty,
                    orderable_qty=_qty(r.get("ord_psbl_qty", qty)),
                    avg_price=_d(r.get("pchs_avg_pric")),
                    price=_d(r.get("now_pric2")),
                )
        return positions

    def _usd_present_balance(self) -> dict:
        data, _ = self.client.request(
            "GET",
            PATH["present_balance"],
            self.tr["present_balance"],
            params={**self._acct(), "WCRC_FRCR_DVSN_CD": "02", "NATN_CD": "840", "TR_MKET_CD": "00", "INQR_DVSN_CD": "00"},
        )
        rows = data.get("output2") or []
        for r in rows if isinstance(rows, list) else [rows]:
            if isinstance(r, dict) and str(r.get("crcy_cd", "")).strip().upper() == "USD":
                return r
        return {}

    def usd_deposit(self) -> Decimal | None:
        """외화예수금(USD). 체결기준현재잔고 output2 의 통화별 행에서 찾습니다."""
        row = self._usd_present_balance()
        return _d(row.get("frcr_dncl_amt_2")) if row else None

    def usd_krw_valuation_rate(self) -> Decimal | None:
        rate = _d(self._usd_present_balance().get("frst_bltn_exrt"), default="NaN")
        return rate if rate.is_finite() and rate > 0 else None

    def usd_krw_daily_rates(self, start: date, end: date) -> dict[date, Decimal]:
        """한투 해외시세의 원/달러 일별 종가. 한 요청당 100건 이하로 조회합니다."""
        rates = {}
        while start <= end:
            last = min(start + timedelta(days=89), end)
            data, _ = self.client.request(
                "GET", "/uapi/overseas-price/v1/quotations/inquire-daily-chartprice", "FHKST03030100",
                params={"FID_COND_MRKT_DIV_CODE": "X", "FID_INPUT_ISCD": "FX@KRWKFTC",
                        "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": last.strftime("%Y%m%d"),
                        "FID_PERIOD_DIV_CODE": "D"},
            )
            for row in data.get("output2") or []:
                rate = _d(row.get("ovrs_nmix_prpr"), default="NaN")
                try:
                    day = datetime.strptime(row.get("stck_bsop_date", ""), "%Y%m%d").date()
                except (TypeError, ValueError):
                    continue
                if start <= day <= last and rate.is_finite() and rate > 0:
                    rates[day] = rate
            start = last + timedelta(days=1)
        return rates

    def _buying_power_fields(self, symbol: str, exchange: str, price: Decimal) -> dict:
        data, _ = self.client.request(
            "GET",
            PATH["psamount"],
            self.tr["psamount"],
            params={**self._acct(), "OVRS_EXCG_CD": exchange, "OVRS_ORD_UNPR": format_price(price), "ITEM_CD": symbol},
        )
        return data.get("output") or {}

    def buying_power(self, symbol: str, exchange: str, price: Decimal) -> dict[str, Decimal]:
        """Read the separate foreign-currency, FX and sell reuse balances."""
        out = self._buying_power_fields(symbol, exchange, price)
        return {
            "usd": _d(out.get("ord_psbl_frcr_amt")),
            "with_krw": _d(out.get("echm_af_ord_psbl_amt")),
            "sell_reuse": _d(out.get("sll_ruse_psbl_amt")),
        }

    def overseas_buying_power_usd(self, symbol: str, exchange: str, price: Decimal) -> Decimal:
        """Use the broker's total overseas purchasing power without adding balances together."""
        out = self._buying_power_fields(symbol, exchange, price)
        amount = _d(out.get("ovrs_ord_psbl_amt"), default="NaN")
        if out.get("tr_crcy_cd") != "USD" or not amount.is_finite() or amount < 0:
            raise KISError("BUYING_POWER", "한투의 USD 해외주문가능금액을 확인할 수 없습니다.")
        return amount

    def snapshot(self, *, cash_reference: Target | None = None) -> AccountSnapshot:
        positions = self.positions()
        notes: list[str] = []
        cash: Decimal | None = None

        ref = next((pos for pos in positions.values() if pos.price > 0), None)
        bp = None
        if ref is not None:
            bp = self.buying_power(ref.symbol, ref.exchange, ref.price)
        elif cash_reference is not None:
            # 새 계좌나 전량 매도 직후에도 목표 종목으로 주문가능금액을 조회합니다.
            price, exchange = self.quote(cash_reference.symbol, cash_reference.exchange)
            bp = self.buying_power(cash_reference.symbol, exchange, price)
        elif self.cash_source == "usd+krw":
            raise KISError("CASH_REFERENCE", "원화 환전 포함 주문가능금액을 조회하려면 목표 종목이 필요합니다.")
        if bp is not None:
            if self.cash_source == "usd+krw":
                cash = bp["with_krw"]
                notes.append(f"현금 = 원화 환전 포함 주문가능금액 ${bp['with_krw']:,.2f} (USD만 ${bp['usd']:,.2f})")
            else:
                cash = bp["usd"]
                notes.append(f"현금 = USD 주문가능금액 ${bp['usd']:,.2f} (원화 환전 포함 시 ${bp['with_krw']:,.2f})")
        if cash is None:
            deposit = self.usd_deposit()
            cash = deposit or Decimal("0")
            notes.append(f"현금 = USD 예수금 ${cash:,.2f}")
        return AccountSnapshot(positions, cash, cash_note=" · ".join(notes))

    # ------------------------------------------------------------ 시세

    def _price(self, symbol: str, exchange: str) -> Decimal:
        data, _ = self.client.request(
            "GET", PATH["price"], PRICE_TR, params={"AUTH": "", "EXCD": QUOTE_CODE[exchange], "SYMB": symbol}
        )
        return _d((data.get("output") or {}).get("last"))

    def quote(self, symbol: str, exchange: str | None = None) -> tuple[Decimal, str]:
        symbol = symbol.upper()
        if exchange:
            candidates = [_NORMALIZE[exchange.upper()]]
        else:
            cached = self._exchange_cache.get(symbol)
            candidates = ([cached] if cached else []) + [ex for ex in US_EXCHANGES if ex != cached]
        for ex in candidates:
            price = self._price(symbol, ex)
            if price > 0:
                self._exchange_cache[symbol] = ex
                return price, ex
        where = exchange or "NASD/NYSE/AMEX"
        raise KISError("NOPRICE", f"{symbol} 현재가를 {where} 에서 찾지 못했습니다.")

    # ------------------------------------------------------------ 주문

    def place_order(self, side: Side, symbol: str, exchange: str, qty: int, limit_price: Decimal) -> OrderResult:
        body = {
            **self._acct(),
            "OVRS_EXCG_CD": exchange,
            "PDNO": symbol,
            "ORD_QTY": str(int(qty)),
            "OVRS_ORD_UNPR": format_price(limit_price),
            "CTAC_TLNO": "",
            "MGCO_APTM_ODNO": "",
            "SLL_TYPE": "00" if side is Side.SELL else "",
            "ORD_SVR_DVSN_CD": "0",
            "ORD_DVSN": "00",  # 지정가 (모의투자는 지정가만 가능)
        }
        tr_id = self.tr["sell" if side is Side.SELL else "buy"]
        try:
            data, _ = self.client.request("POST", PATH["order"], tr_id, body=body)
        except KISError as e:
            return OrderResult(symbol, side, qty, limit_price, False, message=str(e))
        except requests.RequestException as e:
            # 응답을 못 받았을 뿐 주문은 접수됐을 수도 있음 → 재시도하지 말고 확인하게 함
            return OrderResult(
                symbol, side, qty, limit_price, False,
                message=f"응답 없음({type(e).__name__}). 주문 접수 여부를 HTS/MTS 에서 꼭 확인하세요.",
            )
        out = data.get("output") or {}
        return OrderResult(symbol, side, qty, limit_price, True, order_no=str(out.get("ODNO", "")).strip())

    # ------------------------------------------------------------ 미체결

    def change_target(self, order_no, symbol, date) -> ChangeTarget:
        matches = [order for order in self.open_orders()
                   if (order.order_no, order.symbol, order.date) == (order_no, symbol, date)]
        if len(matches) != 1 or matches[0].exchange not in US_EXCHANGES:
            raise ConfigError('정정·취소할 수 있는 미국주식 주문을 찾지 못했습니다. 미체결 목록을 새로고침해 주세요.')
        order = matches[0]
        return ChangeTarget(order.order_no, order.symbol, order.side.value, order.remaining_qty,
                            order.price, order.date, order.exchange)

    def best_quote(self, symbol: str, exchange: str) -> dict:
        # 공식 예제 overseas_stock/inquire_asking_price: 1호가는 output2에 있습니다.
        data, _ = self.client.request(
            "GET", "/uapi/overseas-price/v1/quotations/inquire-asking-price", "HHDFS76200100",
            params={"AUTH": "", "EXCD": QUOTE_CODE[_NORMALIZE[exchange.upper()]], "SYMB": symbol},
        )
        out = data.get("output2") or {}
        if isinstance(out, list):
            out = out[0] if out else {}
        return {"bid": out.get("pbid1"), "bid_qty": out.get("vbid1"),
                "ask": out.get("pask1"), "ask_qty": out.get("vask1")}

    def change_order(self, order: ChangeTarget, price: Decimal | None) -> str:
        data, _ = self.client.request(
            'POST', '/uapi/overseas-stock/v1/trading/order-rvsecncl', 'TTTT1004U' if self.is_real else 'VTTT1004U',
            body={**self._acct(), 'OVRS_EXCG_CD': order.exchange, 'PDNO': order.symbol,
                  'ORGN_ODNO': order.order_no, 'RVSE_CNCL_DVSN_CD': '01' if price is not None else '02',
                  'ORD_QTY': str(order.qty), 'OVRS_ORD_UNPR': format_price(price) if price is not None else '0',
                  'MGCO_APTM_ODNO': '', 'ORD_SVR_DVSN_CD': '0'},
            retry=False,
        )
        receipt = str((data.get('output') or {}).get('ODNO') or '').strip()
        if not receipt:
            raise ValueError('Missing order change receipt')
        return receipt

    def open_orders(self) -> list[OpenOrder]:
        try:
            return self._open_orders_nccs()
        except KISError:
            if self.is_real:
                raise
            # 모의투자에서 미체결내역 API 가 막혀 있으면 주문체결내역에서 미체결 수량 > 0 인 것만 추립니다.
            return self._open_orders_ccnl()

    def _open_orders_nccs(self) -> list[OpenOrder]:
        exchanges = ("NASD",) if self.is_real else US_EXCHANGES
        orders: dict[tuple, OpenOrder] = {}
        for ex in exchanges:
            rows, _ = self.client.get_all(
                PATH["nccs"],
                self.tr["nccs"],
                {**self._acct(), "OVRS_EXCG_CD": ex, "SORT_SQN": "DS", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""},
                list_key="output",
            )
            for r in rows:
                o = _open_order(r, ex)
                if o and o.remaining_qty > 0:
                    orders[o.date, r.get("ord_gno_brno"), o.order_no, o.symbol, o.side] = o
        return list(orders.values())

    def _open_orders_ccnl(self) -> list[OpenOrder]:
        today = datetime.now(ZoneInfo("America/New_York")).date()
        params = {
            **self._acct(),
            "PDNO": "" if not self.is_real else "%",
            "ORD_STRT_DT": f"{today - timedelta(days=1):%Y%m%d}",
            "ORD_END_DT": f"{today:%Y%m%d}",
            "SLL_BUY_DVSN": "00",
            "CCLD_NCCS_DVSN": "00",
            "OVRS_EXCG_CD": "" if not self.is_real else "%",
            "SORT_SQN": "DS",
            "ORD_DT": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        }
        rows, _ = self.client.get_all(PATH["ccnl"], self.tr["ccnl"], params, list_key="output")
        orders = [_open_order(r, "") for r in rows]
        return [o for o in orders if o and o.remaining_qty > 0]


def _open_order(r: dict, default_exchange: str) -> OpenOrder | None:
    order_no = str(r.get("odno", "")).strip()
    if not order_no:
        return None
    return OpenOrder(
        order_no=order_no,
        symbol=str(r.get("pdno", "")).strip().upper(),
        side=Side.SELL if str(r.get("sll_buy_dvsn_cd", "")) == "01" else Side.BUY,
        qty=_qty(r.get("ft_ord_qty")),
        filled_qty=_qty(r.get("ft_ccld_qty")),
        remaining_qty=_qty(r.get("nccs_qty")),
        price=_d(r.get("ft_ord_unpr3")),
        exchange=_NORMALIZE.get(str(r.get("ovrs_excg_cd", "")).strip().upper(), default_exchange),
        date=order_date(r.get("ord_dt")),
        time=str(r.get("ord_tmd") or "").strip(),
    )
