"""국내 잔고 조회: 가짜 응답만 사용하며 실제 계좌와 통신하지 않습니다."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from kis_rebalancer import domestic
from kis_rebalancer.config import ConfigError, Credentials
from kis_rebalancer.domestic import AccountProvider, BALANCE_PATH, DomesticBalanceReader
from kis_rebalancer.kis_client import KISError


def creds(env="real"):
    return Credentials(env, "TEST_KEY", "TEST_SECRET", "12345678", "01")


def holding(symbol="005930", qty="10", **extra):
    return {
        "pdno": symbol, "prdt_name": "테스트 종목", "hldg_qty": qty,
        "pchs_avg_pric": "70000", "pchs_amt": "700000", "prpr": "65000",
        "evlu_amt": "650000", "evlu_pfls_amt": "-50000", "evlu_pfls_rt": "-7.14",
        **extra,
    }


def totals(**extra):
    return {
        "tot_evlu_amt": "950000", "evlu_amt_smtl_amt": "650000",
        "pchs_amt_smtl_amt": "700000", "evlu_pfls_smtl_amt": "-50000",
        "dnca_tot_amt": "500000", "nxdy_excc_amt": "400000", "prvs_rcdl_excc_amt": "300000",
        **extra,
    }


class FakeClient:
    def __init__(self, *pages):
        self.pages = list(pages)
        self.calls = []

    def request(self, method, path, tr_id, **kw):
        assert method == "GET"
        assert path == BALANCE_PATH
        self.calls.append((method, path, tr_id, kw))
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.parametrize("env,tr_id", [("real", "TTTC8434R"), ("mock", "VTTC8434R")])
def test_domestic_reads_correct_tr_and_keeps_cash_categories_separate(env, tr_id):
    client = FakeClient(({"output1": [holding(), holding("069500", "0")], "output2": [totals()]}, {}))
    positions, summary = DomesticBalanceReader(creds(env), client=client).read()
    assert len(positions) == 1
    assert positions[0]["symbol"] == "005930"
    assert positions[0]["qty"] == "10"
    assert positions[0]["pnl"] == "-50000"
    assert positions[0]["pnl_pct"] == "-7.14"
    assert summary["total_value"] == "950000"
    assert summary["deposit"] == "500000"
    assert summary["cash_d1"] == "400000"
    assert summary["cash_d2"] == "300000"
    assert summary["orderable_cash"] is None
    assert client.calls[0][2] == tr_id
    params = client.calls[0][3]["params"]
    assert params["INQR_DVSN"] == "02" and params["PRCS_DVSN"] == "00"
    assert params["CTX_AREA_FK100"] == "" and params["CTX_AREA_NK100"] == ""


def test_continuation_combines_all_pages_and_does_not_sum_repeated_summary():
    client = FakeClient(
        ({"output1": [holding()], "output2": [totals()], "ctx_area_fk100": "FK", "ctx_area_nk100": "NEXT"}, {"tr_cont": "M"}),
        ({"output1": [holding("069500")], "output2": [totals()]}, {"tr_cont": "D"}),
    )
    positions, summary = DomesticBalanceReader(creds(), client=client).read()
    assert len(positions) == 2
    assert summary["total_value"] == "950000"
    assert client.calls[1][3]["tr_cont"] == "N"
    assert client.calls[1][3]["params"]["CTX_AREA_FK100"] == "FK"
    assert client.calls[1][3]["params"]["CTX_AREA_NK100"] == "NEXT"
    assert client.calls[0][3]["params"]["CTX_AREA_NK100"] == ""


@pytest.mark.parametrize("headers", [{"tr_cont": "M"}, {"TR_CONT": "F "}])
def test_continuation_with_no_cursor_fails_instead_of_returning_partial_balance(headers):
    client = FakeClient(({"output1": [holding()], "output2": [totals()]}, headers))
    with pytest.raises(KISError, match="연속조회 키"):
        DomesticBalanceReader(creds(), client=client).read()


def test_repeated_continuation_cursor_fails():
    pages = [
        ({"output1": [holding(symbol)], "output2": [totals()], "ctx_area_fk100": "FK", "ctx_area_nk100": "NEXT"}, {"tr_cont": "M"})
        for symbol in ("005930", "069500")
    ]
    with pytest.raises(KISError, match="연속조회 키"):
        DomesticBalanceReader(creds(), client=FakeClient(*pages)).read()


def test_page_limit_does_not_return_incomplete_balance():
    client = FakeClient(({"output1": [holding()], "output2": [totals()], "ctx_area_fk100": "FK", "ctx_area_nk100": "NEXT"}, {"tr_cont": "M"}))
    with pytest.raises(KISError, match="연속조회 한도"):
        DomesticBalanceReader(creds(), client=client, max_pages=1).read()


def test_duplicate_symbol_is_not_double_counted():
    client = FakeClient(({"output1": [holding(), holding()], "output2": [totals()]}, {}))
    with pytest.raises(KISError, match="중복 종목"):
        DomesticBalanceReader(creds(), client=client).read()


def test_empty_holdings_are_valid_only_with_summary():
    client = FakeClient(({"output1": [], "output2": totals(evlu_amt_smtl_amt="0", pchs_amt_smtl_amt="0", evlu_pfls_smtl_amt="0")}, {}))
    positions, summary = DomesticBalanceReader(creds(), client=client).read()
    assert positions == []
    assert summary["holdings_value"] == "0"
    assert summary["pnl_pct"] is None


@pytest.mark.parametrize("response", [
    {"output2": [totals()]},
    {"output1": []},
    {"output1": [], "output2": []},
    {"output1": "invalid", "output2": [totals()]},
    {"output1": [holding()], "output2": "invalid"},
])
def test_missing_or_malformed_response_is_not_empty_account(response):
    with pytest.raises(KISError):
        DomesticBalanceReader(creds(), client=FakeClient((response, {}))).read()


@pytest.mark.parametrize("field,value", [("hldg_qty", "NaN"), ("hldg_qty", "-1"), ("prpr", "Infinity"), ("evlu_pfls_amt", "bad"), ("pchs_avg_pric", True)])
def test_invalid_numbers_fail_loudly(field, value):
    client = FakeClient(({"output1": [holding(**{field: value})], "output2": [totals()]}, {}))
    with pytest.raises(KISError):
        DomesticBalanceReader(creds(), client=client).read()


def test_missing_optional_money_remains_unknown_not_zero():
    client = FakeClient(({"output1": [{"pdno": "005930", "hldg_qty": "10"}], "output2": [{"dnca_tot_amt": "100"}]}, {}))
    positions, summary = DomesticBalanceReader(creds(), client=client).read()
    assert positions[0]["price"] is None
    assert positions[0]["pnl"] is None
    assert summary["holdings_value"] is None
    assert summary["cash_d1"] is None and summary["cash_d2"] is None
    assert summary["orderable_cash"] is None


def test_missing_row_totals_are_derived_from_known_prices_and_quantity():
    row = {"pdno": "005930", "hldg_qty": "2", "pchs_avg_pric": "100.5", "prpr": "110.25"}
    client = FakeClient(({"output1": [row], "output2": [{"dnca_tot_amt": "100"}]}, {}))
    positions, summary = DomesticBalanceReader(creds(), client=client).read()
    assert positions[0]["value"] == "220.50"
    assert positions[0]["purchase_value"] == "201.0"
    assert positions[0]["pnl"] == "19.50"
    assert summary["holdings_value"] == "220.50"
    assert summary["total_value"] is None  # 예수금을 더해 계좌 총평가로 오인하지 않습니다.


def test_provider_masks_account_and_profiles_do_not_query(monkeypatch):
    monkeypatch.setattr(domestic, "load_credentials", lambda path: creds())
    client = FakeClient(({"output1": [holding()], "output2": [totals()]}, {}))
    fixed = datetime(2026, 11, 27, 4, 0, tzinfo=ZoneInfo("Asia/Seoul"))
    provider = AccountProvider("unused.env", client_factory=lambda c: client, now=lambda: fixed)
    profiles = provider.profiles()
    assert client.calls == []
    assert profiles[0] == {"kind": "domestic", "title": "한국투자 국내주식", "read_only": False, "broker": "한국투자증권", "source": "kis", "configured": True, "env": "real", "account": "12****78-01", "setup_message": ""}
    # 연금저축·IRP·ISA는 각자의 설정이 없으면 국내 계좌로 대체하지 않습니다.
    assert [(p["kind"], p["configured"]) for p in profiles[1:]] == [("pension", False), ("irp", False), ("isa", False)]
    result = provider.snapshot("domestic")
    assert result["status"] == "ok" and not result["read_only"]
    assert result["currency"] == "KRW"
    assert result["as_of"] == "2026-11-27T04:00:00+09:00"
    assert len(result["holdings"]) == 1
    assert "TEST_KEY" not in str(result) and "TEST_SECRET" not in str(result)
    assert not hasattr(provider, "place_order")
    assert not hasattr(DomesticBalanceReader, "place_order")


def test_unconfigured_provider_does_not_call_api(monkeypatch):
    def missing(_):
        raise ConfigError(".env 에 KIS_ACCOUNT 값이 없습니다.")
    def forbidden(_):
        raise AssertionError("No account API without credentials")
    monkeypatch.setattr(domestic, "load_credentials", missing)
    result = AccountProvider("unused.env", client_factory=forbidden).snapshot("domestic")
    assert result["status"] == "unconfigured"
    assert not result["configured"]
    assert result["totals"] is None and result["holdings"] == []
    assert "KIS_ACCOUNT" in result["setup_message"]


def test_provider_api_error_is_not_zero_balance(monkeypatch):
    monkeypatch.setattr(domestic, "load_credentials", lambda path: creds())
    client = FakeClient(KISError("NO_ACCESS", "계좌 조회 권한이 없습니다."))
    provider = AccountProvider("unused.env", client_factory=lambda c: client)
    with pytest.raises(KISError, match="조회 권한"):
        provider.snapshot("domestic")


def test_isa_is_not_substituted_with_the_domestic_account(monkeypatch):
    for name in ("KIS_ISA_APP_KEY", "KIS_ISA_APP_SECRET", "KIS_ISA_ACCOUNT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(domestic, "load_credentials", lambda path: creds())
    def forbidden(_):
        raise AssertionError("ISA must not be read with the domestic account")
    result = AccountProvider("unused.env", client_factory=forbidden).snapshot("isa")
    assert result["status"] == "unconfigured" and result["holdings"] == []
    assert "KIS_ISA_APP_KEY" in result["setup_message"]
    with pytest.raises(ConfigError, match="지원하지 않는 계좌"):
        AccountProvider("unused.env", demo=True).snapshot("arbitrary")


def test_demo_never_reads_credentials_or_calls_api(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Demo should not access credentials or network")
    monkeypatch.setattr(domestic, "load_credentials", forbidden)
    provider = AccountProvider("unused.env", demo=True, client_factory=forbidden)
    result = provider.snapshot("domestic")
    assert result["env"] == "demo"
    assert len(result["holdings"]) == 2
    assert result["totals"]["deposit"] == "350000"
    assert result["totals"]["cash_d2"] == "300000"
    assert result["totals"]["orderable_cash"] is None
    assert sum(Decimal(row["value"]) for row in result["holdings"]) == Decimal(result["totals"]["holdings_value"])
