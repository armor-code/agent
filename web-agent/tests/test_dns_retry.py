"""L1 unit tests for the DNS retry in worker.py (ENG-151792).

Run: pytest web-agent/tests/test_dns_retry.py
Needs: requests, urllib3>=2.8, gevent, pytest.
The exceptions are real: they come from requests and urllib3, not from hand-made fakes.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import worker  # noqa: E402  (it monkey patches ssl and socket, so it must be imported before requests and urllib3)

import logging  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

import pytest  # noqa: E402
import requests  # noqa: E402
import urllib3  # noqa: E402

worker.logger = logging.getLogger("test_dns_retry")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(2)
        elif self.path == "/abort":
            self.connection.close()
            return
        elif self.path == "/err503":
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _capture(call) -> requests.exceptions.RequestException:
    with pytest.raises(requests.exceptions.RequestException) as caught:
        call()
    return caught.value


def _dns_error(monkeypatch, code=socket.EAI_NONAME) -> requests.exceptions.RequestException:
    def fail(*args, **kwargs):
        raise socket.gaierror(code, "Name does not resolve")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    return _capture(lambda: requests.get("http://rapid7.test:8080/", timeout=(2, 2)))


def _refused_error() -> requests.exceptions.RequestException:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return _capture(lambda: requests.get(f"http://127.0.0.1:{port}/", timeout=(2, 2)))


def _connect_timeout_error(monkeypatch) -> requests.exceptions.RequestException:
    def timed_out(self):
        raise urllib3.exceptions.ConnectTimeoutError(self, "Connection timed out")

    monkeypatch.setattr(urllib3.connection.HTTPConnection, "_new_conn", timed_out)
    return _capture(lambda: requests.get("http://127.0.0.1:1/", timeout=(2, 2)))


# T1: a failed host name lookup is a DNS error. Every gaierror code arrives as NameResolutionError.
@pytest.mark.parametrize("code", [socket.EAI_NONAME, socket.EAI_AGAIN, socket.EAI_FAIL])
def test_t1_dns_error_is_dns_error(monkeypatch, code):
    exc = _dns_error(monkeypatch, code)
    assert isinstance(exc.args[0].reason, urllib3.exceptions.NameResolutionError)
    assert worker._is_dns_error(exc)


# T2: every other error is not a DNS error. This includes refused connections and connect timeouts.
def test_t2_refused_is_not_dns_error():
    exc = _refused_error()
    assert isinstance(exc.args[0].reason, urllib3.exceptions.NewConnectionError)
    assert not worker._is_dns_error(exc)


def test_t2_connect_timeout_is_not_dns_error(monkeypatch):
    exc = _connect_timeout_error(monkeypatch)
    assert isinstance(exc, requests.exceptions.ConnectTimeout)
    assert not worker._is_dns_error(exc)


def test_t2_read_timeout_is_not_dns_error(target):
    exc = _capture(lambda: requests.get(f"{target}/slow", timeout=(2, 0.3)))
    assert isinstance(exc, requests.exceptions.ReadTimeout)
    assert not worker._is_dns_error(exc)


def test_t2_connection_aborted_is_not_dns_error(target):
    exc = _capture(lambda: requests.get(f"{target}/abort", timeout=(2, 2)))
    assert not worker._is_dns_error(exc)


def test_t2_chunked_encoding_error_is_not_dns_error():
    assert not worker._is_dns_error(requests.exceptions.ChunkedEncodingError("bad chunk"))


def test_t2_ssl_error_is_not_dns_error(target):
    exc = _capture(lambda: requests.get(target.replace("http", "https"), timeout=(2, 2)))
    assert isinstance(exc, requests.exceptions.SSLError)
    assert not worker._is_dns_error(exc)


def test_t2_proxy_error_is_not_dns_error():
    exc = _capture(lambda: requests.get("http://rapid7.test/", timeout=(2, 2), proxies={"http": "http://127.0.0.1:1"}))
    assert isinstance(exc, requests.exceptions.ProxyError)
    assert not worker._is_dns_error(exc)


# Retry loop. requests.request is replaced by a fake that fails a set number of times.
class _FakeRequest:
    def __init__(self, errors, result="response"):
        self.errors = list(errors)
        self.result = result
        self.calls = 0

    def __call__(self, method, url, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.result


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(worker.gevent, "sleep", recorded.append)
    return recorded


def _run(monkeypatch, fake, expiry_in_seconds=300):
    monkeypatch.setattr(worker.requests, "request", fake)
    expiry_ms = (time.time() + expiry_in_seconds) * 1000
    return worker._request_with_dns_retry("task-1", expiry_ms, "GET", "http://rapid7.test/ok", timeout=(15, 10))


# T3: one DNS failure, then success after a 2 s wait.
def test_t3_one_failure_then_success(monkeypatch, sleeps):
    fake = _FakeRequest([_dns_error(monkeypatch)])
    assert _run(monkeypatch, fake) == "response"
    assert fake.calls == 2
    assert sleeps == [2]


# T4: two failures, then success after two 2 s waits.
def test_t4_two_failures_then_success(monkeypatch, sleeps):
    fake = _FakeRequest([_dns_error(monkeypatch)] * 2)
    assert _run(monkeypatch, fake) == "response"
    assert fake.calls == 3
    assert sleeps == [2, 2]


# T5: five failures, then the fifth retry succeeds. The total wait is 10 s.
def test_t5_five_failures_then_success(monkeypatch, sleeps):
    fake = _FakeRequest([_dns_error(monkeypatch)] * 5)
    assert _run(monkeypatch, fake) == "response"
    assert fake.calls == 6
    assert sleeps == [2] * 5


# T5b: six failures. The last error is raised, so process_task still sets statusCode 500.
def test_t5b_six_failures_raise_last_error(monkeypatch, sleeps):
    errors = [_dns_error(monkeypatch) for _ in range(6)]
    fake = _FakeRequest(errors)
    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        _run(monkeypatch, fake)
    assert caught.value is errors[5]
    assert fake.calls == 6
    assert sleeps == [2] * 5


# T6: a read timeout is not retried.
def test_t6_read_timeout_is_not_retried(monkeypatch, sleeps):
    fake = _FakeRequest([requests.exceptions.ReadTimeout("read timed out")])
    with pytest.raises(requests.exceptions.ReadTimeout):
        _run(monkeypatch, fake)
    assert fake.calls == 1
    assert sleeps == []


# T6b: a refused connection and a connect timeout are not retried.
def test_t6b_refused_is_not_retried(monkeypatch, sleeps):
    error = _refused_error()
    fake = _FakeRequest([error])
    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        _run(monkeypatch, fake)
    assert caught.value is error
    assert fake.calls == 1
    assert sleeps == []


def test_t6b_connect_timeout_is_not_retried(monkeypatch, sleeps):
    error = _connect_timeout_error(monkeypatch)
    fake = _FakeRequest([error])
    with pytest.raises(requests.exceptions.ConnectTimeout) as caught:
        _run(monkeypatch, fake)
    assert caught.value is error
    assert fake.calls == 1
    assert sleeps == []


# T7: an HTTP error status is a response, not an exception. It is returned at once.
def test_t7_http_503_passes_through(monkeypatch, sleeps):
    fake = _FakeRequest([], result="response-503")
    assert _run(monkeypatch, fake) == "response-503"
    assert fake.calls == 1
    assert sleeps == []


# T8: a retry needs seconds_left above 3 (delay 2 + 1). With 3 s left there is no retry.
def test_t8_expiry_guard_blocks_retry(monkeypatch, sleeps):
    fake = _FakeRequest([_dns_error(monkeypatch)] * 6)
    with pytest.raises(requests.exceptions.ConnectionError):
        _run(monkeypatch, fake, expiry_in_seconds=3)
    assert fake.calls == 1
    assert sleeps == []


# T8b: the guard works over time. The fake clock moves by each sleep.
# Expiry in 7 s: failure at t=0 (7 s left) and t=2 (5 s left) retry. The failure at t=4 (3 s left) does not.
def test_t8b_expiry_guard_stops_retry_when_time_runs_out(monkeypatch):
    errors = [_dns_error(monkeypatch) for _ in range(6)]
    fake = _FakeRequest(errors)
    start = time.time()
    clock = [start]
    waits = []

    def fake_sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(worker.time, "time", lambda: clock[0])
    monkeypatch.setattr(worker.gevent, "sleep", fake_sleep)
    monkeypatch.setattr(worker.requests, "request", fake)
    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        worker._request_with_dns_retry("task-1", (start + 7) * 1000, "GET", "http://rapid7.test/ok")
    assert caught.value is errors[2]
    assert fake.calls == 3
    assert waits == [2, 2]
