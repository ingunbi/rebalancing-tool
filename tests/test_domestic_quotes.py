"""시세 요청은 가짜 클라이언트만 사용합니다. 실제 계좌에 접근하지 않습니다."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from requests.exceptions import Timeout

from kis_rebalancer.config import ConfigError, Credentials
from kis_rebalancer.domestic_quotes import DomesticQuoteReader, QUOTE_PATH, QUOTE_TR
from kis_rebalancer.kis_client import KISError


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def request(self, method, path, tr_id, **kwargs):
        self.calls.append((method, path, tr_id, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response, {}


def reader(response, *, env="real"):
    client = FakeClient(response)
    credentials = Credentials(env, "TEST_KEY", "TEST_SECRET", "12345678", "01")
    service = DomesticQuoteReader(
        credentials, client=client,
        now=lambda: datetime(2026, 11, 27, 1, 30, tzinfo=timezone.utc),
    )
    return service, client


@pytest.mark.parametrize("env", ["real", "mock"])
def test_current_quote_uses_only_market_get_for_real_and_mock(env):
    service, client = reader({"output": {"stck_prpr": "70000", "stck_shrn_iscd": "005930", "bstp_kor_isnm": "전기·전자"}}, env=env)
    result = service.read("005930")
    assert result == {
        "symbol": "005930", "price": Decimal("70000"), "name": None,
        "market": "KRX", "market_time": None,
        "fetched_at": "2026-11-27T10:30:00+09:00",
    }
    assert client.calls == [(
        "GET", QUOTE_PATH, QUOTE_TR,
        {"params": {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930"}},
    )]
    assert not hasattr(service, "place_order")
    assert "TEST_KEY" not in str(result) and "TEST_SECRET" not in str(result)


@pytest.mark.parametrize("symbol", [5930, None, True, "5930", " 005930", "005930 ", "005930\n", "００５９３０", "Q005930", "005930?x=1"])
def test_invalid_symbols_never_call_api(symbol):
    service, client = reader({"output": {"stck_prpr": "70000"}})
    with pytest.raises(ConfigError, match="6자리"):
        service.read(symbol)
    assert client.calls == []


@pytest.mark.parametrize("response", [None, [], {}, {"output": None}, {"output": []}, {"output": "70000"}])
def test_malformed_response_raises_instead_of_fabricating_zero(response):
    service, _ = reader(response)
    with pytest.raises(KISError, match="INVALID_RESPONSE"):
        service.read("005930")


@pytest.mark.parametrize("price", [None, "", "bad", True, False, "NaN", "sNaN", "Infinity", "-Infinity", "0", "-1"])
def test_missing_invalid_or_non_positive_price_raises(price):
    service, _ = reader({"output": {"stck_prpr": price}})
    with pytest.raises(KISError, match="INVALID_RESPONSE"):
        service.read("005930")


def test_decimal_is_not_rounded_and_missing_optional_response_symbol_is_ok():
    service, _ = reader({"output": {"stck_prpr": "12345.67"}})
    assert service.read("069500")["price"] == Decimal("12345.67")


def test_different_symbol_response_is_not_applied_to_requested_holding():
    service, _ = reader({"output": {"stck_prpr": "70000", "stck_shrn_iscd": "069500"}})
    with pytest.raises(KISError, match="종목코드가 다릅니다"):
        service.read("005930")


def test_broker_error_is_preserved_without_retry_or_replacing_with_zero():
    error = KISError("NO_QUOTE", "시세 없음", QUOTE_TR)
    service, client = reader(error)
    with pytest.raises(KISError) as raised:
        service.read("005930")
    assert raised.value is error
    assert len(client.calls) == 1


def test_transport_failure_has_typed_safe_message():
    service, client = reader(Timeout("test-secret-in-url"))
    with pytest.raises(KISError, match="QUOTE_UNAVAILABLE") as raised:
        service.read("005930")
    assert "test-secret-in-url" not in str(raised.value)
    assert len(client.calls) == 1
