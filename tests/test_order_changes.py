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
        self.remaining = 37
        self.posts = []
        self.response_lost = False
        self.side = "02"

    def get_all(self, path, tr_id, params, **options):
        assert params["ACNT_PRDT_CD"] == self.creds.product_code
        if tr_id == "TTTS3018R":
            return [{"odno": "00123", "pdno": "SPYM", "nccs_qty": str(self.remaining),
                     "ft_ord_qty": "50", "ft_ccld_qty": "13", "ft_ord_unpr3": "86.25",
                     "ovrs_excg_cd": "NYSE", "sll_buy_dvsn_cd": "02", "ord_dt": "20261208"}], {}
        assert tr_id == "TTTC0084R" and options["list_key"] == "output"
        return [{"odno": "00123", "pdno": "379800", "psbl_qty": str(self.remaining), "ord_unpr": "10000",
                 "ord_gno_brno": "12345", "excg_id_dvsn_cd": "KRX", "ord_dvsn_cd": "00",
                 "sll_buy_dvsn_cd": self.side}], {}

    def request(self, method, path, tr_id, *, body, retry):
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


def draft(action="cancel", *, symbol="379800", old_price="10000", price="10100"):
    return {"order_no": "00123", "date": "2026-12-08", "symbol": symbol, "remaining_qty": 37,
            "old_price": old_price, "action": action, **({"price": price} if action == "amend" else {})}


@pytest.mark.parametrize("kind,product", [("pension", "22"), ("domestic", "01"), ("isa", "01")])
@pytest.mark.parametrize("action,code,price", [("cancel", "02", "0"), ("amend", "01", "10100")])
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
    assert tr == "TTTC0013U" and body["KRX_FWDG_ORD_ORGNO"] == "12345"
    assert body["ORGN_ODNO"] == "00123" and body["ORD_QTY"] == "37"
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


def test_pending_sale_with_linked_automatic_buy_shows_website_cancel_path(tmp_path):
    client = Transport()
    client.side = "01"
    app = setup_app(tmp_path, client)
    app.kr_orders.save({"id": "job", "identity": identity(client), "state": "waiting",
                        "sales": [{"symbol": "379800", "order_no": "00123"}]}, queue=True)
    status, result = post(app, "pension", "prepare", draft())
    assert status == 400 and "자동 매수 대기를 취소" in result["error"]
    assert not client.posts


def test_us_price_change_uses_exchange_and_confirmed_remaining_quantity(tmp_path):
    client = Transport("01")
    app = setup_app(tmp_path, client)
    status, result = post(app, "us", "prepare", draft("amend", symbol="SPYM", old_price="86.25", price="86.30"))
    assert status == 200 and not client.posts
    assert post(app, "us", "execute", {**result, "confirm": True})[1]["state"] == "accepted"
    (_, tr, body), = client.posts
    assert tr == "TTTT1004U" and body["OVRS_EXCG_CD"] == "NYSE"
    assert body["ORD_QTY"] == "37" and body["OVRS_ORD_UNPR"] == "86.30"
