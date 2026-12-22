"""Mock target for the L2 tests (ENG-151792). Standard library only.

Endpoints: GET /ok[?size=N], GET /cookie, GET /slow?s=N, GET /err503, POST /echo, PUT /s3put.
Each request adds one entry to REQUEST_LOG: client port, method, path, body length, Cookie header.
"""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

REQUEST_LOG = []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _read_body(self) -> int:
        length = int(self.headers.get("Content-Length", 0))
        return len(self.rfile.read(length)) if length else 0

    def _reply(self, status: int, body: bytes = b"", headers=None) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        body_length = self._read_body()
        REQUEST_LOG.append((self.client_address[1], self.command, self.path, body_length, self.headers.get("Cookie")))
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/ok":
            size = int(query.get("size", ["2"])[0])
            self._reply(200, b"x" * size if size != 2 else b"{}")
        elif url.path == "/cookie":
            self._reply(200, b"{}", {"Set-Cookie": "s=1"})
        elif url.path == "/slow":
            time.sleep(float(query.get("s", ["1"])[0]))
            self._reply(200, b"{}")
        elif url.path == "/err503":
            self._reply(503, b"unavailable")
        elif url.path == "/echo":
            self._reply(200, str(body_length).encode())
        elif url.path == "/s3put":
            self._reply(200)
        else:
            self._reply(404)

    do_GET = do_POST = do_PUT = _handle

    def log_message(self, *args) -> None:
        pass


def start(port: int = 8080) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    start()
    threading.Event().wait()
