"""한국투자증권 Open API 저수준 HTTP 클라이언트: 토큰 발급·캐시, 호출 속도 제한, 오류 처리, 연속조회."""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from .config import Credentials

BASE_URLS = {
    "real": "https://openapi.koreainvestment.com:9443",
    "mock": "https://openapivts.koreainvestment.com:29443",
}
# 초당 호출 제한보다 여유 있게 간격을 둡니다.
MIN_INTERVAL = {"real": 0.07, "mock": 0.55}

RATE_LIMIT_CODES = {"EGW00201"}  # 초당 거래건수 초과
TOKEN_EXPIRED_CODES = {"EGW00123", "EGW00121"}  # 기간 만료 / 유효하지 않은 토큰
# KIS Developers EGW 표의 App Key 및 개인 App Secret 거부 코드.
INVALID_APP_CREDENTIAL_CODES = {"EGW00103", "EGW00105", "EGW00304"}


class KISError(RuntimeError):
    def __init__(self, msg_cd: str, msg: str, tr_id: str = ""):
        self.msg_cd, self.msg, self.tr_id = msg_cd, msg, tr_id
        super().__init__(f"[{msg_cd}] {msg}" + (f" (tr_id={tr_id})" if tr_id else ""))

    @property
    def invalid_app_credentials(self) -> bool:
        return self.msg_cd in INVALID_APP_CREDENTIAL_CODES


class KISClient:
    def __init__(self, creds: Credentials, *, token_dir: Path | None = None, session: requests.Session | None = None):
        self.creds = creds
        self.base_url = BASE_URLS[creds.env]
        self.session = session or requests.Session()
        self._min_interval = MIN_INTERVAL[creds.env]
        self._last_call = 0.0
        key_id = hashlib.sha256(creds.app_key.encode()).hexdigest()[:10]
        pair_id = hashlib.sha256(f"{creds.app_key}\0{creds.app_secret}".encode()).hexdigest()[:24]
        cache_dir = token_dir or Path.cwd()
        self._legacy_token_path = cache_dir / f".kis_token-{creds.env}-{key_id}.json"
        self._token_path = cache_dir / f".kis_token-{creds.env}-{pair_id}.json"
        self._token: str | None = None
        self._token_expires: datetime | None = None

    # ------------------------------------------------------------ 토큰

    def _load_cached_token(self) -> bool:
        try:
            try:
                raw = self._token_path.read_text()
            except FileNotFoundError:
                raw = self._legacy_token_path.read_text()
            data = json.loads(raw)
            expires = datetime.fromisoformat(data["expires_at"])
        except (OSError, ValueError, KeyError):
            return False
        if expires - datetime.now() < timedelta(minutes=10):
            return False
        self._token, self._token_expires = data["access_token"], expires
        return True

    def _issue_token(self) -> None:
        """접근토큰 발급. 유효기간 24시간, 재발급은 1분에 1회로 제한되므로 파일에 캐시합니다."""
        resp = self.session.post(
            f"{self.base_url}/oauth2/tokenP",
            json={"grant_type": "client_credentials", "appkey": self.creds.app_key, "appsecret": self.creds.app_secret},
            timeout=10,
        )
        data = _json(resp)
        if "access_token" not in data:
            code = str(data.get("error_code") or data.get("msg_cd") or resp.status_code)
            message = data.get("error_description") or data.get("msg1") or resp.text[:200]
            raise KISError(code, message, "tokenP")
        expires_raw = data.get("access_token_token_expired")
        try:
            expires = datetime.strptime(expires_raw, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            expires = datetime.now() + timedelta(seconds=int(data.get("expires_in", 86400)))
        self._token, self._token_expires = data["access_token"], expires

        # 토큰 파일은 본인만 읽을 수 있게 0600 으로 저장
        fd = os.open(self._token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"access_token": self._token, "expires_at": expires.isoformat()}, f)

    def token(self, *, force: bool = False) -> str:
        if force or not self._token or not self._token_expires or self._token_expires - datetime.now() < timedelta(minutes=10):
            if force or not self._load_cached_token():
                self._issue_token()
        return self._token  # type: ignore[return-value]

    # ------------------------------------------------------------ 요청

    def _throttle(self) -> None:
        wait = self._min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def request(
        self,
        method: str,
        path: str,
        tr_id: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        tr_cont: str = "",
        retry: bool = True,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """API 호출. (응답 JSON, 응답 헤더)를 돌려주고 rt_cd 가 0 이 아니면 KISError."""
        retried_token = False
        for attempt in range(5 if retry else 1):
            self._throttle()
            headers = {
                "content-type": "application/json; charset=utf-8",
                "authorization": f"Bearer {self.token()}",
                "appkey": self.creds.app_key,
                "appsecret": self.creds.app_secret,
                "tr_id": tr_id,
                "custtype": "P",
                "tr_cont": tr_cont,
            }
            resp = self.session.request(
                method, f"{self.base_url}{path}", headers=headers, params=params, json=body, timeout=15
            )
            data = _json(resp)
            msg_cd = str(data.get("msg_cd", ""))

            if retry and msg_cd in RATE_LIMIT_CODES:
                time.sleep(0.5 * (attempt + 1))
                continue
            if retry and msg_cd in TOKEN_EXPIRED_CODES and not retried_token:
                retried_token = True
                self.token(force=True)
                continue
            if data.get("rt_cd") != "0":
                raise KISError(msg_cd or str(resp.status_code), str(data.get("msg1", resp.text[:200])).strip(), tr_id)
            return data, {k.lower(): v for k, v in resp.headers.items()}
        raise KISError("EGW00201", "초당 호출 제한으로 재시도했지만 실패했습니다.", tr_id)

    def get_all(
        self,
        path: str,
        tr_id: str,
        params: dict[str, Any],
        *,
        list_key: str = "output1",
        ctx_fk: str = "CTX_AREA_FK200",
        ctx_nk: str = "CTX_AREA_NK200",
        max_pages: int = 20,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """연속조회(tr_cont)를 따라가며 list_key 목록을 모두 모읍니다. (목록, 마지막 응답)"""
        rows: list[dict[str, Any]] = []
        params = dict(params)
        tr_cont = ""
        for _ in range(max_pages):
            data, headers = self.request("GET", path, tr_id, params=params, tr_cont=tr_cont)
            page = data.get(list_key) or []
            rows.extend(page if isinstance(page, list) else [page])
            if headers.get("tr_cont") not in ("M", "F"):
                return rows, data
            params[ctx_fk] = data.get(ctx_fk.lower(), "")
            params[ctx_nk] = data.get(ctx_nk.lower(), "")
            tr_cont = "N"
        return rows, data


def _json(resp: requests.Response) -> dict[str, Any]:
    try:
        return resp.json()
    except ValueError:
        return {"rt_cd": "-1", "msg_cd": str(resp.status_code), "msg1": resp.text[:200]}
