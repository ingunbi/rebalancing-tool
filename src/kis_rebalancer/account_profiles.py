"""Independent workspaces for accounts added through the authenticated web app."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from . import shared_settings
from .config import AccountConnection, ConfigError, Credentials, account_connection_credentials
from .domestic import AccountProvider
from .kis_client import KISClient

LABELS = {
    "us": "미국주식",
    "domestic": "국내주식",
    "isa": "ISA",
    "pension": "연금저축",
    "irp": "퇴직연금 IRP",
}
_PROFILE_ID = re.compile(r"[0-9a-f]{32}")
_AUTH_VALUE = re.compile(r"[!-~]{1,512}")
_TOKEN_CACHE = re.compile(r"\.kis_token-(real|mock)-(?:[0-9a-f]{10}|[0-9a-f]{24})\.json")
_INITIAL_TARGETS = b"targets: []\nsettings:\n  unmanaged: ignore\n"
_UNLINKED = ".unlinked.json"


class ProtectedProfile(ConfigError):
    pass


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and _PROFILE_ID.fullmatch(value) is not None


def _private_mode(info: os.stat_result) -> bool:
    if os.name == "nt":
        # On Windows the account store inherits the user directory's ACL.
        # Reparse points can redirect reads outside that tree.
        return not bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return not bool(info.st_mode & 0o077)


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not _private_mode(info):
        raise OSError("account directory is not private")


def _private_read(path: Path) -> bytes:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    before = None
    if not no_follow:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or not _private_mode(before):
            raise OSError("invalid private account file")
    flags = os.O_RDONLY | no_follow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not _private_mode(info) or info.st_size > 16384:
            raise OSError("invalid private account file")
        if before is not None and (not before.st_ino or not os.path.samestat(before, info)):
            raise OSError("private account file changed before open")
        return stream.read(16384)


def _atomic_write(path: Path, contents: bytes) -> None:
    fd, temp = tempfile.mkstemp(prefix=".saving-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _encode(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _profile_active(directory: Path) -> bool:
    try:
        _private_directory(directory)
    except FileNotFoundError:
        return False
    try:
        (directory / _UNLINKED).lstat()
    except FileNotFoundError:
        return True
    return False


class BaseUnlinkedAccounts:
    """Store base-account visibility separately from credentials and preferences."""

    def __init__(self, targets_path: Path):
        self.path = targets_path.with_name(f"{targets_path.name}.unlinked.web.json")
        try:
            data = json.loads(_private_read(self.path))
        except FileNotFoundError:
            self.kinds: frozenset[str] = frozenset()
            return
        except (OSError, ValueError) as exc:
            raise ConfigError("기본 계좌의 연결 해제 설정을 읽지 못했습니다.") from exc
        if (not isinstance(data, dict) or set(data) != {"kinds"}
                or not isinstance(data["kinds"], list)
                or not all(isinstance(kind, str) and kind in LABELS for kind in data["kinds"])
                or len(set(data["kinds"])) != len(data["kinds"])):
            raise ConfigError("기본 계좌의 연결 해제 설정을 읽지 못했습니다.")
        self.kinds = frozenset(data["kinds"])

    def unlink(self, kind: str) -> None:
        """Persist a visibility change while the caller holds the base app lock."""
        if not isinstance(kind, str) or kind not in LABELS:
            raise ConfigError("계좌 유형을 확인해 주세요.")
        if kind in self.kinds:
            return
        updated = self.kinds | {kind}
        try:
            _atomic_write(self.path, _encode({"kinds": sorted(updated)}))
        except OSError as exc:
            raise ConfigError("계좌 연결 해제를 저장하지 못했습니다.") from exc
        self.kinds = updated


@dataclass(frozen=True)
class Profile:
    id: str
    kind: str
    default_name: str
    directory: Path
    created_ns: int

    @property
    def targets_path(self) -> Path:
        return self.directory / "targets.yaml"


class ProfileStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._lock = threading.RLock()

    def get(self, id: str) -> Profile | None:
        if not _valid_id(id):
            return None
        directory = self.root / id
        try:
            _private_directory(self.root)
            if not _profile_active(directory):
                return None
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ConfigError("추가 계좌 저장 경로를 확인해 주세요.") from exc
        try:
            data = json.loads(_private_read(directory / "profile.json"))
            kind, default_name, created_ns = data["kind"], data["default_name"], data["created_ns"]
            if (kind not in LABELS or not isinstance(default_name, str) or not default_name
                    or len(default_name) > 32 or type(created_ns) is not int or created_ns <= 0):
                raise ValueError
            return Profile(id, kind, default_name, directory, created_ns)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConfigError("추가 계좌의 설정을 읽지 못했습니다.") from exc

    def list(self, *, strict: bool = True) -> list[Profile]:
        try:
            _private_directory(self.root)
            paths = list(self.root.iterdir())
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise ConfigError("추가 계좌 저장 경로를 확인해 주세요.") from exc
        profiles = []
        for path in paths:
            try:
                profile = self.get(path.name)
            except ConfigError:
                if strict:
                    raise
                continue
            if profile is not None:
                profiles.append(profile)
        return sorted(profiles, key=lambda profile: (profile.created_ns, profile.id))

    def active(self, profile: Profile) -> bool:
        """Check a previously resolved profile without loading credentials."""
        if not _valid_id(profile.id) or profile.directory != self.root / profile.id:
            return False
        try:
            _private_directory(self.root)
            return _profile_active(profile.directory)
        except OSError:
            return False

    def unlink(self, profile: Profile) -> bool:
        with self._lock:
            if self.get(profile.id) != profile:
                return False
            try:
                _atomic_write(profile.directory / _UNLINKED, _encode({"unlinked": True}))
            except OSError as exc:
                raise ConfigError("계좌 연결 해제를 저장하지 못했습니다.") from exc
            return True

    def create(self, kind: str, name: str, *, base_visible: bool = False) -> Profile:
        if not isinstance(kind, str) or kind not in LABELS:
            raise ConfigError("계좌 유형을 확인해 주세요.")
        key = f"balance.account-name.v1.{kind}"
        name = shared_settings.validate(key, name)
        with self._lock:
            try:
                self.root.mkdir(mode=0o700, exist_ok=True)
                _private_directory(self.root)
                used_names = {profile.default_name for profile in self.list() if profile.kind == kind}
                default_name = LABELS[kind]
                if base_visible or default_name in used_names:
                    ordinal = 2
                    while f"{default_name} {ordinal}" in used_names:
                        ordinal += 1
                    default_name = f"{default_name} {ordinal}"
                id = uuid.uuid4().hex
                created_ns = time.time_ns()
                directory = self.root / id
                temp = Path(tempfile.mkdtemp(prefix=".new-account-", dir=self.root))
                try:
                    _atomic_write(temp / "targets.yaml", _INITIAL_TARGETS)
                    if name:
                        shared_settings.save(temp / "targets.yaml", key, name, 0)
                    _atomic_write(temp / "profile.json", _encode({
                        "kind": kind, "default_name": default_name, "created_ns": created_ns,
                    }))
                    os.rename(temp, directory)
                finally:
                    if temp.exists():
                        shutil.rmtree(temp)
                return Profile(id, kind, default_name, directory, created_ns)
            except OSError as exc:
                raise ConfigError("추가 계좌를 저장하지 못했습니다.") from exc

    def can_delete(self, profile: Profile) -> bool:
        """Only discard the files created by an account setup that never finished."""
        try:
            _private_directory(profile.directory)
            files = {path.name: path for path in profile.directory.iterdir()}
            if not {"profile.json", "targets.yaml"}.issubset(files):
                return False
            settings_name = shared_settings.path_for(profile.targets_path).name
            for name, path in files.items():
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or not _private_mode(info):
                    return False
                if name not in {"profile.json", "targets.yaml", settings_name} and not _TOKEN_CACHE.fullmatch(name):
                    return False
            metadata = json.loads(_private_read(files["profile.json"]))
            if metadata != {"kind": profile.kind, "default_name": profile.default_name, "created_ns": profile.created_ns}:
                return False
            if _private_read(profile.targets_path) != _INITIAL_TARGETS:
                return False
            if settings_name in files:
                entries = shared_settings.load(profile.targets_path)
                if (entries.keys() - {f"balance.account-name.v1.{profile.kind}"}
                        or any(set(entry) != {"value", "version"} for entry in entries.values())):
                    return False
        except (OSError, ValueError, ConfigError):
            return False
        return True

    def delete_draft(self, id: str) -> bool:
        with self._lock:
            profile = self.get(id)
            if profile is None:
                return False
            if not self.can_delete(profile):
                raise ProtectedProfile("연결했거나 저장된 데이터가 있는 계좌는 삭제할 수 없습니다.")
            retired = self.root / f".deleted-account-{profile.id}"
            try:
                os.rename(profile.directory, retired)
            except OSError as exc:
                raise ConfigError("계좌를 삭제하지 못했습니다. 화면을 새로고침한 뒤 다시 시도해 주세요.") from exc
            # The profile is already out of the registry. Keep any failed cleanup private.
            shutil.rmtree(retired, ignore_errors=True)
            return True


def _credentials_from_input(kind: str, account: str, key: str, secret: str, env: str | None) -> Credentials:
    if not _AUTH_VALUE.fullmatch(key) or not _AUTH_VALUE.fullmatch(secret):
        raise ConfigError("App Key와 App Secret을 공백 없이 입력해 주세요.")
    return account_connection_credentials(kind, key, secret, account, env)


class ProfileAccountProvider(AccountProvider):
    """Use one kind and only credentials verified for this directory."""

    def __init__(self, profile: Profile, *, identity_guard: Callable[[Credentials], None] | None = None,
                 client_factory: Callable[[Credentials], KISClient] | None = None):
        self.profile = profile
        self._credential_path = profile.directory / "connection.json"
        self._identity_guard = identity_guard
        self._connection_lock = threading.Lock()
        self.kinds = () if profile.kind == "us" else (profile.kind,)
        self.connection_kinds = (profile.kind,)
        super().__init__(env_file=self._credential_path, client_factory=client_factory or self._new_client)

    def _new_client(self, credentials: Credentials) -> KISClient:
        return KISClient(credentials, token_dir=self.profile.directory)

    def _load(self, kind: str) -> Credentials:
        if kind != self.profile.kind:
            raise ConfigError("이 화면의 계좌 유형과 일치하지 않습니다.")
        return self.credentials()

    def credentials(self) -> Credentials:
        connection = self.account_connection(self.profile.kind)
        if connection is None:
            raise ConfigError("연결된 계좌가 없습니다. 계좌번호와 이 계좌의 App Key, App Secret을 입력해 주세요.")
        return connection.credentials

    def account_connection(self, kind: str) -> AccountConnection | None:
        if kind != self.profile.kind:
            return None
        try:
            if not _profile_active(self.profile.directory):
                return None
            contents = _private_read(self._credential_path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ConfigError("이 계좌의 연결 정보를 읽지 못했습니다.") from exc
        try:
            value = json.loads(contents)
            fields = {"account", "app_key", "app_secret", "env"}
            if not isinstance(value, dict) or value.keys() != fields or not all(isinstance(v, str) for v in value.values()):
                raise ValueError
            credentials = _credentials_from_input(kind, value["account"], value["app_key"], value["app_secret"], value["env"])
            return AccountConnection(credentials, kind, None, contents)
        except (ValueError, KeyError, TypeError) as exc:
            raise ConfigError("이 계좌의 연결 정보를 읽지 못했습니다.") from exc

    def connection_open(self, kind: str) -> bool:
        try:
            return (kind == self.profile.kind and _profile_active(self.profile.directory)
                    and self.account_connection(kind) is None)
        except OSError as exc:
            raise ConfigError("이 계좌의 연결 정보를 읽지 못했습니다.") from exc

    def connect_account(self, kind: str, data: dict) -> dict:
        if kind != self.profile.kind:
            raise ConfigError("이 화면의 계좌 유형과 일치하지 않습니다.")
        fields = {"account", "app_key", "app_secret"}
        if not fields <= data.keys() or data.keys() - (fields | {"env"}) or any(
                not isinstance(value, str) for value in data.values()):
            raise ConfigError("계좌번호, App Key, App Secret을 모두 입력해 주세요.")
        account, key, secret = (data[field].strip() for field in ("account", "app_key", "app_secret"))
        credentials = _credentials_from_input(kind, account, key, secret, data.get("env"))
        with self._connection_lock:
            if not self.connection_open(kind):
                raise ConfigError("이미 계좌가 연결돼 있습니다. 화면을 새로고침해 확인하세요.")
            if self._identity_guard is not None:
                self._identity_guard(credentials)
            self._verify_connection(kind, credentials, fresh_token=True)
            self._save_verified(kind, None, credentials)
        return {"account": credentials.masked_account}

    def reconnect_account(self, kind: str, connection: AccountConnection, data: dict) -> dict:
        if kind != self.profile.kind or connection.source_kind != kind or connection.shared_with is not None:
            raise ConfigError("이 화면의 계좌 유형과 일치하지 않습니다.")
        fields = ("app_key", "app_secret")
        if set(fields) != data.keys() or any(not isinstance(data[field], str) for field in fields):
            raise ConfigError("새 App Key와 App Secret을 입력해 주세요.")
        key, secret = (data[field].strip() for field in fields)
        if not _AUTH_VALUE.fullmatch(key) or not _AUTH_VALUE.fullmatch(secret):
            raise ConfigError("App Key와 App Secret을 공백 없이 입력해 주세요.")
        credentials = replace(connection.credentials, app_key=key, app_secret=secret)
        with self._connection_lock:
            if self.account_connection(kind) != connection:
                raise ConfigError("계좌 연결 정보가 동시에 변경됐습니다. 다시 제출해 주세요.")
            self._verify_connection(kind, credentials, fresh_token=True)
            self._save_verified(kind, connection, credentials)
        return {"account": credentials.masked_account}

    def _save_verified(self, kind: str, original: AccountConnection | None, credentials: Credentials) -> None:
        try:
            active = _profile_active(self.profile.directory)
        except OSError as exc:
            raise ConfigError("이 계좌의 연결 정보를 읽지 못했습니다.") from exc
        if not active:
            raise ConfigError("연결 해제된 계좌입니다.")
        if self.account_connection(kind) != original:
            raise ConfigError("계좌 연결 정보가 동시에 변경됐습니다. 다시 제출해 주세요.")
        try:
            _atomic_write(self._credential_path, _encode({
                "account": f"{credentials.account_no}-{credentials.product_code}",
                "app_key": credentials.app_key,
                "app_secret": credentials.app_secret,
                "env": credentials.env,
            }))
        except OSError as exc:
            raise ConfigError("서버에서 계좌 연결 정보를 저장하지 못했습니다.") from exc
