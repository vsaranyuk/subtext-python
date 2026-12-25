"""Zero-dependency HTTP/1.1 Keep-Alive + gzip transport using Python stdlib."""

from __future__ import annotations

import gzip
import http.client
import os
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
    ConnectionAbortedError,
    BrokenPipeError,
    ssl.SSLEOFError,
)
_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MiB safety cap against decompression bombs
_READ_CHUNK_SIZE = 65_536
_PoolBucket = deque[tuple[http.client.HTTPConnection, float]]
_PoolMap = dict[tuple[str, str, int], _PoolBucket]


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable automatic urllib redirects so KeepAliveTransport owns redirect security."""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        return None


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


def _decompress_stream(data: bytes, *, wbits: int, max_bytes: int, label: str) -> bytes:
    """Decompress gzip or deflate bytes with a strict output size cap (multi-member safe)."""
    out = bytearray()
    remaining = data
    while remaining:
        decomp = zlib.decompressobj(wbits)
        try:
            chunk = decomp.decompress(remaining, max_bytes - len(out) + 1)
        except zlib.error as exc:
            raise http.client.HTTPException(f"Invalid {label} response body") from exc
        out.extend(chunk)
        if len(out) > max_bytes or decomp.unconsumed_tail:
            raise http.client.HTTPException(
                f"Decompressed {label} response exceeded {max_bytes} byte limit"
            )
        try:
            tail = decomp.flush()
        except zlib.error as exc:
            raise http.client.HTTPException(f"Invalid {label} response body") from exc
        out.extend(tail)
        if len(out) > max_bytes:
            raise http.client.HTTPException(
                f"Decompressed {label} response exceeded {max_bytes} byte limit"
            )
        if not decomp.eof:
            raise http.client.HTTPException(f"Truncated {label} response body")
        remaining = decomp.unused_data
    return bytes(out)


def _decompress_body(
    body: bytes, content_encoding: str | None, *, max_bytes: int = _MAX_DECOMPRESSED_BYTES
) -> bytes:
    if not body or not content_encoding:
        return body
    encodings = [part.strip().lower() for part in content_encoding.split(",") if part.strip()]
    data = body
    for enc in reversed(encodings):
        if enc in ("", "identity"):
            continue
        if enc in ("gzip", "x-gzip"):
            try:
                data = _decompress_stream(
                    data, wbits=16 + zlib.MAX_WBITS, max_bytes=max_bytes, label=enc
                )
            except (EOFError, zlib.error, gzip.BadGzipFile, OSError) as exc:
                raise http.client.HTTPException(f"Invalid {enc} response body") from exc
        elif enc == "deflate":
            try:
                data = _decompress_stream(
                    data, wbits=zlib.MAX_WBITS, max_bytes=max_bytes, label=enc
                )
            except http.client.HTTPException as first_exc:
                if "exceeded" in str(first_exc):
                    raise
                data = _decompress_stream(
                    data, wbits=-zlib.MAX_WBITS, max_bytes=max_bytes, label=enc
                )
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


def _read_response_with_deadline(
    conn: http.client.HTTPConnection,
    resp: http.client.HTTPResponse,
    deadline: float,
) -> bytes:
    """Read an HTTPResponse in chunks while tightening socket timeout against overall deadline."""
    chunks: list[bytes] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Request timed out")
        sock = conn.sock
        if sock is not None:
            sock.settimeout(remaining)
        chunk = resp.read1(_READ_CHUNK_SIZE)
        if not chunk:
            break
        chunks.append(chunk)
    # Python 3.10's HTTPResponse.read1() does not finalize internal close state at EOF;
    # a trailing read() after empty read1() performs no I/O and returns the conn to IDLE.
    if not resp.isclosed():
        tail = resp.read()
        if tail:
            chunks.append(tail)
    return b"".join(chunks)


def _encode_target(parsed: urllib.parse.SplitResult) -> str:
    path = urllib.parse.quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if not parsed.query:
        return path
    query = urllib.parse.quote(parsed.query, safe="/?:@!$&'()*+,;=-._~%")
    return f"{path}?{query}"


def _parse_http_url(url: str) -> tuple[str, str, int, urllib.parse.SplitResult]:
    try:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise urllib.error.URLError(f"Malformed URL: {url}") from exc
    if scheme not in ("http", "https") or not host:
        raise urllib.error.URLError(f"Unsupported URL: {url}")
    return scheme, host, port, parsed


def _urllib_request(
    url: str,
    headers: dict[str, str],
    timeout: float,
    *,
    method: str = "GET",
    body: bytes | None = None,
    ssl_context: ssl.SSLContext | None = None,
    follow_redirects: bool = True,
    proxies: dict[str, str] | None = None,
    max_decompressed_bytes: int = _MAX_DECOMPRESSED_BYTES,
) -> HttpResponse:
    wire_headers = _prepare_wire_headers(headers, keep_alive=False)
    req = urllib.request.Request(url, data=body, headers=wire_headers, method=method)
    handlers: list[urllib.request.BaseHandler] = []
    if proxies is not None:
        handlers.append(urllib.request.ProxyHandler(proxies))
    if not follow_redirects:
        handlers.append(_NoRedirectHandler())
    if url.lower().startswith("https://") and ssl_context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw_body = resp.read()
            decoded = _decompress_body(
                raw_body,
                resp_headers.get("content-encoding"),
                max_bytes=max_decompressed_bytes,
            )
            return HttpResponse(status=resp.status, headers=resp_headers, body=decoded)
    except urllib.error.HTTPError as exc:
        try:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            raw_body = exc.read() if hasattr(exc, "read") else b""
            decoded = _decompress_body(
                raw_body,
                resp_headers.get("content-encoding"),
                max_bytes=max_decompressed_bytes,
            )
            return HttpResponse(status=exc.code, headers=resp_headers, body=decoded)
        finally:
            exc.close()


class KeepAliveTransport:
    """Thread-safe, fork-safe stdlib HTTP/1.1 Keep-Alive + gzip transport with proxy fallback."""

    def __init__(
        self,
        *,
        pool_maxsize: int = 8,
        idle_timeout: float = 30.0,
        max_redirects: int = 5,
        max_decompressed_bytes: int = _MAX_DECOMPRESSED_BYTES,
    ) -> None:
        self._pool_maxsize = pool_maxsize
        self._idle_timeout = idle_timeout
        self._max_redirects = max_redirects
        self._max_decompressed_bytes = max_decompressed_bytes
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._pool: _PoolMap = {}
        self._ssl_context: ssl.SSLContext | None = None
        self._proxies: dict[str, str] | None = None
        self._closed = False
        self._finalizer = weakref.finalize(self, _close_pool_map, self._pool, self._lock)

    def _reset_if_forked(self) -> None:
        """Discard inherited parent sockets after os.fork() without touching parent state."""
        current_pid = os.getpid()
        if current_pid == self._pid:
            return
        self._pid = current_pid
        # Detach old finalizer so child GC does not run TLS shutdown on parent FDs.
        self._finalizer.detach()
        old_pool = self._pool
        self._lock = threading.Lock()
        self._pool = {}
        self._finalizer = weakref.finalize(self, _close_pool_map, self._pool, self._lock)
        # Close raw inherited FDs in child only (decrements kernel refcount without wire I/O).
        for bucket in old_pool.values():
            while bucket:
                conn, _ = bucket.popleft()
                sock = conn.sock
                conn.sock = None
                if sock is not None:
                    try:
                        fd = sock.fileno()
                        if fd >= 0:
                            os.close(fd)
                    except OSError:
                        pass

    def close(self) -> None:
        self._reset_if_forked()
        with self._lock:
            self._closed = True
        _close_pool_map(self._pool, self._lock)

    def _get_ssl_context(self) -> ssl.SSLContext:
        ctx = self._ssl_context
        if ctx is not None:
            return ctx
        with self._lock:
            if self._ssl_context is None:
                created = ssl.create_default_context()
                try:
                    created.set_alpn_protocols(["http/1.1"])
                except (AttributeError, NotImplementedError):
                    pass
                self._ssl_context = created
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
        now = time.monotonic()
        evicted: list[http.client.HTTPConnection] = []
        with self._lock:
            if self._closed:
                evicted.append(conn)
            else:
                # Reap expired idle sockets across all origins to avoid CLOSE_WAIT buildup.
                empty_keys: list[tuple[str, str, int]] = []
                for orig_key, orig_bucket in self._pool.items():
                    while orig_bucket and (now - orig_bucket[0][1] > self._idle_timeout):
                        old_conn, _ = orig_bucket.popleft()
                        evicted.append(old_conn)
                    if not orig_bucket:
                        empty_keys.append(orig_key)
                for orig_key in empty_keys:
                    del self._pool[orig_key]

                bucket = self._pool.setdefault(key, deque())
                bucket.append((conn, now))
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
            if attempt == 0 and can_retry_stale:
                conn, reused = self._checkout(scheme, host, port, remaining)
            else:
                # Non-idempotent requests (unkeyed POST) always use a fresh socket to avoid
                # ambiguous close races on an idle pooled connection.
                conn, reused = self._new_connection(scheme, host, port, remaining), False

            try:
                conn.request(method, target, body=body, headers=wire_headers)
                remaining_after_send = deadline - time.monotonic()
                if remaining_after_send <= 0:
                    raise TimeoutError("Request timed out")
                if conn.sock is not None:
                    conn.sock.settimeout(remaining_after_send)
                resp = conn.getresponse()
                raw_body = _read_response_with_deadline(conn, resp, deadline)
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
            if resp.will_close or not resp.isclosed() or "close" in conn_hdr or conn.sock is None:
                _safe_close(conn)
            else:
                self._checkin(key, conn)

            decoded = _decompress_body(
                raw_body,
                resp_headers.get("content-encoding"),
                max_bytes=self._max_decompressed_bytes,
            )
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
        self._reset_if_forked()
        deadline = time.monotonic() + timeout
        current_url = url
        current_method = method.upper()
        current_body = body
        current_headers = dict(headers)

        for redirect_idx in range(self._max_redirects + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Request timed out")

            scheme, host, port, parsed = _parse_http_url(current_url)

            proxies = self._get_proxies()
            use_proxy = bool(
                proxies and scheme in proxies and not urllib.request.proxy_bypass(host)
            )
            if use_proxy:
                ssl_ctx = self._get_ssl_context() if scheme == "https" else None
                response = _urllib_request(
                    current_url,
                    current_headers,
                    remaining,
                    method=current_method,
                    body=current_body,
                    ssl_context=ssl_ctx,
                    follow_redirects=False,
                    proxies=proxies,
                    max_decompressed_bytes=self._max_decompressed_bytes,
                )
            else:
                target = _encode_target(parsed)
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
                try:
                    next_scheme, next_host, next_port, next_parsed = _parse_http_url(next_url)
                except urllib.error.URLError:
                    return response

                # Never downgrade an HTTPS request to plaintext HTTP on redirect.
                if scheme == "https" and next_scheme == "http":
                    return response

                same_origin = (next_scheme, next_host.lower(), next_port) == (
                    scheme,
                    host.lower(),
                    port,
                )
                if not same_origin:
                    # Never forward a POST/request body across origins on 307/308.
                    if response.status in (307, 308) and current_body is not None:
                        return response
                    current_headers = _strip_headers(
                        current_headers, frozenset({"authorization", "host", "idempotency-key"})
                    )

                if response.status == 303 or (
                    response.status in (301, 302) and current_method == "POST"
                ):
                    current_method = "GET"
                    current_body = None
                    current_headers = _strip_headers(
                        current_headers, frozenset({"content-type", "content-length"})
                    )

                # Rebuild URL with safely percent-encoded path/query for proxy and direct paths.
                safe_target = _encode_target(next_parsed)
                netloc = next_parsed.netloc
                current_url = f"{next_scheme}://{netloc}{safe_target}"
                continue

            return response

        raise http.client.HTTPException("Too many redirects")
