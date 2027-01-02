"""電源制御の署名プロトコル。

モバイル → エージェント、エージェント → AoiTalk 本体の要求を、ペアリング鍵の
HMAC-SHA256 で署名する。鍵そのものは通信に載らない。エージェントは応答も署名し、
モバイルは別の機器の偽応答を受け付けない。モバイル側の同じ計算は
``mobile/src/lib/server-power/signature.ts`` にある。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from pathlib import Path

PROTOCOL_VERSION = 1
HEADER_TIME = "X-AoiTalk-Power-Time"
HEADER_NONCE = "X-AoiTalk-Power-Nonce"
HEADER_SIGNATURE = "X-AoiTalk-Power-Signature"
REQUEST_DOMAIN = "aoitalk-power-request:v1"
RESPONSE_DOMAIN = "aoitalk-power-response:v1"
# モバイルと PC の時計のずれを許す幅。再送は nonce で別に拒否する。
MAX_CLOCK_SKEW_SECONDS = 120

_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_TIMESTAMP_RE = re.compile(r"^[1-9][0-9]{8,11}$")
_SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


class SignatureError(Exception):
    """署名検証の失敗。``code`` は秘密を含まない固定文字列。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def body_digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def request_message(
    method: str, path: str, timestamp: str, nonce: str, body: bytes
) -> bytes:
    return "\n".join(
        (REQUEST_DOMAIN, method.upper(), path, timestamp, nonce, body_digest(body))
    ).encode("utf-8")


def response_message(nonce: str, status: int, body: bytes) -> bytes:
    return "\n".join(
        (RESPONSE_DOMAIN, nonce, str(int(status)), body_digest(body))
    ).encode("utf-8")


def sign(key: str, message: bytes) -> str:
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def new_nonce() -> str:
    return secrets.token_urlsafe(18)


def sign_request(
    key: str,
    method: str,
    path: str,
    body: bytes = b"",
    *,
    now: float | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    timestamp = str(int(time.time() if now is None else now))
    value = nonce or new_nonce()
    return {
        HEADER_TIME: timestamp,
        HEADER_NONCE: value,
        HEADER_SIGNATURE: sign(key, request_message(method, path, timestamp, value, body)),
    }


class NonceCache:
    """時刻の許容幅の間だけ nonce を覚え、再送を拒否する。"""

    def __init__(self, *, ttl_seconds: int = MAX_CLOCK_SKEW_SECONDS * 2, max_entries: int = 4096) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def reserve(self, nonce: str, *, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        with self._lock:
            for key, expiry in list(self._seen.items()):
                if expiry <= current:
                    del self._seen[key]
            if nonce in self._seen or len(self._seen) >= self._max:
                return False
            self._seen[nonce] = current + self._ttl
            return True


def _header(headers: Mapping[str, str], name: str) -> str:
    lower = name.lower()
    for key, value in headers.items():
        if key.lower() == lower:
            return str(value).strip()
    return ""


def verify_request(
    key: str,
    method: str,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    nonces: NonceCache,
    *,
    now: float | None = None,
) -> str:
    """署名を検証して nonce を返す。失敗は :class:`SignatureError`。"""
    timestamp = _header(headers, HEADER_TIME)
    nonce = _header(headers, HEADER_NONCE)
    signature = _header(headers, HEADER_SIGNATURE)
    if not (_TIMESTAMP_RE.fullmatch(timestamp) and _NONCE_RE.fullmatch(nonce)
            and _SIGNATURE_RE.fullmatch(signature)):
        raise SignatureError("signature_required")
    expected = sign(key, request_message(method, path, timestamp, nonce, body))
    if not hmac.compare_digest(expected, signature):
        raise SignatureError("signature_invalid")
    current = time.time() if now is None else now
    # 署名が正しい要求だけを時刻・nonce の判定へ進める。
    if abs(current - int(timestamp)) > MAX_CLOCK_SKEW_SECONDS:
        raise SignatureError("clock_skew")
    if not nonces.reserve(nonce, now=current):
        raise SignatureError("replayed")
    return nonce


def sign_response(key: str, nonce: str, status: int, body: bytes) -> str:
    return sign(key, response_message(nonce, status, body))


def read_pairing_key(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if _KEY_RE.fullmatch(value) else None


def ensure_pairing_key(path: Path) -> str:
    """鍵を読む。無ければ一度だけ作る（同時に作った場合は先に置かれた方を使う）。"""
    existing = read_pairing_key(path)
    if existing:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(32)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, value.encode("ascii"))
    finally:
        os.close(descriptor)
    try:
        # 壊れた鍵ファイルは作り直す。正常な鍵が先にあれば上書きしない。
        if path.exists() and read_pairing_key(path) is None:
            os.replace(temporary, path)
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
            except OSError:
                os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    result = read_pairing_key(path)
    if not result:
        raise OSError("電源制御のペアリング鍵を保存できませんでした")
    return result
