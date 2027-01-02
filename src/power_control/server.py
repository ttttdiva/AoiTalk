"""電源エージェントの宅内 LAN 向け HTTP 受け口。

受け付けるのは固定の 3 操作だけで、要求から起動コマンドや対象を指定できない。
要求・応答ともペアリング鍵で署名する。

| 操作 | 意味 |
| --- | --- |
| ``GET /power/v1/status`` | 状態の読取。何も起動しない |
| ``POST /power/v1/start`` | 停止中だけ起動する |
| ``POST /power/v1/stop`` | 稼働中の本体へ正常終了を依頼する。処理中は 409 |
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import protocol
from .controller import PowerController
from .settings import is_lan_address

logger = logging.getLogger(__name__)

ROUTES = {
    "/power/v1/status": "GET",
    "/power/v1/start": "POST",
    "/power/v1/stop": "POST",
}
_MAX_BODY_BYTES = 1024


class PowerAgentServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        address: tuple[str, int],
        controller: PowerController,
        key: Callable[[], str | None],
        *,
        allow_client: Callable[[str], bool] = is_lan_address,
    ) -> None:
        super().__init__(address, _Handler)
        self.controller = controller
        self.key = key
        self.allow_client = allow_client
        self.nonces = protocol.NonceCache()


class _Handler(BaseHTTPRequestHandler):
    server: PowerAgentServer
    timeout = 10
    server_version = "AoiTalkPower"
    sys_version = ""

    def do_GET(self) -> None:  # noqa: N802 - stdlib hook
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802 - stdlib hook
        self._handle("POST")

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib hook
        logger.info("%s %s", self.client_address[0], format % args)

    def _reply(self, status: int, payload: dict, *, signed: tuple[str, str] | None = None) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if signed:
            key, nonce = signed
            self.send_header(protocol.HEADER_SIGNATURE, protocol.sign_response(key, nonce, status, body))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _handle(self, method: str) -> None:
        if not self.server.allow_client(self.client_address[0]):
            return self._reply(403, {"error": "forbidden"})
        # ブラウザの別サイトからの要求は受け付けない。
        if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site"):
            return self._reply(403, {"error": "forbidden"})
        expected = ROUTES.get(self.path)
        if expected is None:
            return self._reply(404, {"error": "not_found"})
        if method != expected:
            return self._reply(405, {"error": "method_not_allowed"})
        if self.headers.get("Transfer-Encoding"):
            return self._reply(400, {"error": "invalid_body"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._reply(400, {"error": "invalid_body"})
        if not 0 <= length <= _MAX_BODY_BYTES:
            return self._reply(400, {"error": "invalid_body"})
        body = self.rfile.read(length) if length else b""
        key = self.server.key()
        if not key:
            return self._reply(503, {"error": "not_paired"})
        try:
            nonce = protocol.verify_request(
                key, method, self.path, dict(self.headers.items()), body, self.server.nonces
            )
        except protocol.SignatureError as exc:
            return self._reply(401, {"error": exc.code})
        # 操作は本文を取らない。
        if body not in (b"", b"{}"):
            return self._reply(400, {"error": "invalid_body"}, signed=(key, nonce))
        controller = self.server.controller
        action = {
            "/power/v1/status": controller.status,
            "/power/v1/start": controller.start,
            "/power/v1/stop": controller.stop,
        }[self.path]
        try:
            status, payload = action()
        except Exception:
            logger.exception("電源操作に失敗しました: %s", self.path)
            status, payload = 500, {"error": "internal_error"}
        self._reply(status, payload, signed=(key, nonce))
