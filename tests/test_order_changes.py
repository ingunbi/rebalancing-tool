"""Check order-change confirmations with a fake broker transport."""

from datetime import datetime
import json
from zoneinfo import ZoneInfo

import pytest
import requests

from kis_rebalancer import web
from kis_rebalancer.config import Credentials
from kis_rebalancer.kis import KISOverseasBroker
from kis_rebalancer.kr_orders import OrderBroker, identity

NOW = datetime(2026, 12, 8, 11, tzinfo=ZoneInfo("Asia/Seoul"))


class Transport:
    def __init__(self, product="22"):
        self.creds = Credentials("real", "key", "secret", "12345678", product)
        self.remaining = 621
        self.posts = []
        self.gets = []
        self.response_lost = False
        self.side = "02"

    def get_all(self, path, tr_id, params, **options):
        assert params["ACNT_PRDT_CD"] == self.creds.product_code
        if tr_id == "TTTS3018R":
            return [{"odno": "00123", "pdno": "SPYM", "nccs_qty": str(self.remaining),
                     "ft_ord_qty": "636", "ft_ccld_qty": "15", "ft_ord_unpr3": "86.25",
                     "ovrs_excg_cd": "NYSE", "sll_buy_dvsn_cd": "02", "ord_dt": "20261208"}], {}
        assert tr_id == "TTTC0084R" and options["list_key"] == "output"
        return [{"odno": "00123", "pdno": "379800", "psbl_qty": str(self.remaining), "ord_unpr": "21380",
                 "ord_gno_brno": "91254", "excg_id_dvsn_cd": "KRX", "ord_dvsn_cd": "00",
                 "sll_buy_dvsn_cd": self.side}], {}

    def request(self, method, path, tr_id, *, body=None, retry=True, params=None):
        if method == "GET":
            self.gets.append((tr_id, params))
            if tr_id == "FHKST01010200":
                return {"output1": {"bidp1": "21375", "bidp_rsqn1": "40", "askp1": "21390", "askp_rsqn1": "500"}}, {}
            assert tr_id == "HHDFS76200100" and params["EXCD"] == "NYS"
            return {"output2": {"pbid1": "86.20", "vbid1": "300", "pask1": "86.24", "vask1": "100"}}, {}
        assert method == "POST" and retry is False
        self.posts.append((path, tr_id, body))
        if self.response_lost:
            raise requests.Timeout
        return {"output": {"ODNO": "00888"}}, {}


def setup_app(tmp_path, transport):
    class Provider:
        def execution_client(self, kind):
            return transport

    p = tmp_path / "targets.yaml"
    p.write_text("targets:\n  - {symbol: SPYM, weight: 1}\n")
    broker = KISOverseasBroker(transport.creds, client=transport)
    app = web.WebApp(targets_path=p, broker_factory=lambda _: broker,
                     token="test", account_provider=Provider(), allowed_hosts={"localhost"})
    app.kr_orders.broker_factory = lambda client: OrderBroker(client, now=lambda: NOW)
    return app


def post(app, kind, operation, data, token="test"):
    reply = app.handle("POST", f"/api/{kind}/orders/change/{operation}",
                       {"Host": "localhost", "X-Rebalancer-Token": token}, json.dumps(data).encode())
    return reply.status, json.loads(reply.body)


def draft(action="cancel", *, symbol="379800", old_price="21380", price="21385"):
    return {"order_no": "00123", "date": "2026-12-08", "symbol": symbol, "remaining_qty": 621,
            "old_price": old_price, "action": action, **({"price": price} if action == "amend" else {})}


@pytest.mark.parametrize("kind,product", [("pension", "22"), ("domestic", "01"), ("isa", "01")])
@pytest.mark.parametrize("action,code,price", [("cancel", "02", "0"), ("amend", "01", "21385")])
def test_only_the_reviewed_kr_remaining_quantity_is_sent(tmp_path, kind, product, action, code, price):
    client = Transport(product)
    app = setup_app(tmp_path, client)
    status, result = post(app, kind, "prepare", draft(action))
    assert status == 200 and not client.posts
    payload = {**result, "confirm": True}
    assert post(app, kind, "execute", payload, token="")[0] == 403
    assert post(app, kind, "execute", payload)[1]["state"] == "accepted"
    assert post(app, kind, "execute", payload)[0] == 400
    (_, tr, body), = client.posts
    assert tr == "TTTC0013U" and body["KRX_FWDG_ORD_ORGNO"] == "91254"
    assert body["ORGN_ODNO"] == "00123" and body["ORD_QTY"] == "621"
    assert body["QTY_ALL_ORD_YN"] == "N" and body["EXCG_ID_DVSN_CD"] == "KRX"
    assert body["RVSE_CNCL_DVSN_CD"] == code and body["ORD_UNPR"] == price


def test_remaining_quantity_change_after_review_requires_refresh(tmp_path):
    client = Transport()
    app = setup_app(tmp_path, client)
    status, result = post(app, "pension", "prepare", draft())
    assert status == 200
    client.remaining -= 10
    status, error = post(app, "pension", "execute", {**result, "confirm": True})
    assert status == 400 and "수량" in error["error"] and not client.posts


def test_uncertain_amendment_is_never_resent_after_restart(tmp_path):
    client = Transport()
    client.response_lost = True
    app = setup_app(tmp_path, client)
    status, result = post(app, "pension", "prepare", draft("amend"))
    assert status == 200
    assert post(app, "pension", "execute", {**result, "confirm": True})[1]["state"] == "unknown"
    restarted = setup_app(tmp_path, client)
    assert post(restarted, "pension", "prepare", draft("amend"))[0] == 400
    assert len(client.posts) == 1


@pytest.mark.parametrize("action", ["amend", "market"])
def test_sale_waited_on_by_automatic_buy_can_be_amended_and_stays_linked(tmp_path, action):
    client = Transport()
    client.side = "01"
    app = setup_app(tmp_path, client)
    job = {"id": "job", "kind": "pension", "identity": identity(client), "state": "waiting",
           "sales": [{"symbol": "379800", "qty": 621, "order_no": "00123"}]}
    app.kr_orders.save(job, queue=True)
    status, result = post(app, "pension", "prepare", draft())
    assert status == 400 and "자동 매수 대기를 먼저 취소" in result["error"] and not client.posts
    status, result = post(app, "pension", "prepare", draft(action))
    assert status == 200, result
    assert post(app, "pension", "execute", {**result, "confirm": True})[1]["state"] == "accepted"
    saved, = app.kr_orders.queued()
    assert saved["state"] == "waiting"
    assert saved["sales"] == [{"symbol": "379800", "qty": 621, "order_no": "00123", "amended_order_nos": ["00888"]}]


def test_amended_sale_counts_fills_of_original_and_new_order(monkeypatch):
    from datetime import date
    from kis_rebalancer import fills
    day = date(2026, 12, 8)
    entries = [{"date": "2026-12-08", "side": "sell", "symbol": "379800", "order_no": "00123", "filled_qty": "21"}]
    monkeypatch.setattr(fills, "fetch", lambda *args, **kwargs: (entries, None, None))
    broker = OrderBroker(Transport(), now=lambda: NOW)
    sale = {"symbol": "379800", "qty": 621, "order_no": "00123", "amended_order_nos": ["00888"]}
    assert not broker.sales_filled("pension", [sale], day)
    entries.append({"date": "2026-12-08", "side": "sell", "symbol": "379800", "order_no": "00888", "filled_qty": "600"})
    assert broker.sales_filled("pension", [sale], day)


def test_us_price_change_uses_exchange_and_confirmed_remaining_quantity(tmp_path):
    client = Transport("01")
    app = setup_app(tmp_path, client)
    status, result = post(app, "us", "prepare", draft("amend", symbol="SPYM", old_price="86.25", price="86.30"))
    assert status == 200 and not client.posts
    assert post(app, "us", "execute", {**result, "confirm": True})[1]["state"] == "accepted"
    (_, tr, body), = client.posts
    assert tr == "TTTT1004U" and body["OVRS_EXCG_CD"] == "NYSE"
    assert body["ORD_QTY"] == "621" and body["OVRS_ORD_UNPR"] == "86.30"


@pytest.mark.parametrize("side,expected", [("01", "21375"), ("02", "21390")])
def test_kr_quote_offers_the_opposite_best_price_without_ordering(tmp_path, side, expected):
    client = Transport("01")
    client.side = side
    app = setup_app(tmp_path, client)
    status, result = post(app, "isa", "quote", draft())
    assert status == 200 and not client.posts
    assert result["price"] == expected and result["market_order"] is True
    assert result["bid"] == {"price": "21375", "qty": "40"} and result["ask"] == {"price": "21390", "qty": "500"}


def test_us_quote_uses_order_exchange_and_has_no_market_order(tmp_path):
    client = Transport("01")
    app = setup_app(tmp_path, client)
    status, result = post(app, "us", "quote", draft(symbol="SPYM", old_price="86.25"))
    assert status == 200 and not client.posts
    assert result["price"] == "86.24" and result["market_order"] is False
    status, error = post(app, "us", "prepare", draft("market", symbol="SPYM", old_price="86.25"))
    assert status == 400 and "시장가" in error["error"] and not client.posts


@pytest.mark.parametrize("kind,product", [("pension", "22"), ("domestic", "01"), ("isa", "01")])
def test_kr_market_amend_sends_market_division_with_zero_price(tmp_path, kind, product):
    client = Transport(product)
    app = setup_app(tmp_path, client)
    status, result = post(app, kind, "prepare", draft("market"))
    assert status == 200 and not client.posts
    reply = post(app, kind, "execute", {**result, "confirm": True})[1]
    assert reply["state"] == "accepted" and "시장가 정정" in reply["message"]
    (_, tr, body), = client.posts
    assert tr == "TTTC0013U" and body["RVSE_CNCL_DVSN_CD"] == "01"
    assert body["ORD_DVSN"] == "01" and body["ORD_UNPR"] == "0" and body["ORD_QTY"] == "621"
