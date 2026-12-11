"""국내주식·연금저축·IRP·ISA 계좌 정보, 잔고 및 시세 조회.

공식 예제:
https://github.com/koreainvestment/open-trading-api/tree/main/examples_llm/domestic_stock/inquire_balance
https://github.com/koreainvestment/open-trading-api/tree/main/examples_llm/domestic_stock/pension_inquire_balance
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from .config import (
    LINKED_ACCOUNTS, AccountConnection, ConfigError, Credentials, account_connection_credentials, linked_account_fields,
    load_domestic_credentials as load_credentials, load_linked_credentials, read_account_connection,
    read_account_credentials, save_account_credentials, save_reconnected_credentials,
)
from .kis_client import KISClient, KISError
from .demo import DemoDomesticBroker

BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
BALANCE_TR = {"real": "TTTC8434R", "mock": "VTTC8434R"}
# 퇴직연금 잔고조회[v1_국내주식-036]: 실전 전용, 주식·ETF·ETN만 조회됩니다.
PENSION_BALANCE_PATH = "/uapi/domestic-stock/v1/trading/pension/inquire-balance"
PENSION_BALANCE_TR = "TTTC2208R"
KST = ZoneInfo("Asia/Seoul")
ACCOUNT_KINDS = ("domestic", "pension", "irp", "isa")
TITLES = {
    "domestic": "한국투자 국내주식",
    "pension": "한국투자 연금저축",
    "irp": "한국투자 퇴직연금 IRP",
    "isa": "한국투자 ISA",
}


def _number(row: dict, key: str) -> Decimal | None:
    raw = row.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        if isinstance(raw, bool):
            raise InvalidOperation
        value = Decimal(str(raw).strip().replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise KISError("INVALID_RESPONSE", f"국내 잔고의 {key} 값을 읽을 수 없습니다.") from exc
    if not value.is_finite():
        raise KISError("INVALID_RESPONSE", f"국내 잔고의 {key} 값이 유효하지 않습니다.")
    return value


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _items(value, key: str) -> list[dict]:
    if value is None:
        return []
    rows = [value] if isinstance(value, dict) else value
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise KISError("INVALID_RESPONSE", f"국내 잔고의 {key} 응답 형식이 올바르지 않습니다.")
    return rows


def _sum_known(rows: list[dict], key: str) -> Decimal | None:
    values = [row[key] for row in rows]
    if any(value is None for value in values):
        return None
    return sum((Decimal(value) for value in values), Decimal("0"))


def _position(raw: dict) -> dict | None:
    quantity = _number(raw, "hldg_qty")
    # API가 당일 전량 매도한 종목을 수량 0으로 포함할 수 있습니다.
    if quantity == 0 or (quantity is None and not str(raw.get("pdno") or "").strip()):
        return None
    if quantity is None or quantity < 0:
        raise KISError("INVALID_RESPONSE", "국내 잔고의 보유수량이 올바르지 않습니다.")
    symbol = str(raw.get("pdno") or "").strip()
    if not symbol:
        raise KISError("INVALID_RESPONSE", "국내 잔고의 종목코드가 비어 있습니다.")
    price = _number(raw, "prpr")
    avg_price = _number(raw, "pchs_avg_pric")
    value = _number(raw, "evlu_amt")
    purchase = _number(raw, "pchs_amt")
    pnl = _number(raw, "evlu_pfls_amt")
    pnl_pct = _number(raw, "evlu_pfls_rt")
    if pnl_pct is None:
        pnl_pct = _number(raw, "evlu_erng_rt")  # 퇴직연금 잔고 응답의 평가수익율
    if value is None and price is not None:
        value = price * quantity
    if purchase is None and avg_price is not None:
        purchase = avg_price * quantity
    if pnl is None and value is not None and purchase is not None:
        pnl = value - purchase
    if pnl_pct is None and pnl is not None and purchase is not None and purchase > 0:
        pnl_pct = pnl / purchase * 100
    return {
        "symbol": symbol,
        "name": str(raw.get("prdt_name") or symbol).strip(),
        "qty": _text(quantity),
        "avg_price": _text(avg_price),
        "price": _text(price),
        "value": _text(value),
        "purchase_value": _text(purchase),
        "pnl": _text(pnl),
        "pnl_pct": _text(pnl_pct),
    }


def _totals(raw: dict, holdings: list[dict]) -> dict:
    def value_or_sum(api_key: str, holding_key: str) -> Decimal | None:
        amount = _number(raw, api_key)
        return amount if amount is not None else _sum_known(holdings, holding_key)

    holdings_value = _number(raw, "evlu_amt_smtl_amt")
    if holdings_value is None:
        holdings_value = value_or_sum("scts_evlu_amt", "value")  # 퇴직연금: 유가평가금액
    purchase = value_or_sum("pchs_amt_smtl_amt", "purchase_value")
    pnl = value_or_sum("evlu_pfls_smtl_amt", "pnl")
    pnl_pct = pnl / purchase * 100 if pnl is not None and purchase is not None and purchase > 0 else None
    return {
        "holdings_value": _text(holdings_value),
        "total_value": _text(_number(raw, "tot_evlu_amt")),
        "purchase_value": _text(purchase),
        "pnl": _text(pnl),
        "pnl_pct": _text(pnl_pct),
        "deposit": _text(_number(raw, "dnca_tot_amt")),
        "cash_d1": _text(_number(raw, "nxdy_excc_amt")),
        "cash_d2": _text(_number(raw, "prvs_rcdl_excc_amt")),
        # 예수금이나 정산 예상 현금을 주문가능현금으로 바꿔 표시하지 않습니다.
        "orderable_cash": None,
    }


def settlement_cash(totals: dict) -> str | None:
    """체결 반영 보유 종목과 함께 계산할 D+2 정산예수금."""
    if "cash_d2" not in totals:
        return totals.get("deposit")
    if totals["cash_d2"] is not None:
        return totals["cash_d2"]
    # 일부 응답은 D+2를 생략합니다. 증권사 평가 합계로 검산되는 예수금만 사용합니다.
    deposit, holdings, value = (_number(totals, key) for key in ("deposit", "holdings_value", "total_value"))
    if deposit is not None and holdings is not None and value == deposit + holdings:
        return _text(deposit)
    return None


def _merge_positions(rows: list[dict]) -> dict:
    """같은 종목의 잔고구분별 행(예: 퇴직연금 적립금 구분)을 한 줄로 합칩니다."""
    first = rows[0]
    if len(rows) == 1:
        return first

    def total(key: str) -> Decimal | None:
        return _sum_known(rows, key)

    quantity = total("qty")
    purchase = total("purchase_value")
    pnl = total("pnl")
    avg_price = purchase / quantity if purchase is not None and quantity else None
    pnl_pct = pnl / purchase * 100 if pnl is not None and purchase is not None and purchase > 0 else None
    return {
        **first,
        "qty": _text(quantity),
        "avg_price": _text(avg_price),
        "value": _text(total("value")),
        "purchase_value": _text(purchase),
        "pnl": _text(pnl),
        "pnl_pct": _text(pnl_pct),
    }


class DomesticBalanceReader:
    """인증된 계좌의 국내 잔고만 읽는 작은 어댑터 (주식잔고조회)."""

    path = BALANCE_PATH
    label = "국내 잔고"

    def __init__(self, credentials: Credentials, *, client: KISClient | None = None, max_pages: int = 20):
        if max_pages < 1:
            raise ValueError("max_pages must be positive")
        self.credentials = credentials
        self.client = client or KISClient(credentials)
        self.max_pages = max_pages

    def tr_id(self) -> str:
        return BALANCE_TR[self.credentials.env]

    def params(self) -> dict:
        return {
            "CANO": self.credentials.account_no,
            "ACNT_PRDT_CD": self.credentials.product_code,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",  # 종목별; 대출일별 중복 행을 만들지 않습니다.
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }

    def row_key(self, raw: dict, row: dict) -> tuple:
        return (row["symbol"],)

    def read(self) -> tuple[list[dict], dict]:
        params = self.params()
        groups: dict[str, list[dict]] = {}
        keys = set()
        summary = None
        seen_cursors = set()
        continuation = ""
        for _ in range(self.max_pages):
            data, headers = self.client.request(
                "GET", self.path, self.tr_id(),
                params=dict(params), tr_cont=continuation,
            )
            if "output1" not in data:
                raise KISError("INVALID_RESPONSE", f"{self.label}의 종목 목록이 누락되었습니다.")
            for raw in _items(data.get("output1"), "output1"):
                row = _position(raw)
                if row is None:
                    continue
                key = self.row_key(raw, row)
                if key in keys:
                    raise KISError("INCOMPLETE_BALANCE", f"{self.label} 연속조회에 중복 종목이 있어 합계를 표시하지 않습니다. 다시 조회하세요.")
                keys.add(key)
                groups.setdefault(row["symbol"], []).append(row)
            summaries = [row for row in _items(data.get("output2"), "output2") if row]
            if summaries:
                summary = summaries[-1]
            headers = {key.lower(): value for key, value in headers.items()}
            if str(headers.get("tr_cont", "")).strip() not in ("M", "F"):
                if summary is None:
                    raise KISError("INVALID_RESPONSE", f"{self.label}의 현금·평가 합계가 누락되었습니다.")
                holdings = [_merge_positions(rows) for rows in groups.values()]
                return holdings, _totals(summary, holdings)
            cursor = (str(data.get("ctx_area_fk100") or ""), str(data.get("ctx_area_nk100") or ""))
            if not any(part.strip() for part in cursor) or cursor in seen_cursors:
                raise KISError("INCOMPLETE_BALANCE", f"{self.label} 연속조회 키를 확인하지 못했습니다. 일부 잔고만 표시하지 않고 조회를 중단합니다.")
            seen_cursors.add(cursor)
            params["CTX_AREA_FK100"], params["CTX_AREA_NK100"] = cursor
            continuation = "N"
        raise KISError("INCOMPLETE_BALANCE", f"{self.label}가 연속조회 한도를 넘었습니다. 일부 잔고만 표시하지 않고 조회를 중단합니다.")


class PensionBalanceReader(DomesticBalanceReader):
    """퇴직연금(IRP, 상품코드 29) 잔고조회. 실전 전용이며 주식·ETF·ETN만 포함됩니다."""

    path = PENSION_BALANCE_PATH
    label = "퇴직연금 잔고"

    def tr_id(self) -> str:
        if self.credentials.env != "real":
            raise ConfigError("퇴직연금 잔고조회는 실전 계좌에서만 사용할 수 있습니다.")
        return PENSION_BALANCE_TR

    def params(self) -> dict:
        return {
            "CANO": self.credentials.account_no,
            "ACNT_PRDT_CD": self.credentials.product_code,
            "ACCA_DVSN_CD": "00",  # 적립금구분: 전체
            "INQR_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }

    def row_key(self, raw: dict, row: dict) -> tuple:
        # 같은 종목이 잔고구분(적립금 구분)별로 나뉘어 올 수 있어 합쳐서 표시합니다.
        return (row["symbol"], str(raw.get("cblc_dvsn_name") or "").strip())


NOTES = {
    "domestic": [
        "국내주식과 ETF의 잔고·평가금액을 조회하고 지정가 주문을 지원합니다.",
        "예수금과 D+1·D+2 정산 예상 금액은 주문가능현금과 다릅니다. 주문가능현금은 별도로 조회하지 않습니다.",
    ],
    "pension": [
        "연금저축 잔고 조회 및 지정가 주문을 지원합니다. 주문할 종목은 한투의 계좌별 매매 가능 조건을 따릅니다.",
        "펀드 등 주식 외 상품은 포함되지 않을 수 있습니다. 예수금은 주문가능금액과 다릅니다.",
    ],
    "irp": [
        "퇴직연금 잔고조회 API는 주식·ETF·ETN만 조회합니다. 펀드·예금 등은 포함되지 않습니다.",
        "IRP는 API 주문을 지원하지 않습니다. 매매는 한국투자증권 앱에서 진행해 주세요.",
    ],
    "isa": [
        "ISA 계좌의 국내주식·ETF 잔고 조회 및 지정가 주문을 지원합니다.",
        "펀드 등 주식 외 상품은 포함되지 않을 수 있습니다. 예수금은 주문가능금액과 다릅니다.",
    ],
}


class AccountProvider:
    """국내 일반계좌·연금저축·IRP·ISA 조회.

    국내 일반계좌는 전용 설정이 없을 때만 기존 일반계좌를 공유합니다.
    연금저축·IRP·ISA는 각자의 설정이 있어야 하며 다른 계좌로 대체하지 않습니다.
    """

    kinds = ACCOUNT_KINDS
    connection_kinds = ("us", *ACCOUNT_KINDS)

    def __init__(
        self, env_file: str | Path = ".env", demo: bool = False, *,
        client_factory: Callable[[Credentials], KISClient] = KISClient,
        now: Callable[[], datetime] | None = None,
    ):
        self.env_file = env_file
        self.demo = demo
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(KST))
        self._demo_orders: dict[str, DemoDomesticBroker] = {}

    def _load(self, kind: str) -> Credentials | None:
        if kind == "domestic":
            return load_credentials(self.env_file)
        credentials = load_linked_credentials(self.env_file, kind)
        if credentials is None:
            key, secret, account = linked_account_fields(kind)
            label = LINKED_ACCOUNTS[kind].label
            message = (f"{label} 계좌를 아직 연결하지 않았습니다. 이 계좌로 발급받은 App Key를 "
                       f".env의 {key}, {secret}, {account}에 입력하세요.")
            if kind == "irp":
                message += " IRP는 조회만 가능하며 API 주문은 지원하지 않습니다."
            raise ConfigError(message)
        return credentials

    def _profile(self, kind: str) -> tuple[dict, Credentials | None]:
        base = {"kind": kind, "title": TITLES[kind], "read_only": kind == "irp",
                "broker": "한국투자증권", "source": "kis"}
        if self.demo:
            return {**base, "configured": True, "env": "demo", "account": "데모 계좌", "setup_message": ""}, None
        try:
            credentials = self._load(kind)
        except ConfigError as exc:
            return {**base, "configured": False, "env": None, "account": None, "setup_message": str(exc)}, None
        return {
            **base, "configured": True, "env": credentials.env,
            "read_only": base["read_only"] or (kind in ("domestic", "isa") and credentials.product_code != "01"),
            "account": credentials.masked_account, "setup_message": "",
        }, credentials

    def profiles(self) -> list[dict]:
        return [self._profile(kind)[0] for kind in self.kinds]

    def connection_open(self, kind: str) -> bool:
        if self.demo or kind not in self.connection_kinds:
            return False
        try:
            return read_account_credentials(self.env_file, kind) is None
        except ConfigError:
            return True

    def connect_account(self, kind: str, data: dict) -> dict:
        if self.demo:
            raise ConfigError("데모 화면에서는 실제 계좌를 연결할 수 없습니다.")
        if kind not in self.connection_kinds:
            raise ConfigError("계좌 종류를 확인해 주세요.")
        fields = {"account", "app_key", "app_secret"}
        if not fields <= data.keys() or data.keys() - (fields | {"env"}) or any(
                not isinstance(value, str) for value in data.values()):
            raise ConfigError("계좌번호, App Key, App Secret을 모두 입력해 주세요.")
        account, key, secret = (data[field].strip() for field in ("account", "app_key", "app_secret"))
        if not all(re.fullmatch(r"[!-~]{1,512}", value) for value in (key, secret)):
            raise ConfigError("App Key와 App Secret을 공백 없이 입력해 주세요.")
        credentials = account_connection_credentials(kind, key, secret, account, data.get("env"))
        if not self.connection_open(kind):
            raise ConfigError("이미 계좌가 연결돼 있습니다. 화면을 새로고침해 확인하세요.")
        self._verify_connection(kind, credentials)
        try:
            save_account_credentials(self.env_file, kind, credentials)
        except OSError:
            raise ConfigError("서버에서 계좌 연결 정보를 저장하지 못했습니다.") from None
        return {"account": credentials.masked_account}

    def account_connection(self, kind: str) -> AccountConnection | None:
        if self.demo or kind not in self.connection_kinds:
            return None
        try:
            return read_account_connection(self.env_file, kind)
        except OSError:
            raise ConfigError("서버에서 계좌 연결 정보를 읽지 못했습니다.") from None

    def reconnect_account(self, kind: str, connection: AccountConnection, data: dict) -> dict:
        if self.demo or kind not in self.connection_kinds:
            raise ConfigError("계좌 다시 연결을 지원하지 않습니다.")
        if connection.reconnect_reason:
            raise ConfigError(connection.reconnect_reason)
        fields = ("app_key", "app_secret")
        if set(data) != set(fields) or any(not isinstance(data[field], str) for field in fields):
            raise ConfigError("새 App Key와 App Secret을 입력해 주세요.")
        key, secret = (data[field].strip() for field in fields)
        if not all(re.fullmatch(r"[!-~]{1,512}", value) for value in (key, secret)):
            raise ConfigError("App Key와 App Secret을 공백 없이 입력해 주세요.")
        credentials = replace(connection.credentials, app_key=key, app_secret=secret)
        self._verify_connection(kind, credentials, fresh_token=True)
        try:
            save_reconnected_credentials(self.env_file, connection, key, secret)
        except OSError:
            raise ConfigError("서버에서 계좌 연결 정보를 저장하지 못했습니다.") from None
        return {"account": credentials.masked_account}

    def _verify_connection(self, kind: str, credentials: Credentials, *, fresh_token: bool = False) -> None:
        try:
            client = self.client_factory(credentials)
            if fresh_token:
                # A cached token keyed by the old credentials cannot verify a replacement secret.
                client.token(force=True)
            if kind == "us":
                from .kis import KISOverseasBroker

                KISOverseasBroker(credentials, client=client).positions()
            else:
                reader = PensionBalanceReader if kind == "irp" else DomesticBalanceReader
                reader(credentials, client=client).read()
        except KISError as exc:
            if exc.tr_id == "tokenP":
                raise ConfigError("한투 인증에 실패했습니다. 해당 계좌의 App Key와 App Secret을 확인해 주세요.") from None
            raise ConfigError("한투에서 잔고를 확인하지 못했습니다. 계좌번호와 해당 계좌의 API 키를 확인해 주세요.") from None
        except requests.RequestException:
            raise ConfigError("한투에 연결하지 못했습니다. 잠시 뒤 다시 시도해 주세요.") from None
        except OSError:
            raise ConfigError("서버에서 한투 인증 정보를 확인하지 못했습니다.") from None

    def execution_client(self, kind):
        if kind not in self.kinds:
            raise ValueError("Unknown account kind")
        return None if self.demo else self.client_factory(self._load(kind))

    def demo_order_broker(self, kind: str) -> DemoDomesticBroker:
        if not self.demo or kind not in ("domestic", "isa", "pension"):
            raise ConfigError("이 계좌에서는 모의 주문을 지원하지 않습니다.")
        if kind not in self._demo_orders:
            holdings, totals = _demo_balance(kind)
            positions = {
                row["symbol"]: (row["name"], "KRX", int(row["qty"]), row["avg_price"], row["price"])
                for row in holdings
            }
            self._demo_orders[kind] = DemoDomesticBroker(kind, positions, settlement_cash(totals),
                                                         lambda: self.now().astimezone(KST))
        return self._demo_orders[kind]

    def irp_quotes(self, symbols: list[str]) -> dict:
        return self.account_quotes("irp", symbols)

    def irp_buying_power(self, prices: dict[str, Decimal], fee: Decimal) -> dict[str, tuple[Decimal, int]]:
        client = self.execution_client("irp")
        if client is None:
            return {}
        creds = client.creds
        capacity = {}
        for symbol, price in prices.items():
            if price != price.to_integral_value():
                continue
            try:
                data, _ = client.request(
                    "GET", "/uapi/domestic-stock/v1/trading/pension/inquire-psbl-order", "TTTC0503R",
                    params={"CANO": creds.account_no, "ACNT_PRDT_CD": creds.product_code,
                            "PDNO": symbol, "ACCA_DVSN_CD": "00", "CMA_EVLU_AMT_ICLD_YN": "N",
                            "ORD_UNPR": str(int(price)), "ORD_DVSN": "00"},
                )
                rows = _items(data.get("output"), "output")
                if len(rows) != 1:
                    continue
                cash, maximum, quantity = (_number(rows[0], key) for key in ("ord_psbl_cash", "max_buy_amt", "max_buy_qty"))
                if any(value is None or value < 0 for value in (cash, maximum, quantity)):
                    continue
                capacity[symbol] = (cash, min(int(quantity), int(maximum // (price * (1 + fee)))))
            except (KISError, requests.RequestException):
                continue  # A missing symbol is shown as unavailable, rather than an estimated quantity.
        return capacity

    def account_quotes(self, kind: str, symbols: list[str]) -> dict:
        if kind not in ("domestic", "pension", "irp", "isa"):
            raise ConfigError("리밸런싱 비교를 지원하지 않는 계좌입니다.")
        from .domestic_quotes import DomesticQuoteReader
        if self.demo:
            if kind in self._demo_orders:
                broker = self._demo_orders[kind]
                return {symbol: {"price": str(broker.quote(symbol)[0])} for symbol in symbols}
            holdings, _ = _demo_balance(kind)
            prices = {r["symbol"]: r["price"] for r in holdings}
            return {s: {"price": prices.get(s, "10000")} for s in symbols}
        credentials = self._load(kind)
        reader = DomesticQuoteReader(credentials, client=self.client_factory(credentials))
        return {s: reader.read(s) for s in symbols}

    def snapshot(self, kind: str) -> dict:
        if kind not in self.kinds:
            raise ConfigError("국내 계좌 조회에서 지원하지 않는 계좌입니다.")
        profile, credentials = self._profile(kind)
        result = {**profile, "currency": "KRW", "as_of": None, "holdings": [], "totals": None, "notes": []}
        if not profile["configured"]:
            return {**result, "status": "unconfigured"}
        if self.demo:
            holdings, totals = _demo_balance(kind)
            broker = self._demo_orders.get(kind)
            if broker and broker.submitted:
                snapshot, settled = broker.book.asset_balance()
                holdings = [_position({"pdno": row.symbol, "prdt_name": row.name, "hldg_qty": row.qty,
                                       "pchs_avg_pric": row.avg_price, "prpr": row.price})
                            for row in snapshot.positions.values()]
                total = settled + sum(row.value for row in snapshot.positions.values())
                totals = _totals({"dnca_tot_amt": settled, "nxdy_excc_amt": settled,
                                  "prvs_rcdl_excc_amt": settled, "tot_evlu_amt": total}, holdings)
        else:
            assert credentials is not None
            reader = PensionBalanceReader if kind == "irp" else DomesticBalanceReader
            holdings, totals = reader(credentials, client=self.client_factory(credentials)).read()
        return {
            **result, "status": "ok", "as_of": self.now().astimezone(KST).isoformat(),
            "holdings": holdings, "totals": totals, "settlement_cash": settlement_cash(totals),
            "notes": NOTES[kind] + (["가짜 계좌의 예시 데이터입니다."] if self.demo else []),
        }


DEMO_ACCOUNTS = {
    "domestic": (
        [
            {"pdno": "005930", "prdt_name": "삼성전자", "hldg_qty": "12", "pchs_avg_pric": "65000", "pchs_amt": "780000", "prpr": "70000", "evlu_amt": "840000", "evlu_pfls_amt": "60000"},
            {"pdno": "069500", "prdt_name": "KODEX 200", "hldg_qty": "20", "pchs_avg_pric": "33000", "pchs_amt": "660000", "prpr": "32500", "evlu_amt": "650000", "evlu_pfls_amt": "-10000"},
        ],
        {"tot_evlu_amt": "1790000", "dnca_tot_amt": "350000", "nxdy_excc_amt": "320000", "prvs_rcdl_excc_amt": "300000",
         "pchs_amt_smtl_amt": "1440000", "evlu_amt_smtl_amt": "1490000", "evlu_pfls_smtl_amt": "50000"},
    ),
    "pension": (
        [
            {"pdno": "360750", "prdt_name": "TIGER 미국S&P500", "hldg_qty": "150", "pchs_avg_pric": "17000", "pchs_amt": "2550000", "prpr": "19500", "evlu_amt": "2925000", "evlu_pfls_amt": "375000"},
            {"pdno": "411060", "prdt_name": "ACE KRX금현물", "hldg_qty": "80", "pchs_avg_pric": "15000", "pchs_amt": "1200000", "prpr": "17200", "evlu_amt": "1376000", "evlu_pfls_amt": "176000"},
        ],
        {"tot_evlu_amt": "4501000", "dnca_tot_amt": "200000", "nxdy_excc_amt": "200000", "prvs_rcdl_excc_amt": "200000",
         "pchs_amt_smtl_amt": "3750000", "evlu_amt_smtl_amt": "4301000", "evlu_pfls_smtl_amt": "551000"},
    ),
    "irp": (
        [
            # 퇴직연금 응답 형식: 같은 종목이 잔고구분별로 나뉘고 수익률은 evlu_erng_rt 입니다.
            {"pdno": "305080", "prdt_name": "TIGER 미국채10년선물", "cblc_dvsn_name": "가입자부담금", "hldg_qty": "100", "pchs_avg_pric": "11000", "pchs_amt": "1100000", "prpr": "10800", "evlu_amt": "1080000", "evlu_pfls_amt": "-20000", "evlu_erng_rt": "-1.82"},
            {"pdno": "305080", "prdt_name": "TIGER 미국채10년선물", "cblc_dvsn_name": "이전퇴직금", "hldg_qty": "50", "pchs_avg_pric": "10600", "pchs_amt": "530000", "prpr": "10800", "evlu_amt": "540000", "evlu_pfls_amt": "10000", "evlu_erng_rt": "1.89"},
            {"pdno": "379800", "prdt_name": "KODEX 미국S&P500TR", "cblc_dvsn_name": "가입자부담금", "hldg_qty": "60", "pchs_avg_pric": "15500", "pchs_amt": "930000", "prpr": "18000", "evlu_amt": "1080000", "evlu_pfls_amt": "150000", "evlu_erng_rt": "16.13"},
        ],
        {"tot_evlu_amt": "3000000", "dnca_tot_amt": "300000", "nxdy_excc_amt": "300000", "prvs_rcdl_excc_amt": "300000", "scts_evlu_amt": "2700000"},
    ),
    "isa": (
        [
            {"pdno": "458730", "prdt_name": "TIGER 미국배당다우존스", "hldg_qty": "200", "pchs_avg_pric": "10500", "pchs_amt": "2100000", "prpr": "11800", "evlu_amt": "2360000", "evlu_pfls_amt": "260000"},
        ],
        {"tot_evlu_amt": "2860000", "dnca_tot_amt": "500000", "nxdy_excc_amt": "500000", "prvs_rcdl_excc_amt": "500000",
         "pchs_amt_smtl_amt": "2100000", "evlu_amt_smtl_amt": "2360000", "evlu_pfls_smtl_amt": "260000"},
    ),
}


def _demo_balance(kind: str = "domestic") -> tuple[list[dict], dict]:
    raws, summary = DEMO_ACCOUNTS[kind]
    groups: dict[str, list[dict]] = {}
    for raw in raws:
        row = _position(raw)
        groups.setdefault(row["symbol"], []).append(row)
    holdings = [_merge_positions(rows) for rows in groups.values()]
    return holdings, _totals(summary, holdings)
