"""보유 증권사와 무관하게 한국투자증권에서 국내 KRX 현재가만 조회합니다.

REST 응답은 조회 시점의 현재가이며 실시간 체결 스트림이 아닙니다.
공식 요청 및 응답 필드:
https://github.com/koreainvestment/open-trading-api/tree/main/examples_llm/domestic_stock/inquire_price
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from requests.exceptions import RequestException

from .config import ConfigError, Credentials
from .kis_client import KISClient, KISError

QUOTE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-price"
QUOTE_TR = "FHKST01010100"
KST = ZoneInfo("Asia/Seoul")


class DomesticQuoteReader:
    """국내주식·ETF의 시세 조회만 제공합니다. 잔고나 주문에는 접근하지 않습니다."""

    def __init__(
        self, credentials: Credentials, *, client: KISClient | None = None,
        now: Callable[[], datetime] | None = None,
    ):
        self.client = client or KISClient(credentials)
        self.now = now or (lambda: datetime.now(KST))

    def read(self, symbol: str) -> dict:
        # 선행 0이 사라진 숫자 또는 다른 상품코드를 임의 보정하지 않습니다.
        if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}", symbol):
            raise ConfigError("국내 시세 종목코드는 숫자 6자리 문자열이어야 합니다.")
        try:
            data, _ = self.client.request(
                "GET", QUOTE_PATH, QUOTE_TR,
                params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol},
            )
        except RequestException as exc:
            # 네트워크 예외의 원문 URL·인증 정보 등을 화면 메시지에 섞지 않습니다.
            raise KISError("QUOTE_UNAVAILABLE", f"{symbol} 현재가 조회 중 통신에 실패했습니다.", QUOTE_TR) from exc
        output = data.get("output") if isinstance(data, dict) else None
        if not isinstance(output, dict):
            raise KISError("INVALID_RESPONSE", f"{symbol} 현재가 응답이 누락되었거나 올바르지 않습니다.", QUOTE_TR)
        returned_symbol = output.get("stck_shrn_iscd")
        if returned_symbol is not None and str(returned_symbol).strip() not in ("", symbol):
            raise KISError("INVALID_RESPONSE", f"{symbol} 요청과 현재가 응답의 종목코드가 다릅니다.", QUOTE_TR)
        raw = output.get("stck_prpr")
        try:
            if raw is None or isinstance(raw, bool):
                raise InvalidOperation
            price = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError) as exc:
            raise KISError("INVALID_RESPONSE", f"{symbol} 현재가를 읽을 수 없습니다.", QUOTE_TR) from exc
        if not price.is_finite() or price <= 0:
            raise KISError("INVALID_RESPONSE", f"{symbol} 현재가가 유효하지 않습니다.", QUOTE_TR)
        return {
            "symbol": symbol,
            "price": price,
            # 업종명(bstp_kor_isnm)은 종목명이 아닙니다. 보유내역의 이름을 유지합니다.
            "name": None,
            "market": "KRX",
            # 이 API에는 체결 일시가 없습니다. 조회 완료 시각과 구분합니다.
            "market_time": None,
            "fetched_at": self.now().astimezone(KST).isoformat(),
        }
