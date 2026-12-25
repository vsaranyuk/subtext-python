"""Real-socket tests for the stdlib HTTP/1.1 Keep-Alive + gzip transport."""

from __future__ import annotations

import asyncio
import gzip
import http.client
import http.server
import json
import threading
import time
import urllib.parse
import zlib
from typing import Any

import pytest

from subtextapi import AsyncSubtext, Subtext, SubtextError
from subtextapi._transport import KeepAliveTransport, _decompress_body


class _KeepAliveServer:
    """Local HTTP/1.1 server that counts TCP connections and supports gzip/deflate/redirects."""

    def __init__(
        self,
        handler_cls: type[http.server.BaseHTTPRequestHandler],
        *,
        barrier: threading.Barrier | None = None,
    ) -> None:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.httpd.daemon_threads = True
        self.connections = 0
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.barrier = barrier
        self._lock = threading.Lock()
        self.httpd.state = self  # type: ignore[attr-defined]
        self._orig_get_request = self.httpd.get_request

        def _counting_get_request() -> Any:
            conn, addr = self._orig_get_request()
            with self._lock:
                self.connections += 1
            return conn, addr

        self.httpd.get_request = _counting_get_request  # type: ignore[method-assign]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> _KeepAliveServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2.0)


def _make_handler() -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: object) -> None:
            return None

        def _record(self, body: bytes = b"") -> _KeepAliveServer:
            state: _KeepAliveServer = self.server.state  # type: ignore[attr-defined]
            headers = {k.lower(): v for k, v in self.headers.items()}
            with state._lock:
                state.requests.append((self.command, self.path, headers, body))
            return state

        def _send_json(
            self,
            status: int,
            payload: dict[str, Any],
            *,
            encoding: str | None = None,
            close: bool = False,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(payload).encode("utf-8")
            if encoding == "gzip":
                raw = gzip.compress(raw)
            elif encoding == "deflate":
                raw = zlib.compress(raw)
            elif encoding == "raw-deflate":
                comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
                raw = comp.compress(raw) + comp.flush()
                encoding = "deflate"

            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if encoding:
                self.send_header("Content-Encoding", encoding)
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            else:
                self.send_header("Connection", "keep-alive")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            state = self._record()
            if self.path.startswith("/api/v1/account"):
                if state.barrier is not None:
                    state.barrier.wait()
                enc = "gzip" if "gzip" in (self.headers.get("Accept-Encoding") or "") else None
                self._send_json(
                    200,
                    {"plan": "pro", "credits_remaining": 42, "rate_limit_rpm": 60},
                    encoding=enc,
                )
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=deflate"):
                self._send_json(
                    200,
                    {
                        "channel_id": "UC_DEFLATE",
                        "title": "Deflate",
                        "handle": "@deflate",
                        "url": "https://www.youtube.com/channel/UC_DEFLATE",
                        "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC_DEFLATE",
                    },
                    encoding="raw-deflate",
                )
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=errgz"):
                self._send_json(
                    404,
                    {
                        "error": {
                            "code": "not_found",
                            "message": "Channel missing",
                            "retryable": False,
                        }
                    },
                    encoding="gzip",
                )
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=badgz"):
                bad = b"not-valid-gzip-bytes"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(bad)))
                self.end_headers()
                self.wfile.write(bad)
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=closeme"):
                self._send_json(
                    200,
                    {
                        "channel_id": "UC_CLOSE",
                        "title": "Close",
                        "handle": "@close",
                        "url": "https://www.youtube.com/channel/UC_CLOSE",
                        "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC_CLOSE",
                    },
                    close=True,
                )
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=slow"):
                time.sleep(0.35)
                self._send_json(
                    200,
                    {
                        "channel_id": "UC_SLOW",
                        "title": "Slow",
                        "handle": "@slow",
                        "url": "https://www.youtube.com/channel/UC_SLOW",
                        "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC_SLOW",
                    },
                )
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=drip"):
                # Send headers immediately, then drip 1 chunk every 0.04s (>0.12s deadline).
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for part in [b"{", b'"a":1', b',"b":2', b',"c":3', b',"d":4', b"}"]:
                        self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.04)
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=drop_after_first"):
                self._send_json(
                    200,
                    {
                        "channel_id": "UC_DROP",
                        "title": "Drop",
                        "handle": "@drop",
                        "url": "https://www.youtube.com/channel/UC_DROP",
                        "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC_DROP",
                    },
                )
                self.close_connection = True
                return
            if self.path.startswith("/api/v1/channel/resolve?channel=redirect_same"):
                self.send_response(302)
                self.send_header("Location", "/api/v1/channel/resolve?channel=deflate")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(404, {"error": {"code": "not_found", "message": "Unknown path"}})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            self._record(body)
            if self.path == "/api/v1/transcript/batch":
                data = json.loads(body.decode("utf-8"))
                if data.get("videos") == ["DROP_AFTER_RECV"]:
                    self.close_connection = True
                    return
                self._send_json(
                    202,
                    {
                        "job_id": "job_ka_001",
                        "kind": "videos",
                        "status": "queued",
                        "total_items": 1,
                        "poll_url": "/api/v1/jobs/job_ka_001",
                        "created_at": 1700000000,
                        "expires_at": 1700086400,
                    },
                    encoding="gzip",
                )
                return
            self._send_json(404, {"error": {"code": "not_found", "message": "Unknown path"}})

    return Handler


def test_keep_alive_reuses_single_tcp_connection_and_decompresses_gzip():
    with _KeepAliveServer(_make_handler()) as srv:
        with Subtext(api_key="stx_live_test", base_url=srv.base_url, max_retries=0) as client:
            for _ in range(5):
                acct = client.account()
                assert acct.plan == "pro"
                assert acct.credits_remaining == 42

        assert srv.connections == 1
        assert len(srv.requests) == 5
        assert "gzip" in srv.requests[0][2]["accept-encoding"]
        assert srv.requests[0][2]["connection"].lower() == "keep-alive"


def test_keep_alive_handles_raw_deflate_gzip_errors_and_corrupt_gzip():
    with _KeepAliveServer(_make_handler()) as srv:
        with Subtext(api_key="stx_live_test", base_url=srv.base_url, max_retries=0) as client:
            res = client.resolve_channel("deflate")
            assert res.channel_id == "UC_DEFLATE"

            with pytest.raises(SubtextError) as exc_info:
                client.resolve_channel("errgz")
            assert exc_info.value.code == "not_found"
            assert exc_info.value.message == "Channel missing"
            assert exc_info.value.status == 404

            # Corrupt gzip payload is normalized into a SubtextError (never leaks raw BadGzipFile)
            with pytest.raises(SubtextError) as bad_info:
                client.resolve_channel("badgz")
            assert bad_info.value.code == "network_error"


def test_decompress_body_rejects_truncation_bad_crc_and_gzip_bomb():
    valid = gzip.compress(b'{"ok":true}' * 20)
    assert _decompress_body(valid, "gzip") == b'{"ok":true}' * 20

    # Multi-member gzip works cleanly
    multi = gzip.compress(b"hello ") + gzip.compress(b"world")
    assert _decompress_body(multi, "gzip") == b"hello world"

    # Truncated gzip rejected
    with pytest.raises(http.client.HTTPException):
        _decompress_body(valid[:-6], "gzip")

    # Bad CRC rejected
    corrupted = bytearray(valid)
    corrupted[-5] ^= 0xFF
    with pytest.raises(http.client.HTTPException):
        _decompress_body(bytes(corrupted), "gzip")

    # Gzip bomb exceeding max_bytes cap rejected before OOM
    bomb = gzip.compress(b"A" * 100_000)
    with pytest.raises(http.client.HTTPException, match="exceeded"):
        _decompress_body(bomb, "gzip", max_bytes=1024)


def test_keep_alive_respects_connection_close_and_recovers_from_stale_socket():
    with _KeepAliveServer(_make_handler()) as srv:
        with Subtext(api_key="stx_live_test", base_url=srv.base_url, max_retries=0) as client:
            assert client.resolve_channel("closeme").channel_id == "UC_CLOSE"
            assert client.account().plan == "pro"
            assert srv.connections == 2

            # Server drops keep-alive socket after response -> client recovers transparently
            assert client.resolve_channel("drop_after_first").channel_id == "UC_DROP"
            time.sleep(0.05)
            assert client.account().plan == "pro"
            assert srv.connections == 3


def test_reused_socket_enforces_overall_deadline_including_slow_drip_body():
    with _KeepAliveServer(_make_handler()) as srv:
        transport = KeepAliveTransport()
        try:
            r1 = transport(f"{srv.base_url}/api/v1/account", {"Accept": "application/json"}, 10.0)
            assert r1.status == 200
            assert srv.connections == 1

            # Stalled before headers
            t0 = time.monotonic()
            with pytest.raises(TimeoutError):
                transport(
                    f"{srv.base_url}/api/v1/channel/resolve?channel=slow",
                    {"Accept": "application/json"},
                    0.08,
                )
            assert time.monotonic() - t0 < 0.25

            # Slow-drip chunked body (each chunk arrives inside 0.04s, total ~0.24s > 0.11s cap)
            t1 = time.monotonic()
            with pytest.raises(TimeoutError):
                transport(
                    f"{srv.base_url}/api/v1/channel/resolve?channel=drip",
                    {"Accept": "application/json"},
                    0.11,
                )
            assert time.monotonic() - t1 < 0.22
        finally:
            transport.close()


def test_unkeyed_post_uses_fresh_socket_and_never_duplicates_on_drop():
    with _KeepAliveServer(_make_handler()) as srv:
        with Subtext(api_key="stx_live_test", base_url=srv.base_url, max_retries=2) as client:
            assert client.account().plan == "pro"
            assert srv.connections == 1

            # Unkeyed POST opens a fresh socket (avoids idle close race) and does NOT retry on drop
            with pytest.raises(SubtextError) as exc_info:
                client.batch_transcripts(videos=["DROP_AFTER_RECV"])
            assert exc_info.value.code == "network_error"
            assert srv.connections == 2

            post_reqs = [r for r in srv.requests if r[0] == "POST"]
            assert len(post_reqs) == 1

            # Successful unkeyed POST works cleanly with gzip response
            created = client.batch_transcripts(videos=["dQw4w9WgXcQ"])
            assert created.job_id == "job_ka_001"


def test_redirect_security_direct_and_via_proxy_and_cross_origin_post_307():
    class CrossOriginTarget(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: object) -> None:
            return None

        def do_GET(self) -> None:
            state: _KeepAliveServer = self.server.state  # type: ignore[attr-defined]
            headers = {k.lower(): v for k, v in self.headers.items()}
            with state._lock:
                state.requests.append((self.command, self.path, headers, b""))
            raw = json.dumps({"plan": "pro", "credits_remaining": 7, "rate_limit_rpm": 60}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            state: _KeepAliveServer = self.server.state  # type: ignore[attr-defined]
            headers = {k.lower(): v for k, v in self.headers.items()}
            with state._lock:
                state.requests.append((self.command, self.path, headers, body))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    with _KeepAliveServer(CrossOriginTarget) as target_srv:
        target_url = f"{target_srv.base_url}/api/v1/account"

        class Redirector(_make_handler()):  # type: ignore[misc]
            def do_GET(self) -> None:
                if self.path == "/api/v1/account":
                    self._record()
                    self.send_response(302)
                    self.send_header("Location", target_url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                super().do_GET()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length > 0 else b""
                self._record(body)
                self.send_response(307)
                self.send_header("Location", target_url)
                self.send_header("Content-Length", "0")
                self.end_headers()

        class SimpleHttpProxy(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                return None

            def do_GET(self) -> None:
                state: _KeepAliveServer = self.server.state  # type: ignore[attr-defined]
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with state._lock:
                    state.requests.append((self.command, self.path, hdrs, b""))
                parsed = urllib.parse.urlsplit(self.path)
                conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80)
                try:
                    fwd_headers = {
                        k: v
                        for k, v in self.headers.items()
                        if k.lower() not in ("proxy-connection", "host")
                    }
                    target_path = parsed.path or "/"
                    if parsed.query:
                        target_path = f"{target_path}?{parsed.query}"
                    conn.request("GET", target_path, headers=fwd_headers)
                    resp = conn.getresponse()
                    data = resp.read()
                    self.send_response(resp.status)
                    for k, v in resp.getheaders():
                        if k.lower() not in ("transfer-encoding", "connection"):
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    conn.close()

        with _KeepAliveServer(Redirector) as origin_srv, _KeepAliveServer(SimpleHttpProxy) as proxy:
            with Subtext(
                api_key="stx_secret_token", base_url=origin_srv.base_url, max_retries=0
            ) as client:
                # 1. Same-origin redirect keeps Authorization
                res = client.resolve_channel("redirect_same")
                assert res.channel_id == "UC_DEFLATE"
                assert origin_srv.requests[-1][2].get("authorization") == "Bearer stx_secret_token"

                # 2. Direct cross-origin redirect strips Authorization
                acct = client.account()
                assert acct.credits_remaining == 7
                assert "authorization" not in target_srv.requests[-1][2]

                # 3. Cross-origin 307 with POST body is NOT followed (never leaks batch payload)
                with pytest.raises(SubtextError) as post_err:
                    client.batch_transcripts(videos=["dQw4w9WgXcQ"], idempotency_key="batch-307")
                assert post_err.value.status == 307
                assert not any(r[0] == "POST" for r in target_srv.requests)

            # 4. Proxy fallback ALSO strips Authorization on cross-origin redirect
            proxied_transport = KeepAliveTransport()
            proxied_transport._proxies = {"http": proxy.base_url}
            try:
                with Subtext(
                    api_key="stx_secret_proxy",
                    base_url=origin_srv.base_url,
                    transport=proxied_transport,
                    max_retries=0,
                ) as pclient:
                    acct = pclient.account()
                    assert acct.credits_remaining == 7
                    assert len(proxy.requests) == 2
                    assert "authorization" not in target_srv.requests[-1][2]
            finally:
                proxied_transport.close()


def test_async_client_reuses_pooled_connections_concurrently():
    async def _run() -> None:
        barrier = threading.Barrier(4, timeout=5.0)
        with _KeepAliveServer(_make_handler(), barrier=barrier) as srv:
            async with AsyncSubtext(
                api_key="stx_live_test", base_url=srv.base_url, max_retries=0
            ) as client:
                # Wave 1: barrier forces all 4 requests in-flight simultaneously -> 4 connections
                results1 = await asyncio.gather(*(client.account() for _ in range(4)))
                assert all(r.credits_remaining == 42 for r in results1)
                assert srv.connections == 4

                # Wave 2: all 4 concurrent requests reuse the 4 pooled sockets -> 0 new connections
                results2 = await asyncio.gather(*(client.account() for _ in range(4)))
                assert all(r.credits_remaining == 42 for r in results2)
                assert srv.connections == 4

    asyncio.run(_run())
