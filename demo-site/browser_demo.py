"""Run the existing WebApp demo inside a browser worker's in-memory filesystem."""

import json
from datetime import datetime
from pathlib import Path

import requests

from kis_rebalancer.demo import HOLDINGS, DemoBroker
from kis_rebalancer.domestic import AccountProvider
from kis_rebalancer.history import KST, MemoryHistoryStore, demo_records, entries_from_overview
from kis_rebalancer.web import WebApp

ROOT = Path("/balance-demo")


def offline_request(*args, **kwargs):
    raise requests.ConnectionError("공개 데모는 증권사에 연결하지 않습니다.")


requests.sessions.Session.request = offline_request

# Keep whole shares and the original quotes. Together with the four KRW
# accounts, this starts the public demo at roughly ₩20 million.
holdings = {
    symbol: (name, exchange, max(1, round(qty / 10)), avg_price, price)
    for symbol, (name, exchange, qty, avg_price, price) in HOLDINGS.items()
}
broker = DemoBroker(holdings=holdings)
app = WebApp(
    targets_path=ROOT / "targets.example.yaml",
    broker_factory=lambda settings: broker,
    token="browser-demo",
    log_dir=ROOT / "logs",
    account_provider=AccountProvider(env_file=ROOT / "empty.env", demo=True),
)
app.history = MemoryHistoryStore(
    demo_records(datetime.now(KST).date(), closing_accounts=entries_from_overview(app.overview()))
)


def handle(method: str, path: str, headers: str, body: str) -> str:
    if not path.startswith("/api/"):
        raise ValueError("Expected a demo API path")
    response = app.handle(method, path, json.loads(headers), body.encode())
    return json.dumps([response.status, response.body.decode()])
