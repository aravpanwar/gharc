"""Stopping a run must reach hours that are blocked in the network layer."""
import http.server
import socket
import ssl
import threading
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from gharc.streamer import (
    DOWNLOAD_RETRY,
    _HourStopped,
    _RunStop,
    _StoppableRetry,
    _thread_local,
    download_resumable,
    get_robust_session,
    process_single_hour,
)


class _StallingHandler(http.server.BaseHTTPRequestHandler):
    """Sends the headers and a little data, then goes silent like a dead link."""

    release = None

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(10_000_000))
        self.end_headers()
        self.wfile.write(b"x" * 70_000)
        self.wfile.flush()
        self.release.wait(30)

    def log_message(self, *args):
        pass


class _UnavailableHandler(http.server.BaseHTTPRequestHandler):
    """Answers every request with 503 so urllib3 keeps backing off."""

    def do_GET(self):
        self.send_response(503)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def serve():
    servers = []
    release = threading.Event()

    def start(handler):
        handler.release = release
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/hour.json.gz"

    yield start
    release.set()
    for server in servers:
        server.shutdown()
        server.server_close()


def _run_in_thread(target):
    outcome = {}

    def runner():
        try:
            outcome["value"] = target()
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, outcome


@pytest.mark.parametrize("protocol", ["HTTP/1.0", "HTTP/1.1"])
def test_stop_wakes_a_download_stalled_mid_transfer(serve, tmp_path, protocol):
    # HTTP/1.1 keeps the connection alive like GHArchive; HTTP/1.0 closes it
    # after the response, which moves the socket to a different place.
    handler = type("Handler", (_StallingHandler,), {"protocol_version": protocol})
    url = serve(handler)
    temp = tmp_path / "hour.json.gz"
    stop = _RunStop()

    thread, outcome = _run_in_thread(
        lambda: download_resumable(url, str(temp), get_robust_session(), stop)
    )
    # Wait for the download to register its socket with the stop signal, then
    # give it a moment to drain the data and block. The file size is no use as
    # a signal: Python 3.14's larger write buffer keeps the first chunk in
    # memory, so the file stays empty on disk.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not stop._sockets:
        time.sleep(0.02)
    assert stop._sockets, "the download never started"
    time.sleep(0.3)

    stopped_at = time.monotonic()
    stop.set()
    thread.join(5)

    assert not thread.is_alive()
    assert time.monotonic() - stopped_at < 3
    assert outcome == {"value": DOWNLOAD_RETRY}


def test_stop_cuts_short_a_retry_backoff(serve):
    url = serve(_UnavailableHandler)
    stop = _RunStop()

    in_backoff = threading.Event()
    real_sleep = _StoppableRetry.sleep

    def noting_sleep(self, response=None):
        # urllib3 retries the first failures at once; note when it starts a
        # real wait, so the stop is sent during the backoff and not before it.
        if self.get_backoff_time() > 0:
            in_backoff.set()
        return real_sleep(self, response)

    with patch("gharc.streamer.get_url_for_time", return_value=url), \
            patch.object(_StoppableRetry, "sleep", noting_sleep):
        thread, outcome = _run_in_thread(
            lambda: process_single_hour(datetime(2024, 1, 1), None, None, stop=stop)
        )
        assert in_backoff.wait(15), "urllib3 never started a backoff"
        stopped_at = time.monotonic()
        stop.set()
        thread.join(5)

    assert not thread.is_alive()
    assert time.monotonic() - stopped_at < 3
    assert isinstance(outcome.get("error"), _HourStopped)


def test_stop_wakes_a_request_still_waiting_for_its_headers():
    # The server accepts the connection and never answers, so requests has no
    # response to hand back and the read is blocked inside the connection.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    accepted = []
    threading.Thread(target=lambda: accepted.append(listener.accept()), daemon=True).start()
    url = f"http://127.0.0.1:{listener.getsockname()[1]}/hour.json.gz"
    stop = _RunStop()

    try:
        with patch("gharc.streamer.get_url_for_time", return_value=url):
            thread, outcome = _run_in_thread(
                lambda: process_single_hour(datetime(2024, 1, 1), None, None, stop=stop)
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not stop._sockets:
                time.sleep(0.02)
            assert stop._sockets, "the request never reached the header wait"
            stopped_at = time.monotonic()
            stop.set()
            thread.join(5)

        assert not thread.is_alive()
        assert time.monotonic() - stopped_at < 3
        assert isinstance(outcome.get("error"), _HourStopped)
    finally:
        for conn, _ in accepted:
            conn.close()
        listener.close()


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_stop_wakes_a_request_waiting_on_a_silent_proxy(scheme):
    # The proxy accepts the connection and never answers. For an http URL the
    # request waits for headers through the proxy; for an https URL it waits
    # inside connect() for the proxy to open a tunnel.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    accepted = []
    threading.Thread(target=lambda: accepted.append(listener.accept()), daemon=True).start()
    proxy = f"http://127.0.0.1:{listener.getsockname()[1]}"
    url = f"{scheme}://data.example.test/hour.json.gz"
    stop = _RunStop()

    try:
        with patch.dict("os.environ", {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy,
                                       "NO_PROXY": ""}), \
                patch("gharc.streamer.get_url_for_time", return_value=url), \
                patch("gharc.streamer._thread_local", threading.local()):
            thread, outcome = _run_in_thread(
                lambda: process_single_hour(datetime(2024, 1, 1), None, None, stop=stop)
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not stop._sockets:
                time.sleep(0.02)
            assert accepted, "the request never reached the proxy"
            assert stop._sockets, "the request was not watched while waiting"
            stopped_at = time.monotonic()
            stop.set()
            thread.join(5)

        assert not thread.is_alive()
        assert time.monotonic() - stopped_at < 3
        assert isinstance(outcome.get("error"), _HourStopped)
    finally:
        for conn, _ in accepted:
            conn.close()
        listener.close()


FIXTURES = Path(__file__).resolve().parent / "fixtures"


# For an http:// URL through an https:// proxy, requests does not apply its CA
# bundle to the proxy connection, so urllib3 warns that it is unverified.
# gharc only downloads https:// URLs; the case is here for the cancellation.
@pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_stop_wakes_a_request_waiting_on_a_silent_tls_proxy(scheme):
    # An https:// proxy: the connection to the proxy is wrapped in TLS first,
    # which empties the original socket, then the request (a CONNECT for an
    # https URL, a forwarded GET for an http URL) waits for a reply that never
    # comes. The stop has to close the live TLS socket.
    cert = str(FIXTURES / "test-proxy-cert.pem")
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, str(FIXTURES / "test-proxy-key.pem"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    request_received = threading.Event()
    held = []

    def silent_tls_proxy():
        conn, _ = listener.accept()
        held.append(conn)
        try:
            tls = server_context.wrap_socket(conn, server_side=True)
        except (OSError, ssl.SSLError):
            return
        held.append(tls)
        data = b""
        while b"\r\n\r\n" not in data:
            try:
                chunk = tls.recv(4096)
            except (OSError, ssl.SSLError):
                return
            if not chunk:
                return
            data += chunk
        request_received.set()

    threading.Thread(target=silent_tls_proxy, daemon=True).start()
    proxy = f"https://127.0.0.1:{listener.getsockname()[1]}"
    url = f"{scheme}://data.example.test/hour.json.gz"
    stop = _RunStop()

    try:
        with patch.dict("os.environ", {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy,
                                       "NO_PROXY": "", "REQUESTS_CA_BUNDLE": cert}), \
                patch("gharc.streamer.get_url_for_time", return_value=url), \
                patch("gharc.streamer._thread_local", threading.local()):
            thread, outcome = _run_in_thread(
                lambda: process_single_hour(datetime(2024, 1, 1), None, None, stop=stop)
            )
            assert request_received.wait(10), "the proxy never received the request"
            time.sleep(0.2)
            stopped_at = time.monotonic()
            stop.set()
            thread.join(5)

        assert not thread.is_alive()
        assert time.monotonic() - stopped_at < 3
        assert isinstance(outcome.get("error"), _HourStopped)
    finally:
        for conn in held:
            conn.close()
        listener.close()


def test_retry_sleep_raises_once_the_worker_is_stopped():
    stop = threading.Event()
    stop.set()
    _thread_local.stop = stop
    try:
        with pytest.raises(_HourStopped):
            _StoppableRetry(total=3, backoff_factor=1).sleep()
    finally:
        _thread_local.stop = None


def test_retry_sleep_without_a_run_falls_back_to_urllib3():
    _thread_local.stop = None
    # No stop signal on this thread: the stock urllib3 sleep runs (no backoff yet).
    _StoppableRetry(total=3, backoff_factor=1).sleep()


def test_run_stop_closes_a_socket_watched_after_it_was_set():
    stop = _RunStop()
    stop.set()
    sock, peer = socket.socketpair()

    class _Raw:
        connection = type("C", (), {"sock": sock})()

    class _Response:
        raw = _Raw()

    try:
        # A download that registers after the stop must not be left blocking.
        assert stop.watch(_Response()) is None
        assert sock.fileno() == -1
    finally:
        sock.close()
        peer.close()


def test_watch_reaches_the_socket_inside_a_tls_transport_and_skips_empty_ones():
    # TLS inside TLS arrives as urllib3's SSLTransport, which wraps the socket
    # it reads from; a socket whose handle moved into a TLS wrapper is empty.
    stop = _RunStop()
    sock, peer = socket.socketpair()
    transport = type("SSLTransportLike", (), {"socket": sock})()
    emptied = socket.socket()
    emptied.detach()

    try:
        assert stop.watch_socket(transport) is sock
        assert stop.watch_socket(emptied) is None
        stop.set()
        assert sock.fileno() == -1
    finally:
        sock.close()
        peer.close()
