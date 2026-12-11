"""KIS API 연동부를 가짜 HTTP 세션으로 검증합니다 (실제 서버 호출 없음)."""

import json
import stat
from dataclasses import replace
from decimal import Decimal as D

import pytest
import requests

from kis_rebalancer import kis_client
from kis_rebalancer.config import Credentials
from kis_rebalancer.kis import KISOverseasBroker
from kis_rebalancer.kis_client import KISClient, KISError
from kis_rebalancer.models import Side, Target

OK = {"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리 되었습니다."}


class Resp:
    def __init__(self, body, headers=None, status=200):
        self._body, self.headers, self.status_code = body, headers or {}, status
        self.text = json.dumps(body, ensure_ascii=False)

    def json(self):
        return self._body


class FakeSession:
    """route(method, path, tr_id, params, body) -> Resp 를 받아 요청을 기록합니다."""

    def __init__(self, route):
        self.route = route
        self.calls = []

    def post(self, url, json=None, timeout=None):
        return self.request("POST", url, json=json)

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split(":", 2)[-1].split("/", 1)[-1]
        path = "/" + path
        tr_id = (headers or {}).get("tr_id", "")
        self.calls.append({"method": method, "path": path, "tr_id": tr_id, "params": params, "body": json, "headers": headers})
        if path == "/oauth2/tokenP":
            return Resp({"access_token": "TOKEN", "access_token_token_expired": "2099-01-01 00:00:00", "expires_in": 86400})
        r = self.route(method, path, tr_id, params or {}, json or {})
        if isinstance(r, Exception):
            raise r
        return r


def creds(env="real"):
    return Credentials(env, "APPKEY", "APPSECRET", "12345678", "01")


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(kis_client, "MIN_INTERVAL", {"real": 0, "mock": 0})
    monkeypatch.setattr(kis_client.time, "sleep", lambda s: None)


def make_broker(route, env="real", tmp_path=None, **kw):
    session = FakeSession(route)
    client = KISClient(creds(env), token_dir=tmp_path, session=session)
    return KISOverseasBroker(creds(env), client=client, **kw), session


def api_calls(session):
    return [c for c in session.calls if c["path"] != "/oauth2/tokenP"]


@pytest.mark.parametrize('rate,expected', [('1317.30000000',D('1317.3')), ('NaN',None), ('0',None)])
def test_usd_valuation_rate_uses_only_the_usd_present_balance_row(tmp_path, rate, expected):
    broker, session = make_broker(lambda *args: Resp({**OK, 'output2': [
        {'crcy_cd':'JPY','frst_bltn_exrt':'930'}, {'crcy_cd':'USD','frst_bltn_exrt':rate}]}), tmp_path=tmp_path)
    assert broker.usd_krw_valuation_rate() == expected
    call, = api_calls(session)
    assert call['method'] == 'GET' and call['path'].endswith('inquire-present-balance')


# ------------------------------------------------------------------ 토큰


def test_token_cached_to_file(tmp_path):
    b, s = make_broker(lambda *a: Resp({**OK, "output": {"last": "1.00"}}), tmp_path=tmp_path)
    b.quote("AAA", "NASD")
    files = list(tmp_path.glob(".kis_token-real-*.json"))
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert "APPSECRET" not in files[0].read_text()

    b2, s2 = make_broker(lambda *a: Resp({**OK, "output": {"last": "1.00"}}), tmp_path=tmp_path)
    b2.quote("AAA", "NASD")
    assert not [c for c in s2.calls if c["path"] == "/oauth2/tokenP"]  # 캐시 재사용


def test_legacy_token_remains_available_but_cannot_verify_a_rotated_secret(tmp_path):
    old = KISClient(creds(), token_dir=tmp_path, session=FakeSession(lambda *args: None))
    old._legacy_token_path.write_text(json.dumps({"access_token": "OLD_TOKEN", "expires_at": "2099-01-01T00:00:00"}))
    assert old.token() == "OLD_TOKEN" and not old.session.calls

    candidate = replace(creds(), app_secret="REPLACEMENT_SECRET")
    session = FakeSession(lambda *args: None)
    new = KISClient(candidate, token_dir=tmp_path, session=session)
    session.post = lambda *args, **kwargs: Resp({"error_code": "DENIED"}, status=403)
    with pytest.raises(KISError, match="DENIED"):
        new.token(force=True)
    assert not new._token_path.exists()
    assert old.token() == "OLD_TOKEN"

    session.post = lambda *args, **kwargs: Resp({"access_token": "FRESH_TOKEN",
                                                "access_token_token_expired": "2099-01-01 00:00:00"})
    assert new.token(force=True) == "FRESH_TOKEN"
    assert KISClient(candidate, token_dir=tmp_path, session=session).token() == "FRESH_TOKEN"
    assert KISClient(creds(), token_dir=tmp_path).token() == "OLD_TOKEN"


@pytest.mark.parametrize(("field", "code", "invalid"), [
    ("error_code", "EGW00103", True),
    ("error_code", "EGW00105", True),
    ("msg_cd", "EGW00304", True),
    ("error_code", "EGW00101", False),
    ("error_code", "EGW00102", False),
    ("error_code", "EGW00104", False),
    ("error_code", "EGW00121", False),
    ("error_code", "EGW00123", False),
    ("error_code", "EGW00133", False),
    ("msg_cd", "EGW00201", False),
    ("msg_cd", "EGW00206", False),
    ("msg_cd", "503", False),
])
def test_token_response_classifies_only_explicit_key_rejections(tmp_path, field, code, invalid):
    session = FakeSession(lambda *args: None)
    session.post = lambda *args, **kwargs: Resp({field: code}, status=403)
    client = KISClient(creds(), token_dir=tmp_path, session=session)
    with pytest.raises(KISError) as exc:
        client.token(force=True)
    assert exc.value.tr_id == "tokenP"
    assert exc.value.msg_cd == code
    assert exc.value.invalid_app_credentials is invalid
    assert not list(tmp_path.iterdir())


def test_token_reissued_when_expired(tmp_path):
    seen = {"n": 0}

    def route(method, path, tr_id, params, body):
        seen["n"] += 1
        if seen["n"] == 1:
            return Resp({"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다."})
        return Resp({**OK, "output": {"last": "5.00"}})

    b, s = make_broker(route, tmp_path=tmp_path)
    assert b.quote("AAA", "NASD")[0] == D("5.00")
    assert len([c for c in s.calls if c["path"] == "/oauth2/tokenP"]) == 2


def test_rate_limit_retry(tmp_path):
    seen = {"n": 0}

    def route(*a):
        seen["n"] += 1
        if seen["n"] < 3:
            return Resp({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."})
        return Resp({**OK, "output": {"last": "5.00"}})

    b, _ = make_broker(route, tmp_path=tmp_path)
    assert b.quote("AAA", "NASD")[0] == D("5.00")


# ------------------------------------------------------------------ 잔고


def holding(sym, qty, price, ex):
    return {"ovrs_pdno": sym, "ovrs_item_name": sym + " ETF", "ovrs_cblc_qty": str(qty), "ord_psbl_qty": str(qty),
            "pchs_avg_pric": "50.0000", "now_pric2": price, "ovrs_excg_cd": ex}


def test_positions_real_with_paging(tmp_path):
    def route(method, path, tr_id, params, body):
        assert tr_id == "TTTS3012R"
        assert params["OVRS_EXCG_CD"] == "NASD" and params["TR_CRCY_CD"] == "USD"
        if not params["CTX_AREA_NK200"]:
            return Resp({**OK, "output1": [holding("IEF", 209, "90.24", "NASD")], "ctx_area_fk200": "FK", "ctx_area_nk200": "NK"},
                        headers={"tr_cont": "M"})
        return Resp({**OK, "output1": [holding("IAU", 445, "72.34", "AMEX"), holding("OLD", 0, "1", "NYSE")]},
                    headers={"tr_cont": "D"})

    b, s = make_broker(route, tmp_path=tmp_path)
    pos = b.positions()
    assert set(pos) == {"IEF", "IAU"}  # 수량 0 제외
    assert pos["IAU"].exchange == "AMEX" and pos["IAU"].price == D("72.34") and pos["IAU"].qty == 445
    calls = api_calls(s)
    assert len(calls) == 2
    assert calls[1]["headers"]["tr_cont"] == "N" and calls[1]["params"]["CTX_AREA_FK200"] == "FK"


def test_positions_mock_queries_each_exchange(tmp_path):
    by_ex = {"NASD": [holding("IEF", 1, "90", "NASD")], "NYSE": [], "AMEX": [holding("IAU", 2, "72", "AMEX")]}
    b, s = make_broker(lambda m, p, t, params, body: Resp({**OK, "output1": by_ex[params["OVRS_EXCG_CD"]]}), env="mock", tmp_path=tmp_path)
    assert set(b.positions()) == {"IEF", "IAU"}
    assert [c["params"]["OVRS_EXCG_CD"] for c in api_calls(s)] == ["NASD", "NYSE", "AMEX"]
    assert all(c["tr_id"] == "VTTS3012R" for c in api_calls(s))


@pytest.mark.parametrize("source,expected", [("usd", D("1234.56")), ("usd+krw", D("5000.00"))])
def test_snapshot_cash_from_buying_power(tmp_path, source, expected):
    def route(method, path, tr_id, params, body):
        if path.endswith("inquire-balance"):
            return Resp({**OK, "output1": [holding("IEF", 1, "90.24", "NASD")]})
        if path.endswith("inquire-psamount"):
            assert tr_id == "TTTS3007R"
            assert params["ITEM_CD"] == "IEF" and params["OVRS_EXCG_CD"] == "NASD" and params["OVRS_ORD_UNPR"] == "90.24"
            return Resp({**OK, "output": {"ord_psbl_frcr_amt": "1234.56", "echm_af_ord_psbl_amt": "5000.00"}})
        raise AssertionError(path)

    b, _ = make_broker(route, tmp_path=tmp_path, cash_source=source)
    snap = b.snapshot()
    assert snap.cash == expected and snap.cash_note


def test_snapshot_cash_falls_back_to_deposit_when_no_holdings(tmp_path):
    def route(method, path, tr_id, params, body):
        if path.endswith("inquire-balance"):
            return Resp({**OK, "output1": []})
        if path.endswith("inquire-present-balance"):
            assert tr_id == "CTRP6504R" and params["NATN_CD"] == "840" and params["WCRC_FRCR_DVSN_CD"] == "02"
            return Resp({**OK, "output1": [], "output2": [{"crcy_cd": "USD", "frcr_dncl_amt_2": "999.99"}], "output3": {}})
        raise AssertionError(path)

    b, _ = make_broker(route, tmp_path=tmp_path)
    assert b.snapshot().cash == D("999.99")


@pytest.mark.parametrize("source,expected", [("usd", D("1234.56")), ("usd+krw", D("5000.00"))])
def test_empty_account_uses_target_for_buying_power(tmp_path, source, expected):
    def route(method, path, tr_id, params, body):
        if path.endswith("inquire-balance"):
            return Resp({**OK, "output1": []})
        if path.endswith("/price"):
            assert params["SYMB"] == "IAU"
            return Resp({**OK, "output": {"last": "72.34" if params["EXCD"] == "AMS" else "0"}})
        if path.endswith("inquire-psamount"):
            assert params["ITEM_CD"] == "IAU"
            assert params["OVRS_EXCG_CD"] == "AMEX"
            assert params["OVRS_ORD_UNPR"] == "72.34"
            return Resp({**OK, "output": {"ord_psbl_frcr_amt": "1234.56", "echm_af_ord_psbl_amt": "5000.00"}})
        raise AssertionError(path)

    b, _ = make_broker(route, tmp_path=tmp_path, cash_source=source)
    snap = b.snapshot(cash_reference=Target("IAU", D("1")))
    assert snap.positions == {}
    assert snap.cash == expected
    assert "주문가능금액" in snap.cash_note


def test_empty_account_with_krw_requires_cash_reference(tmp_path):
    def route(method, path, tr_id, params, body):
        assert path.endswith("inquire-balance")
        return Resp({**OK, "output1": []})

    b, _ = make_broker(route, tmp_path=tmp_path, cash_source="usd+krw")
    with pytest.raises(KISError, match="목표 종목"):
        b.snapshot()


def test_empty_account_does_not_hide_reference_quote_failure(tmp_path):
    def route(method, path, tr_id, params, body):
        if path.endswith("inquire-balance"):
            return Resp({**OK, "output1": []})
        assert path.endswith("/price")
        return Resp({**OK, "output": {"last": "0"}})

    b, _ = make_broker(route, tmp_path=tmp_path, cash_source="usd+krw")
    with pytest.raises(KISError, match="NOPRICE"):
        b.snapshot(cash_reference=Target("IAU", D("1")))


# ------------------------------------------------------------------ 시세


def test_quote_auto_detects_exchange(tmp_path):
    prices = {"NAS": "", "NYS": "0", "AMS": "72.3400"}

    def route(method, path, tr_id, params, body):
        assert tr_id == "HHDFS00000300" and params["SYMB"] == "IAU"
        return Resp({**OK, "output": {"last": prices[params["EXCD"]]}})

    b, s = make_broker(route, tmp_path=tmp_path)
    assert b.quote("IAU") == (D("72.3400"), "AMEX")
    prices["AMS"] = "75.00"
    assert b.quote("IAU") == (D("75.00"), "AMEX")
    assert [c["params"]["EXCD"] for c in api_calls(s)] == ["NAS", "NYS", "AMS", "AMS"]


def test_quote_with_explicit_exchange_fetches_new_price(tmp_path):
    prices = iter(["100.00", "125.00", "0"])
    b, s = make_broker(lambda *a: Resp({**OK, "output": {"last": next(prices)}}), tmp_path=tmp_path)

    assert b.quote("AAA", "NASD") == (D("100.00"), "NASD")
    assert b.quote("AAA", "NASD") == (D("125.00"), "NASD")
    with pytest.raises(KISError, match="NOPRICE"):
        b.quote("AAA", "NASD")
    assert len(api_calls(s)) == 3


# ------------------------------------------------------------------ 주문


@pytest.mark.parametrize(
    "env,side,tr_id,sll_type",
    [("real", Side.BUY, "TTTT1002U", ""), ("real", Side.SELL, "TTTT1006U", "00"),
     ("mock", Side.BUY, "VTTT1002U", ""), ("mock", Side.SELL, "VTTT1001U", "00")],
)
def test_order_body(tmp_path, env, side, tr_id, sll_type):
    b, s = make_broker(lambda *a: Resp({**OK, "output": {"ODNO": "0030123456", "ORD_TMD": "233001"}}), env=env, tmp_path=tmp_path)
    res = b.place_order(side, "IAU", "AMEX", 17, D("72.71"))
    assert res.ok and res.order_no == "0030123456"
    (call,) = api_calls(s)
    assert call["method"] == "POST" and call["tr_id"] == tr_id
    assert call["body"] == {
        "CANO": "12345678", "ACNT_PRDT_CD": "01", "OVRS_EXCG_CD": "AMEX", "PDNO": "IAU", "ORD_QTY": "17",
        "OVRS_ORD_UNPR": "72.71", "CTAC_TLNO": "", "MGCO_APTM_ODNO": "", "SLL_TYPE": sll_type,
        "ORD_SVR_DVSN_CD": "0", "ORD_DVSN": "00",
    }


def test_mock_sell_tr_id_override(tmp_path, monkeypatch):
    monkeypatch.setenv("KIS_MOCK_SELL_TR_ID", "VTTT1006U")
    b, s = make_broker(lambda *a: Resp({**OK, "output": {"ODNO": "1"}}), env="mock", tmp_path=tmp_path)
    b.place_order(Side.SELL, "IAU", "AMEX", 1, D("70"))
    assert api_calls(s)[0]["tr_id"] == "VTTT1006U"


def test_order_rejected(tmp_path):
    b, _ = make_broker(lambda *a: Resp({"rt_cd": "1", "msg_cd": "APBK0952", "msg1": "주문가능금액을 초과 했습니다"}), tmp_path=tmp_path)
    res = b.place_order(Side.BUY, "IAU", "AMEX", 1, D("70"))
    assert not res.ok and "APBK0952" in res.message


def test_order_timeout_is_not_retried(tmp_path):
    b, s = make_broker(lambda *a: requests.Timeout("read timeout"), tmp_path=tmp_path)
    res = b.place_order(Side.BUY, "IAU", "AMEX", 1, D("70"))
    assert not res.ok and "확인" in res.message
    assert len(api_calls(s)) == 1


# ------------------------------------------------------------------ 미체결


def test_open_orders(tmp_path):
    def route(method, path, tr_id, params, body):
        assert path.endswith("inquire-nccs") and tr_id == "TTTS3018R" and params["OVRS_EXCG_CD"] == "NASD"
        return Resp({**OK, "output": [
            {"odno": "0001", "pdno": "IAU", "sll_buy_dvsn_cd": "01", "ft_ord_qty": "10", "ft_ccld_qty": "4",
             "nccs_qty": "6", "ft_ord_unpr3": "71.97", "ovrs_excg_cd": "AMEX"},
            {"odno": "0002", "pdno": "IEF", "sll_buy_dvsn_cd": "02", "ft_ord_qty": "1", "ft_ccld_qty": "1",
             "nccs_qty": "0", "ft_ord_unpr3": "90.70", "ovrs_excg_cd": "NASD"},
        ]})

    b, _ = make_broker(route, tmp_path=tmp_path)
    (o,) = b.open_orders()
    assert (o.order_no, o.symbol, o.side, o.remaining_qty, o.exchange) == ("0001", "IAU", Side.SELL, 6, "AMEX")


def test_open_orders_mock_falls_back_to_ccnl(tmp_path):
    def route(method, path, tr_id, params, body):
        if path.endswith("inquire-nccs"):
            return Resp({"rt_cd": "1", "msg_cd": "OPSQ0002", "msg1": "모의투자에서는 해당업무가 제공되지 않습니다."})
        assert tr_id == "VTTS3035R" and params["PDNO"] == "" and params["CCLD_NCCS_DVSN"] == "00"
        return Resp({**OK, "output": [
            {"odno": "0003", "pdno": "VNQ", "sll_buy_dvsn_cd": "02", "ft_ord_qty": "2", "ft_ccld_qty": "0",
             "nccs_qty": "2", "ft_ord_unpr3": "96.72", "ovrs_excg_cd": "AMEX"},
        ]})

    b, _ = make_broker(route, env="mock", tmp_path=tmp_path)
    assert [o.order_no for o in b.open_orders()] == ["0003"]


@pytest.mark.parametrize('currency,amount', [('USD', '6500.55'), ('KRW', '6500.55'), ('USD', None)])
def test_overseas_total_requires_valid_usd_without_summing_balances(tmp_path, currency, amount):
    def route(method, path, tr_id, params, body):
        assert method == 'GET' and params['ITEM_CD'] == 'IAU' and params['OVRS_ORD_UNPR'] == '68.15'
        return Resp({**OK, 'output': {'tr_crcy_cd': currency, 'ovrs_ord_psbl_amt': amount,
                                       'ord_psbl_frcr_amt': '3010.25', 'sll_ruse_psbl_amt': '3500.75'}})
    broker, _ = make_broker(route, tmp_path=tmp_path)
    if currency == 'USD' and amount is not None:
        assert broker.overseas_buying_power_usd('IAU', 'AMEX', D('68.15')) == D('6500.55')
    else:
        with pytest.raises(KISError):
            broker.overseas_buying_power_usd('IAU', 'AMEX', D('68.15'))
