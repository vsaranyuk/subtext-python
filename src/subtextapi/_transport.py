"""Zero-dependency HTTP/1.1 Keep-Alive + gzip transport using Python stdlib."""

from __future__ import annotations

import gzip
import http.client
import select
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
import zlib
from collections import deque
from dataclasses import dataclass

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_STALE_SOCKET_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    ConnectionResetError,
    BrokenPipeError,
)
_PoolBucket = deque[tuple[http.client.HTTPConnection, float]]
_PoolMap = dict[tuple[str, str, int], _PoolBucket]


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def _safe_close(conn: http.client.HTTPConnection) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _close_pool_map(pool: _PoolMap, lock: threading.Lock) -> None:
    with lock:
        buckets = list(pool.values())
        pool.clear()
    for bucket in buckets:
        while bucket:
            conn, _ = bucket.popleft()
            _safe_close(conn)


def _is_connection_stale(conn: http.client.HTTPConnection) -> bool:
    """Return True if an idle HTTP/1.1 socket has closed or received unexpected bytes."""
    sock = conn.sock
    if sock is None:
        return True
    if isinstance(sock, ssl.SSLSocket) and sock.pending() > 0:
        return True
    try:
        fd = sock.fileno()
        if fd < 0:
            return True
        if hasattr(select, "poll"):
            poller = select.poll()
            poller.register(fd, select.POLLIN | select.POLLERR | select.POLLHUP)
            return bool(poller.poll(0))
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        return bool(readable or errored)
    except (OSError, ValueError):
        return True


def _decompress_body(body: bytes, content_encoding: str | None) -> bytes:
    if not body or not content_encoding:
        return body
    encodings = [part.strip().lower() for part in content_encoding.split(",") if part.strip()]
    data = body
    for enc in reversed(encodings):
        if enc in ("", "identity"):
            continue
        if enc in ("gzip", "x-gzip"):
            try:
                data = gzip.decompress(data)
            except (EOFError, zlib.error) as exc:
                raise http.client.HTTPException(f"Invalid {enc} response body") from exc
        elif enc == "deflate":
            try:
                data = zlib.decompress(data)
            except zlib.error:
                try:
                    data = zlib.decompress(data, -zlib.MAX_WBITS)
                except zlib.error as exc:
                    raise http.client.HTTPException("Invalid deflate response body") from exc
        else:
            return body
    return data


def _prepare_wire_headers(headers: dict[str, str], *, keep_alive: bool) -> dict[str, str]:
    out = dict(headers)
    lower = {k.lower() for k in out}
    if "accept-encoding" not in lower:
        out["Accept-Encoding"] = "gzip, deflate"
    if keep_alive and "connection" not in lower:
        out["Connection"] = "keep-alive"
    return out


def _strip_headers(headers: dict[str, str], names: frozenset[str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in names}


def _urllib_request(
    url: str,
    headers: dict[str, str],
    timeout: float,
    *,
    method: str = "GET",
    body: bytes | None = None,
    ssl_context: ssl.SSLContext | None = None,
) -> HttpResponse:
    wire_headers = _prepare_wire_headers(headers, keep_alive=False)
    req = urllib.request.Request(url, data=body, headers=wire_headers, method=method)
    ctx = ssl_context if url.lower().startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw_body = resp.read()
            decoded = _decompress_body(raw_body, resp_headers.get("content-encoding"))
            return HttpResponse(status=resp.status, headers=resp_headers, body=decoded)
    except urllib.error.HTTPError as exc:
        try:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            raw_body = exc.read() if hasattr(exc, "read") else b""
            decoded = _decompress_body(raw_body, resp_headers.get("content-encoding"))
            return HttpResponse(status=exc.code, headers=resp_headers, body=decoded)
        finally:
            exc.close()


class KeepAliveTransport:
    """Thread-safe stdlib HTTP/1.1 Keep-Alive + gzip transport with proxy fallback."""

    def __init__(
        self,
        *,
        pool_maxsize: int = 8,
        idle_timeout: float = 30.0,
        max_redirects: int = 5,
    ) -> None:
        self._pool_maxsize = pool_maxsize
        self._idle_timeout = idle_timeout
        self._max_redirects = max_redirects
        self._lock = threading.Lock()
        self._pool: _PoolMap = {}
        self._ssl_context: ssl.SSLContext | None = None
        self._proxies: dict[str, str] | None = None
        self._closed = False
        self._finalizer = weakref.finalize(self, _close_pool_map, self._pool, self._lock)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        _close_pool_map(self._pool, self._lock)

    def _get_ssl_context(self) -> ssl.SSLContext:
        ctx = self._ssl_context
        if ctx is not None:
            return ctx
        with self._lock:
            if self._ssl_context is None:
                self._ssl_context = ssl.create_default_context()
            return self._ssl_context

    def _get_proxies(self) -> dict[str, str]:
        proxies = self._proxies
        if proxies is not None:
            return proxies
        loaded = urllib.request.getproxies()
        with self._lock:
            if self._proxies is None:
                self._proxies = loaded
            return self._proxies

    def _new_connection(
        self, scheme: str, host: str, port: int, timeout: float
    ) -> http.client.HTTPConnection:
        if scheme == "https":
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._get_ssl_context()
            )
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _checkout(
        self, scheme: str, host: str, port: int, timeout: float
    ) -> tuple[http.client.HTTPConnection, bool]:
        key = (scheme, host, port)
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None

        with self._lock:
            bucket = self._pool.get(key)
            if bucket:
                while bucket:
                    conn, last_used = bucket.pop()
                    if now - last_used > self._idle_timeout or _is_connection_stale(conn):
                        stale.append(conn)
                        continue
                    chosen = conn
                    break

        for conn in stale:
            _safe_close(conn)

        if chosen is not None:
            chosen.timeout = timeout
            if chosen.sock is not None:
                chosen.sock.settimeout(timeout)
            return chosen, True

        return self._new_connection(scheme, host, port, timeout), False

    def _checkin(self, key: tuple[str, str, int], conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            _safe_close(conn)
            return
        evicted: list[http.client.HTTPConnection] = []
        with self._lock:
            if self._closed:
                evicted.append(conn)
            else:
                bucket = self._pool.setdefault(key, deque())
                bucket.append((conn, time.monotonic()))
                while len(bucket) > self._pool_maxsize:
                    old_conn, _ = bucket.popleft()
                    evicted.append(old_conn)
        for old in evicted:
            _safe_close(old)

    def _send_once(
        self,
        *,
        scheme: str,
        host: str,
        port: int,
        target: str,
        wire_headers: dict[str, str],
        deadline: float,
        method: str,
        body: bytes | None,
        can_retry_stale: bool,
    ) -> HttpResponse:
        key = (scheme, host, port)
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Request timed out")
            if attempt == 0:
                conn, reused = self._checkout(scheme, host, port, remaining)
            else:
                conn, reused = self._new_connection(scheme, host, port, remaining), False

            try:
                conn.request(method, target, body=body, headers=wire_headers)
                resp = conn.getresponse()
                raw_body = resp.read()
            except _STALE_SOCKET_ERRORS:
                _safe_close(conn)
                if attempt == 0 and reused and can_retry_stale:
                    continue
                raise
            except Exception:
                _safe_close(conn)
                raise

            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            conn_hdr = resp_headers.get("connection", "").lower()
            if resp.will_close or "close" in conn_hdr or conn.sock is None:
                _safe_close(conn)
            else:
                self._checkin(key, conn)

            decoded = _decompress_body(raw_body, resp_headers.get("content-encoding"))
            return HttpResponse(status=resp.status, headers=resp_headers, body=decoded)

        raise http.client.HTTPException("Connection pool failed unexpectedly")

    def __call__(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float,
        *,
        method: str = "GET",
        body: bytes | None = None,
    ) -> HttpResponse:
        deadline = time.monotonic() + timeout
        current_url = url
        current_method = method.upper()
        current_body = body
        current_headers = dict(headers)

        for redirect_idx in range(self._max_redirects + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Request timed out")

            parsed = urllib.parse.urlsplit(current_url)
            scheme = parsed.scheme.lower()
            host = parsed.hostname
            if scheme not in ("http", "https") or not host:
                raise urllib.error.URLError(f"Unsupported URL: {current_url}")
            port = parsed.port or (443 if scheme == "https" else 80)

            proxies = self._get_proxies()
            if proxies and (scheme in proxies or "all" in proxies):
                if not urllib.request.proxy_bypass(host):
                    ssl_ctx = self._get_ssl_context() if scheme == "https" else None
                    return _urllib_request(
                        current_url,
                        current_headers,
                        remaining,
                        method=current_method,
                        body=current_body,
                        ssl_context=ssl_ctx,
                    )

            target = parsed.path or "/"
            if parsed.query:
                target = f"{target}?{parsed.query}"

            wire_headers = _prepare_wire_headers(current_headers, keep_alive=True)
            can_retry_stale = current_method in ("GET", "HEAD", "OPTIONS") or any(
                k.lower() == "idempotency-key" for k in current_headers
            )

            response = self._send_once(
                scheme=scheme,
                host=host,
                port=port,
                target=target,
                wire_headers=wire_headers,
                deadline=deadline,
                method=current_method,
                body=current_body,
                can_retry_stale=can_retry_stale,
            )

            location = response.headers.get("location")
            if (
                response.status in _REDIRECT_STATUSES
                and location
                and redirect_idx < self._max_redirects
            ):
                next_url = urllib.parse.urljoin(current_url, location)
                next_parsed = urllib.parse.urlsplit(next_url)
                next_scheme = next_parsed.scheme.lower()
                next_host = next_parsed.hostname
                if next_scheme not in ("http", "https") or not next_host:
                    return response
                next_port = next_parsed.port or (443 if next_scheme == "https" else 80)
                if (next_scheme, next_host.lower(), next_port) != (scheme, host.lower(), port):
                    current_headers = _strip_headers(
                        current_headers, frozenset({"authorization", "host"})
                    )
                if response.status == 303 or (
                    response.status in (301, 302) and current_method == "POST"
                ):
                    current_method = "GET"
                    current_body = None
                    current_headers = _strip_headers(
                        current_headers, frozenset({"content-type", "content-length"})
                    )
                current_url = next_url
                continue

            return response

        raise http.client.HTTPException("Too many redirects")
