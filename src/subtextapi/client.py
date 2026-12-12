"""Synchronous and asynchronous stdlib-only clients for Subtext."""

from __future__ import annotations

import asyncio
import datetime
import email.utils
import http.client
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from .errors import SubtextError
from .models import Account, CommentsPage, Languages, Transcript

__version__ = "1.0.0"

DEFAULT_BASE_URL = "https://subtextapi.com"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
TRANSCRIPT_TEXT_FORMATS = frozenset({"md", "text", "srt", "vtt"})
COMMENTS_TEXT_FORMATS = frozenset({"md", "text", "csv"})
COMMENT_SORTS = frozenset({"top", "newest"})
_NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException)

TranscriptTextFormat = Literal["md", "text", "srt", "vtt"]
CommentsTextFormat = Literal["md", "text", "csv"]
CommentSort = Literal["top", "newest"]


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


Transport = Callable[[str, dict[str, str], float], HttpResponse]


def _default_transport(url: str, headers: dict[str, str], timeout: float) -> HttpResponse:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=resp.status, headers=resp_headers, body=resp.read())
    except urllib.error.HTTPError as exc:
        try:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            body = exc.read() if hasattr(exc, "read") else b""
            return HttpResponse(status=exc.code, headers=resp_headers, body=body)
        finally:
            exc.close()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _parse_optional_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _transport_error(exc: Exception) -> SubtextError:
    if isinstance(exc, TimeoutError):
        return SubtextError(
            "Request timed out", code="timeout", status=504, retryable=True, raw=exc
        )
    return SubtextError(
        str(exc) or "Network error calling Subtext API",
        code="network_error",
        status=0,
        retryable=True,
        raw=exc,
    )


def _validate_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", cleaned, re.IGNORECASE):
        raise SubtextError(
            "base_url must start with http:// or https://", code="invalid_parameter", status=422
        )
    return re.sub(r"/api/v1$", "", cleaned, flags=re.IGNORECASE)


def _validate_video(video: str) -> str:
    trimmed = video.strip() if isinstance(video, str) else ""
    if not trimmed:
        raise SubtextError(
            "video must be a non-empty YouTube URL or 11-character ID",
            code="invalid_video",
            status=422,
            param="video",
        )
    return trimmed


def _validate_idempotency_key(key: str) -> str:
    trimmed = key.strip()
    if not IDEMPOTENCY_KEY_RE.match(trimmed):
        raise SubtextError(
            "idempotency_key must be 1 to 128 characters matching [A-Za-z0-9_.:-]",
            code="invalid_parameter",
            status=422,
            param="Idempotency-Key",
        )
    return trimmed


def _validate_max_chars(max_chars: int) -> int:
    bad = (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not (100 <= max_chars <= 500_000)
    )
    if bad:
        raise SubtextError(
            "max_chars must be an integer between 100 and 500000",
            code="invalid_parameter",
            status=422,
            param="max_chars",
        )
    return max_chars


def _build_transcript_params(
    video: str,
    fmt: str,
    *,
    lang: str | None = None,
    translate: str | None = None,
    timestamps: bool = False,
    start: float | None = None,
    end: float | None = None,
    max_chars: int | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    params: dict[str, str] = {"video": _validate_video(video), "format": fmt}
    if lang and lang.strip():
        params["lang"] = lang.strip()
    if translate and translate.strip():
        params["translate"] = translate.strip()
    if fmt == "text" and timestamps:
        params["timestamps"] = "true"
    if start is not None:
        bad_start = (
            isinstance(start, bool)
            or not isinstance(start, (int, float))
            or not math.isfinite(start)
            or start < 0
        )
        if bad_start:
            raise SubtextError(
                "start must be a finite number >= 0",
                code="invalid_parameter",
                status=422,
                param="start",
            )
        params["start"] = str(start)
    if end is not None:
        bad_end = (
            isinstance(end, bool)
            or not isinstance(end, (int, float))
            or not math.isfinite(end)
            or end < 0
        )
        if bad_end:
            raise SubtextError(
                "end must be a finite number >= 0",
                code="invalid_parameter",
                status=422,
                param="end",
            )
        if start is not None and end <= start:
            raise SubtextError(
                "end must be greater than start",
                code="invalid_parameter",
                status=422,
                param="end",
            )
        params["end"] = str(end)
    if max_chars is not None:
        params["max_chars"] = str(_validate_max_chars(max_chars))

    headers: dict[str, str] = {}
    if idempotency_key and idempotency_key.strip():
        headers["Idempotency-Key"] = _validate_idempotency_key(idempotency_key)
    return params, headers


def _build_comments_params(
    video: str,
    fmt: str,
    *,
    sort: CommentSort = "top",
    limit: int = 100,
    cursor: str | None = None,
    include_replies: bool = False,
    search: str | None = None,
    max_chars: int | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    if sort not in COMMENT_SORTS:
        raise SubtextError(
            "sort must be 'top' or 'newest'",
            code="invalid_parameter",
            status=422,
            param="sort",
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
        raise SubtextError(
            "limit must be an integer between 1 and 100",
            code="invalid_parameter",
            status=422,
            param="limit",
        )
    params: dict[str, str] = {
        "video": _validate_video(video),
        "format": fmt,
        "sort": sort,
        "limit": str(limit),
    }
    if cursor and cursor.strip():
        params["cursor"] = cursor.strip()
    if include_replies:
        params["include_replies"] = "true"
    if search and search.strip():
        trimmed_search = search.strip()
        if len(trimmed_search) > 200:
            raise SubtextError(
                "search cannot exceed 200 characters",
                code="invalid_parameter",
                status=422,
                param="search",
            )
        params["search"] = trimmed_search
    if max_chars is not None:
        params["max_chars"] = str(_validate_max_chars(max_chars))

    headers: dict[str, str] = {}
    if idempotency_key and idempotency_key.strip():
        headers["Idempotency-Key"] = _validate_idempotency_key(idempotency_key)
    return params, headers


def _parse_error(resp: HttpResponse) -> SubtextError:
    raw_text = resp.body.decode("utf-8", errors="replace")
    parsed: Any = None
    try:
        parsed = json.loads(raw_text) if raw_text else None
    except json.JSONDecodeError:
        parsed = None

    detail = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(detail, dict):
        detail = {}

    code = str(detail.get("code") or f"http_{resp.status}")
    message = str(
        detail.get("message")
        or raw_text.strip()
        or f"Subtext API request failed with HTTP {resp.status}"
    )
    retryable = (
        detail["retryable"]
        if isinstance(detail.get("retryable"), bool)
        else resp.status in RETRYABLE_STATUSES
    )
    request_id = (
        detail.get("request_id")
        if isinstance(detail.get("request_id"), str)
        else resp.headers.get("x-request-id")
    )
    docs_url = detail.get("docs_url") if isinstance(detail.get("docs_url"), str) else None

    retry_after = _parse_retry_after(resp.headers.get("retry-after"))
    if retry_after is None:
        raw_ra = detail.get("retry_after")
        if (
            isinstance(raw_ra, (int, float))
            and not isinstance(raw_ra, bool)
            and math.isfinite(raw_ra)
        ):
            retry_after = max(0.0, float(raw_ra))

    param = detail.get("param") if isinstance(detail.get("param"), str) else None
    raw_cr = detail.get("credits_remaining")
    credits_remaining = (
        raw_cr
        if isinstance(raw_cr, int) and not isinstance(raw_cr, bool)
        else _parse_optional_int(resp.headers.get("x-credits-remaining"))
    )
    topup_url = detail.get("topup_url") if isinstance(detail.get("topup_url"), str) else None
    trial_exhausted = (
        detail["trial_exhausted"] if isinstance(detail.get("trial_exhausted"), bool) else None
    )

    avail_raw = detail.get("available_languages")
    available_languages: list[str] | None = None
    if isinstance(avail_raw, list):
        codes = [
            item
            if isinstance(item, str)
            else item.get("code")
            if isinstance(item, dict) and isinstance(item.get("code"), str)
            else None
            for item in avail_raw
        ]
        available_languages = [c for c in codes if c]

    return SubtextError(
        message,
        code=code,
        status=resp.status,
        retryable=retryable,
        request_id=request_id,
        docs_url=docs_url,
        retry_after=retry_after,
        param=param,
        credits_remaining=credits_remaining,
        topup_url=topup_url,
        trial_exhausted=trial_exhausted,
        available_languages=available_languages,
        raw=parsed if parsed is not None else raw_text,
    )


def _decode_json_body(resp: HttpResponse) -> dict[str, Any]:
    raw_text = resp.body.decode("utf-8", errors="replace")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SubtextError(
            "Subtext API returned invalid JSON",
            code="invalid_response",
            status=resp.status,
            retryable=False,
            request_id=resp.headers.get("x-request-id"),
            raw=raw_text,
        ) from exc
    if not isinstance(data, dict):
        raise SubtextError(
            "Subtext API returned unexpected JSON shape",
            code="invalid_response",
            status=resp.status,
            retryable=False,
            request_id=resp.headers.get("x-request-id"),
            raw=data,
        )
    return data


def _retry_delay(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None:
        return min(retry_after, 30.0)
    return min(float(2**attempt), 10.0)


class Subtext:
    """Synchronous client for the Subtext YouTube Transcript and Comments API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        transport: Transport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get("SUBTEXT_API_KEY")
        self._api_key = resolved_key.strip() if resolved_key and resolved_key.strip() else None
        self._base_url = _validate_base_url(base_url)
        bad_timeout = (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        )
        if bad_timeout:
            raise SubtextError(
                "timeout must be a finite number > 0", code="invalid_parameter", status=422
            )
        self._timeout = float(timeout)
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise SubtextError(
                "max_retries must be an integer >= 0", code="invalid_parameter", status=422
            )
        self._max_retries = max_retries
        self._transport = transport or _default_transport
        self._sleep = sleep_fn

    def __enter__(self) -> Subtext:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def transcript(
        self,
        video: str,
        *,
        lang: str | None = None,
        translate: str | None = None,
        start: float | None = None,
        end: float | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> Transcript:
        """Fetch a JSON transcript (1 credit; 0 on errors or 24h Idempotency-Key replays)."""
        params, headers = _build_transcript_params(
            video,
            "json",
            lang=lang,
            translate=translate,
            start=start,
            end=end,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return Transcript.from_dict(self._request_json("/api/v1/transcript", params, headers))

    def transcript_text(
        self,
        video: str,
        *,
        format: TranscriptTextFormat = "md",
        lang: str | None = None,
        translate: str | None = None,
        timestamps: bool = False,
        start: float | None = None,
        end: float | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Fetch a formatted transcript string (`md`, `text`, `srt`, or `vtt`; 1 credit)."""
        if format not in TRANSCRIPT_TEXT_FORMATS:
            raise SubtextError(
                "format must be 'md', 'text', 'srt', or 'vtt'",
                code="invalid_parameter",
                status=422,
                param="format",
            )
        params, headers = _build_transcript_params(
            video,
            format,
            lang=lang,
            translate=translate,
            timestamps=timestamps,
            start=start,
            end=end,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return self._request_text("/api/v1/transcript", params, headers)

    def languages(self, video: str) -> Languages:
        """List caption tracks, translation targets, and video metadata (0 credits; needs key)."""
        data = self._request_json("/api/v1/languages", {"video": _validate_video(video)}, {})
        return Languages.from_dict(data)

    def comments(
        self,
        video: str,
        *,
        sort: CommentSort = "top",
        limit: int = 100,
        cursor: str | None = None,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> CommentsPage:
        """Fetch one page of public comments as JSON (1 credit, or 2 with replies)."""
        params, headers = _build_comments_params(
            video,
            "json",
            sort=sort,
            limit=limit,
            cursor=cursor,
            include_replies=include_replies,
            search=search,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return CommentsPage.from_dict(self._request_json("/api/v1/comments", params, headers))

    def comments_text(
        self,
        video: str,
        *,
        format: CommentsTextFormat = "md",
        sort: CommentSort = "top",
        limit: int = 100,
        cursor: str | None = None,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Fetch one page of public comments as `md`, `text`, or `csv` (1 or 2 credits)."""
        if format not in COMMENTS_TEXT_FORMATS:
            raise SubtextError(
                "format must be 'md', 'text', or 'csv'",
                code="invalid_parameter",
                status=422,
                param="format",
            )
        params, headers = _build_comments_params(
            video,
            format,
            sort=sort,
            limit=limit,
            cursor=cursor,
            include_replies=include_replies,
            search=search,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return self._request_text("/api/v1/comments", params, headers)

    def iter_comments(
        self,
        video: str,
        *,
        sort: CommentSort = "top",
        limit: int = 100,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        max_pages: int = 5,
    ) -> Iterator[CommentsPage]:
        """Iterate comment pages up to `max_pages` (default 5 pages to bound credit spend)."""
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise SubtextError(
                "max_pages must be an integer >= 1", code="invalid_parameter", status=422
            )
        cursor: str | None = None
        for _ in range(max_pages):
            page = self.comments(
                video,
                sort=sort,
                limit=limit,
                cursor=cursor,
                include_replies=include_replies,
                search=search,
                max_chars=max_chars,
            )
            yield page
            if not page.has_more or not page.next_cursor:
                break
            cursor = page.next_cursor

    def account(self) -> Account:
        """Check remaining credits, plan, rate limit, and key cap (0 credits; needs key)."""
        return Account.from_dict(self._request_json("/api/v1/account", None, {}))

    def _prepare_request(
        self,
        path: str,
        params: dict[str, str] | None,
        extra_headers: dict[str, str],
        *,
        accept: str,
    ) -> tuple[str, dict[str, str]]:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{self._base_url}{path}{query}"
        headers = {
            "Accept": accept,
            "User-Agent": f"subtextapi-python/{__version__}",
            **extra_headers,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return url, headers

    def _request_json(
        self, path: str, params: dict[str, str] | None, extra_headers: dict[str, str]
    ) -> dict[str, Any]:
        resp = self._execute(path, params, extra_headers, accept="application/json")
        return _decode_json_body(resp)

    def _request_text(
        self, path: str, params: dict[str, str] | None, extra_headers: dict[str, str]
    ) -> str:
        resp = self._execute(
            path, params, extra_headers, accept="text/plain, text/markdown, text/csv, */*"
        )
        return resp.body.decode("utf-8")

    def _execute(
        self,
        path: str,
        params: dict[str, str] | None,
        extra_headers: dict[str, str],
        *,
        accept: str,
    ) -> HttpResponse:
        url, headers = self._prepare_request(path, params, extra_headers, accept=accept)
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._transport(url, headers, self._timeout)
            except _NETWORK_ERRORS as exc:
                err = _transport_error(exc)
                if attempt >= self._max_retries:
                    raise err from exc
                self._sleep(_retry_delay(attempt, None))
                continue

            if 200 <= resp.status < 300:
                return resp

            err = _parse_error(resp)
            if attempt >= self._max_retries or not err.retryable:
                raise err

            delay = _retry_delay(attempt, err.retry_after)
            if delay > 0:
                self._sleep(delay)

        raise SubtextError("Request failed after retries", code="internal_error", status=500)


class AsyncSubtext:
    """Asynchronous client for Subtext with zero external dependencies."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        transport: Transport | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._sync = Subtext(
            api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            transport=transport,
        )
        self._asleep = sleep_fn

    async def __aenter__(self) -> AsyncSubtext:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def transcript(
        self,
        video: str,
        *,
        lang: str | None = None,
        translate: str | None = None,
        start: float | None = None,
        end: float | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> Transcript:
        params, headers = _build_transcript_params(
            video,
            "json",
            lang=lang,
            translate=translate,
            start=start,
            end=end,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        data = await self._arequest_json("/api/v1/transcript", params, headers)
        return Transcript.from_dict(data)

    async def transcript_text(
        self,
        video: str,
        *,
        format: TranscriptTextFormat = "md",
        lang: str | None = None,
        translate: str | None = None,
        timestamps: bool = False,
        start: float | None = None,
        end: float | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        if format not in TRANSCRIPT_TEXT_FORMATS:
            raise SubtextError(
                "format must be 'md', 'text', 'srt', or 'vtt'",
                code="invalid_parameter",
                status=422,
                param="format",
            )
        params, headers = _build_transcript_params(
            video,
            format,
            lang=lang,
            translate=translate,
            timestamps=timestamps,
            start=start,
            end=end,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return await self._arequest_text("/api/v1/transcript", params, headers)

    async def languages(self, video: str) -> Languages:
        data = await self._arequest_json(
            "/api/v1/languages", {"video": _validate_video(video)}, {}
        )
        return Languages.from_dict(data)

    async def comments(
        self,
        video: str,
        *,
        sort: CommentSort = "top",
        limit: int = 100,
        cursor: str | None = None,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> CommentsPage:
        params, headers = _build_comments_params(
            video,
            "json",
            sort=sort,
            limit=limit,
            cursor=cursor,
            include_replies=include_replies,
            search=search,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return CommentsPage.from_dict(
            await self._arequest_json("/api/v1/comments", params, headers)
        )

    async def comments_text(
        self,
        video: str,
        *,
        format: CommentsTextFormat = "md",
        sort: CommentSort = "top",
        limit: int = 100,
        cursor: str | None = None,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        if format not in COMMENTS_TEXT_FORMATS:
            raise SubtextError(
                "format must be 'md', 'text', or 'csv'",
                code="invalid_parameter",
                status=422,
                param="format",
            )
        params, headers = _build_comments_params(
            video,
            format,
            sort=sort,
            limit=limit,
            cursor=cursor,
            include_replies=include_replies,
            search=search,
            max_chars=max_chars,
            idempotency_key=idempotency_key,
        )
        return await self._arequest_text("/api/v1/comments", params, headers)

    async def aiter_comments(
        self,
        video: str,
        *,
        sort: CommentSort = "top",
        limit: int = 100,
        include_replies: bool = False,
        search: str | None = None,
        max_chars: int | None = None,
        max_pages: int = 5,
    ) -> AsyncIterator[CommentsPage]:
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise SubtextError(
                "max_pages must be an integer >= 1", code="invalid_parameter", status=422
            )
        cursor: str | None = None
        for _ in range(max_pages):
            page = await self.comments(
                video,
                sort=sort,
                limit=limit,
                cursor=cursor,
                include_replies=include_replies,
                search=search,
                max_chars=max_chars,
            )
            yield page
            if not page.has_more or not page.next_cursor:
                break
            cursor = page.next_cursor

    async def account(self) -> Account:
        return Account.from_dict(await self._arequest_json("/api/v1/account", None, {}))

    async def _arequest_json(
        self, path: str, params: dict[str, str] | None, extra_headers: dict[str, str]
    ) -> dict[str, Any]:
        resp = await self._aexecute(path, params, extra_headers, accept="application/json")
        return _decode_json_body(resp)

    async def _arequest_text(
        self, path: str, params: dict[str, str] | None, extra_headers: dict[str, str]
    ) -> str:
        resp = await self._aexecute(
            path, params, extra_headers, accept="text/plain, text/markdown, text/csv, */*"
        )
        return resp.body.decode("utf-8")

    async def _aexecute(
        self,
        path: str,
        params: dict[str, str] | None,
        extra_headers: dict[str, str],
        *,
        accept: str,
    ) -> HttpResponse:
        url, headers = self._sync._prepare_request(path, params, extra_headers, accept=accept)
        for attempt in range(self._sync._max_retries + 1):
            try:
                resp = await asyncio.to_thread(
                    self._sync._transport, url, headers, self._sync._timeout
                )
            except _NETWORK_ERRORS as exc:
                err = _transport_error(exc)
                if attempt >= self._sync._max_retries:
                    raise err from exc
                await self._asleep(_retry_delay(attempt, None))
                continue

            if 200 <= resp.status < 300:
                return resp

            err = _parse_error(resp)
            if attempt >= self._sync._max_retries or not err.retryable:
                raise err

            delay = _retry_delay(attempt, err.retry_after)
            if delay > 0:
                await self._asleep(delay)

        raise SubtextError("Request failed after retries", code="internal_error", status=500)
