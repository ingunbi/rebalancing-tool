"""Run the existing WebApp demo inside a browser worker's in-memory filesystem."""

import json
from datetime import datetime
from pathlib import Path

import requests

from kis_rebalancer.domestic import AccountProvider
from kis_rebalancer.history import KST, MemoryHistoryStore, demo_records
from kis_rebalancer.web import WebApp, demo_factory

ROOT = Path("/balance-demo")


def offline_request(*args, **kwargs):
    raise requests.ConnectionError("공개 데모는 증권사에 연결하지 않습니다.")


requests.sessions.Session.request = offline_request
app = WebApp(
    targets_path=ROOT / "targets.example.yaml",
    broker_factory=demo_factory(),
    token="browser-demo",
    log_dir=ROOT / "logs",
    account_provider=AccountProvider(env_file=ROOT / "empty.env", demo=True),
    history=MemoryHistoryStore(demo_records(datetime.now(KST).date())),
)


def handle(method: str, path: str, headers: str, body: str) -> str:
    if not path.startswith("/api/"):
        raise ValueError("Expected a demo API path")
    response = app.handle(method, path, json.loads(headers), body.encode())
    return json.dumps([response.status, response.body.decode()])
