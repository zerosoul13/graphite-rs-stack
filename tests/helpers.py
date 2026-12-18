"""Small local servers used by the unit tests."""

from __future__ import annotations

import json
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Iterator, List, Tuple


Callback = Callable[[str, str, Dict[str, str], bytes], Tuple[int, Any]]


class _Handler(BaseHTTPRequestHandler):
    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        callback = self.server.callback  # type: ignore[attr-defined]
        headers = {key.lower(): value for key, value in self.headers.items()}
        status, payload = callback(self.command, self.path, headers, body)
        content_type = "application/json"
        if isinstance(payload, (dict, list)):
            encoded = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, bytes):
            encoded = payload
            content_type = "application/octet-stream"
        else:
            encoded = str(payload).encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def log_message(self, format: str, *args: Any) -> None:
        return


@contextmanager
def serve_http(callback: Callback) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.callback = callback  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:{}".format(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TcpSink:
    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self._socket.settimeout(0.1)
        self.port = self._socket.getsockname()[1]
        self.messages: List[bytes] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                connection, _ = self._socket.accept()
            except socket.timeout:
                if self._stop.is_set():
                    break
                continue
            except OSError:
                break
            with connection:
                chunks = []
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                self.messages.append(b"".join(chunks))

    def close(self) -> None:
        self._stop.set()
        try:
            self._thread.join(timeout=2)
        finally:
            try:
                self._socket.close()
            except OSError:
                pass
