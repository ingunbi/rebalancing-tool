"""외부 접속용 비밀번호와 서버 세션. 주문·계좌 API에는 접근하지 않습니다.

설정에는 scrypt 해시만 저장합니다. 브라우저에는 무작위 세션 쿠키만 발급하고,
비밀번호 추측 제한은 접속 IP와 무관하게 서버 전체에 적용합니다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .config import ConfigError

COOKIE_NAME = "rebalance_session"
SESSION_TTL = 12 * 60 * 60
MAX_CONFIG_BYTES = 8192
SCRYPT_N, SCRYPT_R, SCRYPT_P = 131072, 8, 1
HASH_PREFIX = f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}"
_HASH_RE = re.compile(r"scrypt\$131072\$8\$1\$([0-9a-f]{32})\$([0-9a-f]{64})")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


class AuthError(Exception):
    """인증 실패 응답에 사용할 값. 사용자 입력이나 해시는 포함하지 않습니다."""

    def __init__(self, status: int, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after


def _password_bytes(password) -> bytes | None:
    if not isinstance(password, str) or not password or len(password) > 256:
        return None
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return encoded if len(encoded) <= 1024 else None


def _derive(password: bytes, salt: bytes) -> bytes:
    # OpenSSL 기본 maxmem은 이 work factor보다 낮을 수 있으므로 명시합니다.
    return hashlib.scrypt(password, salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                          dklen=32, maxmem=256 * 1024 * 1024)


def hash_password(password: str) -> str:
    """새 salt로 해시를 만듭니다. 요청한 6자리 비밀번호도 지원합니다."""
    encoded = _password_bytes(password)
    if encoded is None or len(password) < 6:
        raise ConfigError("웹 비밀번호는 6~256자로 설정해 주세요.")
    salt = secrets.token_bytes(16)
    return f"{HASH_PREFIX}${salt.hex()}${_derive(encoded, salt).hex()}"


def _parse_hash(password_hash: str) -> tuple[bytes, bytes]:
    match = _HASH_RE.fullmatch(password_hash) if isinstance(password_hash, str) else None
    if match is None:
        # 저장 파일에서 임의의 scrypt 연산량을 지정할 수 없도록 형식/인수를 고정합니다.
        raise ConfigError("웹 비밀번호 설정의 해시 형식이 올바르지 않습니다.")
    return bytes.fromhex(match[1]), bytes.fromhex(match[2])


def save_password(path: str | Path, password: str) -> None:
    """평문을 저장하지 않고 본인만 읽을 수 있는 파일로 원자적으로 교체합니다."""
    path = Path(path)
    encoded = {"version": 1, "password_hash": hash_password(password)}
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(encoded, out)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
        temporary = None
    except OSError:
        raise ConfigError("웹 비밀번호 설정을 저장하지 못했습니다.") from None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate setting")
        result[key] = value
    return result


def _positive(value, label: str, *, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be positive")
    if integer and not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


class PasswordAuth:
    """비밀번호 확인, 전역 실패 제한, 만료 가능한 메모리 세션을 관리합니다.

    세션은 12시간의 절대 만료를 가지며 요청 시 연장하지 않습니다. 서버를
    재시작하거나 새 PasswordAuth를 만들면 기존 세션은 모두 무효가 됩니다.
    """

    def __init__(self, password_hash: str, *, now: Callable[[], float] = time.monotonic,
                 session_ttl: int = SESSION_TTL, max_sessions: int = 32,
                 failure_limit: int = 5, lockout_seconds: int = 900):
        self._salt, self._digest = _parse_hash(password_hash)
        self.now = now
        self.session_ttl = _positive(session_ttl, "session_ttl", integer=True)
        self.max_sessions = _positive(max_sessions, "max_sessions", integer=True)
        self.failure_limit = _positive(failure_limit, "failure_limit", integer=True)
        self.lockout_seconds = _positive(lockout_seconds, "lockout_seconds", integer=True)
        self._sessions: dict[bytes, float] = {}
        self._failures: deque[float] = deque()
        self._blocked_until = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> PasswordAuth:
        try:
            with Path(path).open("rb") as file:
                raw = file.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError("too large")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
            if not isinstance(data, dict) or set(data) != {"version", "password_hash"} or type(data["version"]) is not int or data["version"] != 1:
                raise ValueError("invalid schema")
            return cls(data["password_hash"], **kwargs)
        except (OSError, UnicodeError, ValueError, TypeError):
            raise ConfigError("웹 비밀번호 설정을 읽을 수 없습니다. 인증 없이 시작하지 않습니다.") from None

    def _prune(self, now: float) -> None:
        for digest, expires in list(self._sessions.items()):
            if expires <= now:
                del self._sessions[digest]
        while self._failures and self._failures[0] <= now - self.lockout_seconds:
            self._failures.popleft()

    @staticmethod
    def _token_digest(token: str) -> bytes:
        return hashlib.sha256(token.encode("ascii")).digest()

    @staticmethod
    def _cookie_token(header: str | None) -> str | None:
        if not isinstance(header, str) or len(header) > 8192 or any(c in header for c in "\r\n\x00"):
            return None
        token = None
        for item in header.split(";"):
            name, sep, value = item.strip().partition("=")
            if name != COOKIE_NAME:
                continue
            if token is not None or not sep or _TOKEN_RE.fullmatch(value) is None:
                return None
            token = value
        return token

    def login(self, password: str) -> str:
        with self._lock:
            now = self.now()
            self._prune(now)
            if self._blocked_until > now:
                raise AuthError(429, "로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.",
                                max(1, math.ceil(self._blocked_until - now)))
            candidate = _password_bytes(password)
            if candidate is None or not hmac.compare_digest(_derive(candidate, self._salt), self._digest):
                self._failures.append(now)
                if len(self._failures) >= self.failure_limit:
                    self._blocked_until = now + self.lockout_seconds
                    self._failures.clear()
                    raise AuthError(429, "로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.", self.lockout_seconds)
                raise AuthError(401, "비밀번호가 올바르지 않습니다.")
            self._failures.clear()
            token = secrets.token_urlsafe(32)
            while self._token_digest(token) in self._sessions:
                token = secrets.token_urlsafe(32)
            while len(self._sessions) >= self.max_sessions:
                del self._sessions[next(iter(self._sessions))]
            self._sessions[self._token_digest(token)] = now + self.session_ttl
            return token

    def authenticated(self, cookie_header: str | None) -> bool:
        token = self._cookie_token(cookie_header)
        if token is None:
            return False
        with self._lock:
            self._prune(self.now())
            return self._token_digest(token) in self._sessions

    def logout(self, cookie_header: str | None) -> None:
        token = self._cookie_token(cookie_header)
        if token is None:
            return
        with self._lock:
            self._sessions.pop(self._token_digest(token), None)

    def cookie_header(self, token: str, *, secure: bool) -> str:
        if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
            raise ValueError("invalid session token")
        return f"{COOKIE_NAME}={token}; Path=/; Max-Age={self.session_ttl}; HttpOnly; SameSite=Strict" + ("; Secure" if secure else "")

    @staticmethod
    def clear_cookie_header(*, secure: bool) -> str:
        return f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict" + ("; Secure" if secure else "")
