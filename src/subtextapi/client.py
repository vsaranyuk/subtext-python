"""Synchronous and asynchronous stdlib-only clients for Subtext."""

from __future__ import annotations

import asyncio
import datetime
import email.utils
import http.client
import inspect
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from .errors import SubtextError
from .models import (
    Account,
    BatchFormat,
    BatchJob,
    BatchJobCreated,
    ChannelLatest,
    ChannelResolution,
    ChannelTab,
    ChannelVideosPage,
    CommentsPage,
    DurationFilter,
    Languages,
    PlaylistPage,
    SearchPage,
    SearchSort,
    SearchType,
    Transcript,
    UploadDateFilter,
    VideoMetadata,
)

__version__ = "1.1.0"

DEFAULT_BASE_URL = "https://subtextapi.com"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_SAFE_POST_RETRY_CODES = frozenset({"rate_limited", "busy"})
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,64}$")
CURSOR_PREFIX = "cur_v1."
TRANSCRIPT_TEXT_FORMATS = frozenset({"md", "text", "srt", "vtt"})
COMMENTS_TEXT_FORMATS = frozenset({"md", "text", "csv"})
COMMENT_SORTS = frozenset({"top", "newest"})
CHANNEL_TABS = frozenset({"videos", "shorts", "streams"})
SEARCH_TYPES = frozenset({"video", "channel", "playlist"})
SEARCH_SORTS = frozenset({"relevance", "views", "date"})
UPLOAD_DATE_FILTERS = frozenset({"all", "hour", "today", "week", "month", "year"})
DURATION_FILTERS = frozenset({"all", "short", "medium", "long"})
BATCH_FORMATS = frozenset({"json", "text", "md", "srt", "vtt"})
_NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException)

TranscriptTextFormat = Literal["md", "text", "srt", "vtt"]
CommentsTextFormat = Literal["md", "text", "csv"]
CommentSort = Literal["top", "newest"]


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


LegacyTransport = Callable[[str, dict[str, str], float], HttpResponse]


class PostTransport(Protocol):
    def __call__(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float,
        *,
        method: str = ...,
        body: bytes | None = ...,
    ) -> HttpResponse: ...


Transport = LegacyTransport | PostTransport


def _default_transport(
    url: str,
    headers: dict[str, str],
    timeout: float,
    *,
    method: str = "GET",
    body: bytes | None = None,
) -> HttpResponse:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=resp.status, headers=resp_headers, body=resp.read())
    except urllib.error.HTTPError as exc:
        try:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            resp_body = exc.read() if hasattr(exc, "read") else b""
            return HttpResponse(status=exc.code, headers=resp_headers, body=resp_body)
        finally:
            exc.close()


def _transport_accepts_method_body(fn: Transport) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw:
        return True
    return "method" in params and "body" in params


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


def _validate_channel(channel: str) -> str:
    trimmed = channel.strip() if isinstance(channel, str) else ""
    if not trimmed:
        raise SubtextError(
            "channel must be a non-empty @handle, UC... ID, or YouTube URL",
            code="invalid_parameter",
            status=422,
            param="channel",
        )
    return trimmed


def _validate_job_id(job_id: str) -> str:
    trimmed = job_id.strip() if isinstance(job_id, str) else ""
    if not JOB_ID_RE.match(trimmed):
        raise SubtextError(
            "job_id must be 4 to 64 characters matching [A-Za-z0-9_.:-]",
            code="invalid_parameter",
            status=422,
            param="job_id",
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


def _validate_int_range(value: int, *, low: int, high: int, param: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (low <= value <= high):
        raise SubtextError(
            f"{param} must be an integer between {low} and {high}",
            code="invalid_parameter",
            status=422,
            param=param,
        )
    return value


def _validate_max_pages(max_pages: int) -> int:
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise SubtextError(
            "max_pages must be an integer >= 1", code="invalid_parameter", status=422
        )
    return max_pages


def _idempotency_headers(idempotency_key: str | None) -> dict[str, str]:
    if idempotency_key and idempotency_key.strip():
        return {"Idempotency-Key": _validate_idempotency_key(idempotency_key)}
    return {}


def _split_primary_or_cursor(
    primary: str | None, cursor: str | None, *, param: str
) -> tuple[str, str]:
    raw_in = primary.strip() if isinstance(primary, str) else ""
    cur_in = cursor.strip() if isinstance(cursor, str) else ""
    if raw_in and cur_in:
        raise SubtextError(
            f"Pass either {param} or cursor, not both",
            code="invalid_parameter",
            status=422,
            param="cursor",
        )
    if not cur_in and raw_in.startswith(CURSOR_PREFIX):
        return "", raw_in
    if not raw_in and not cur_in:
        raise SubtextError(
            f"{param} or cursor is required",
            code="invalid_parameter",
            status=422,
            param=param,
        )
    return raw_in, cur_in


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

    return params, _idempotency_headers(idempotency_key)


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
    _validate_int_range(limit, low=1, high=100, param="limit")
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

    return params, _idempotency_headers(idempotency_key)


def _build_playlist_params(
    playlist: str | None = None,
    *,
    limit: int = 100,
    cursor: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    _validate_int_range(limit, low=1, high=100, param="limit")
    raw_in, cur_in = _split_primary_or_cursor(playlist, cursor, param="playlist")
    params: dict[str, str] = {"limit": str(limit)}
    if cur_in:
        params["cursor"] = cur_in
    else:
        params["playlist"] = raw_in
    return params, _idempotency_headers(idempotency_key)


def _build_channel_videos_params(
    channel: str | None = None,
    *,
    tab: ChannelTab | None = None,
    limit: int = 100,
    cursor: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    _validate_int_range(limit, low=1, high=100, param="limit")
    if tab is not None and tab not in CHANNEL_TABS:
        raise SubtextError(
            "tab must be 'videos', 'shorts', or 'streams'",
            code="invalid_parameter",
            status=422,
            param="tab",
        )
    raw_in, cur_in = _split_primary_or_cursor(channel, cursor, param="channel")
    params: dict[str, str] = {"limit": str(limit)}
    if cur_in:
        params["cursor"] = cur_in
    else:
        params["channel"] = raw_in
    if tab is not None:
        params["tab"] = tab
    return params, _idempotency_headers(idempotency_key)


def _build_search_params(
    query: str | None = None,
    *,
    type: SearchType | None = None,
    sort: SearchSort | None = None,
    upload_date: UploadDateFilter | None = None,
    duration: DurationFilter | None = None,
    cursor: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    if type is not None and type not in SEARCH_TYPES:
        raise SubtextError(
            "type must be 'video', 'channel', or 'playlist'",
            code="invalid_parameter",
            status=422,
            param="type",
        )
    if sort is not None and sort not in SEARCH_SORTS:
        raise SubtextError(
            "sort must be 'relevance', 'views', or 'date'",
            code="invalid_parameter",
            status=422,
            param="sort",
        )
    if upload_date is not None and upload_date not in UPLOAD_DATE_FILTERS:
        raise SubtextError(
            "upload_date must be 'all', 'hour', 'today', 'week', 'month', or 'year'",
            code="invalid_parameter",
            status=422,
            param="upload_date",
        )
    if duration is not None and duration not in DURATION_FILTERS:
        raise SubtextError(
            "duration must be 'all', 'short', 'medium', or 'long'",
            code="invalid_parameter",
            status=422,
            param="duration",
        )
    raw_in, cur_in = _split_primary_or_cursor(query, cursor, param="q")
    params: dict[str, str] = {}
    if cur_in:
        params["cursor"] = cur_in
    else:
        if len(raw_in) > 200:
            raise SubtextError(
                "query cannot exceed 200 characters",
                code="invalid_parameter",
                status=422,
                param="q",
            )
        params["q"] = raw_in
    if type is not None:
        params["type"] = type
    if sort is not None:
        params["sort"] = sort
    if upload_date is not None:
        params["upload_date"] = upload_date
    if duration is not None:
        params["duration"] = duration
    return params, _idempotency_headers(idempotency_key)


def _build_batch_payload(
    *,
    videos: Sequence[str] | None = None,
    playlist: str | None = None,
    channel: str | None = None,
    tab: ChannelTab = "videos",
    limit: int = 20,
    lang: str | None = None,
    translate: str | None = None,
    format: BatchFormat = "json",
    timestamps: bool = False,
    webhook_url: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    has_videos = videos is not None
    clean_playlist = playlist.strip() if isinstance(playlist, str) else ""
    clean_channel = channel.strip() if isinstance(channel, str) else ""
    source_count = int(has_videos) + int(bool(clean_playlist)) + int(bool(clean_channel))
    if source_count != 1:
        raise SubtextError(
            "Provide exactly one source: videos, playlist, or channel",
            code="invalid_parameter",
            status=422,
            param="videos",
        )

    if tab not in CHANNEL_TABS:
        raise SubtextError(
            "tab must be 'videos', 'shorts', or 'streams'",
            code="invalid_parameter",
            status=422,
            param="tab",
        )
    if format not in BATCH_FORMATS:
        raise SubtextError(
            "format must be 'json', 'text', 'md', 'srt', or 'vtt'",
            code="invalid_parameter",
            status=422,
            param="format",
        )

    payload: dict[str, Any] = {"format": format}
    if videos is not None:
        if isinstance(videos, (str, bytes)):
            raise SubtextError(
                "videos must be a sequence of 1 to 50 YouTube URLs or IDs",
                code="invalid_parameter",
                status=422,
                param="videos",
            )
        cleaned_videos = [v.strip() if isinstance(v, str) else "" for v in videos]
        if not (1 <= len(cleaned_videos) <= 50) or any(not v for v in cleaned_videos):
            raise SubtextError(
                "videos must contain 1 to 50 non-empty YouTube URLs or IDs",
                code="invalid_parameter",
                status=422,
                param="videos",
            )
        payload["videos"] = cleaned_videos
    else:
        _validate_int_range(limit, low=1, high=50, param="limit")
        payload["limit"] = limit
        if clean_playlist:
            payload["playlist"] = clean_playlist
        else:
            payload["channel"] = clean_channel
            payload["tab"] = tab

    if lang and lang.strip():
        payload["lang"] = lang.strip()
    if translate and translate.strip():
        payload["translate"] = translate.strip()
    if timestamps:
        payload["timestamps"] = True
    if webhook_url is not None:
        if not isinstance(webhook_url, str) or not webhook_url.strip():
            raise SubtextError(
                "webhook_url must be a valid https:// URL",
                code="invalid_parameter",
                status=422,
                param="webhook_url",
            )
        clean_wh = webhook_url.strip()
        if not re.match(r"^https://[^/\\?#\s]", clean_wh, re.IGNORECASE):
            raise SubtextError(
                "webhook_url must be a valid https:// URL with a host",
                code="invalid_parameter",
                status=422,
                param="webhook_url",
            )
        try:
            parts = urllib.parse.urlsplit(clean_wh)
            host = parts.hostname
        except ValueError as exc:
            raise SubtextError(
                "webhook_url must be a valid https:// URL with a host",
                code="invalid_parameter",
                status=422,
                param="webhook_url",
            ) from exc
        if parts.scheme.lower() != "https" or not host:
            raise SubtextError(
                "webhook_url must be a valid https:// URL with a host",
                code="invalid_parameter",
                status=422,
                param="webhook_url",
            )
        payload["webhook_url"] = clean_wh

    headers: dict[str, str] = {}
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise SubtextError(
                "idempotency_key must be non-empty when provided",
                code="invalid_parameter",
                status=422,
                param="Idempotency-Key",
            )
        headers["Idempotency-Key"] = _validate_idempotency_key(idempotency_key)

    return payload, headers


def _validate_wait_params(poll_interval: float, timeout: float) -> tuple[float, float]:
    bad_poll = (
        isinstance(poll_interval, bool)
        or not isinstance(poll_interval, (int, float))
        or not math.isfinite(poll_interval)
        or poll_interval <= 0
    )
    if bad_poll:
        raise SubtextError(
            "poll_interval must be a finite number > 0",
            code="invalid_parameter",
            status=422,
            param="poll_interval",
        )
    bad_timeout = (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    )
    if bad_timeout:
        raise SubtextError(
            "timeout must be a finite number > 0",
            code="invalid_parameter",
            status=422,
            param="timeout",
        )
    return float(poll_interval), float(timeout)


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


def _can_retry_http_error(err: SubtextError, *, method: str, has_idempotency_key: bool) -> bool:
    if not err.retryable:
        return False
    if method == "POST" and not has_idempotency_key:
        # Without an Idempotency-Key, only retry explicit pre-commit rejections from the API.
        return err.status in (429, 503) and err.code in _SAFE_POST_RETRY_CODES
    return True


class Subtext:
    """Synchronous client for the Subtext YouTube Transcript, Comments, Discovery & Batch API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        transport: Transport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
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
        self._transport: Transport = transport or _default_transport
        self._transport_supports_post = (
            True if transport is None else _transport_accepts_method_body(transport)
        )
        self._sleep = sleep_fn
        self._clock = clock_fn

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
        _validate_max_pages(max_pages)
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

    def video(self, video: str, *, idempotency_key: str | None = None) -> VideoMetadata:
        """Fetch public video metadata, chapters, stats, and tracks (1 credit or daily trial)."""
        params = {"video": _validate_video(video)}
        headers = _idempotency_headers(idempotency_key)
        return VideoMetadata.from_dict(self._request_json("/api/v1/video", params, headers))

    def playlist(
        self,
        playlist: str | None = None,
        *,
        limit: int = 100,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> PlaylistPage:
        """List videos in a public playlist (1 credit/page; pass `playlist` OR `cursor`)."""
        params, headers = _build_playlist_params(
            playlist, limit=limit, cursor=cursor, idempotency_key=idempotency_key
        )
        return PlaylistPage.from_dict(self._request_json("/api/v1/playlist", params, headers))

    def iter_playlist(
        self,
        playlist: str,
        *,
        limit: int = 100,
        max_pages: int = 5,
    ) -> Iterator[PlaylistPage]:
        """Iterate playlist pages up to `max_pages` (default 5 pages to bound credit spend)."""
        _validate_max_pages(max_pages)
        page = self.playlist(playlist, limit=limit)
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = self.playlist(cursor=page.next_cursor, limit=limit)
            yield page

    def channel_videos(
        self,
        channel: str | None = None,
        *,
        tab: ChannelTab | None = None,
        limit: int = 100,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> ChannelVideosPage:
        """List videos, shorts, or streams on a channel (1 credit/page; `channel` OR `cursor`)."""
        params, headers = _build_channel_videos_params(
            channel, tab=tab, limit=limit, cursor=cursor, idempotency_key=idempotency_key
        )
        return ChannelVideosPage.from_dict(
            self._request_json("/api/v1/channel/videos", params, headers)
        )

    def iter_channel_videos(
        self,
        channel: str,
        *,
        tab: ChannelTab = "videos",
        limit: int = 100,
        max_pages: int = 5,
    ) -> Iterator[ChannelVideosPage]:
        """Iterate channel video pages up to `max_pages` (default 5 pages)."""
        _validate_max_pages(max_pages)
        page = self.channel_videos(channel, tab=tab, limit=limit)
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = self.channel_videos(cursor=page.next_cursor, limit=limit)
            yield page

    def resolve_channel(self, channel: str) -> ChannelResolution:
        """Resolve a @handle, UC... ID, or URL to canonical channel metadata & RSS (0 credits)."""
        data = self._request_json(
            "/api/v1/channel/resolve", {"channel": _validate_channel(channel)}, {}
        )
        return ChannelResolution.from_dict(data)

    def channel_latest(self, channel: str) -> ChannelLatest:
        """Fetch the latest ~15 uploads from a channel's Atom RSS feed (0 credits)."""
        data = self._request_json(
            "/api/v1/channel/latest", {"channel": _validate_channel(channel)}, {}
        )
        return ChannelLatest.from_dict(data)

    def search(
        self,
        query: str | None = None,
        *,
        type: SearchType | None = None,
        sort: SearchSort | None = None,
        upload_date: UploadDateFilter | None = None,
        duration: DurationFilter | None = None,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> SearchPage:
        """Search public YouTube videos, channels, or playlists (1 credit/page or daily trial)."""
        params, headers = _build_search_params(
            query,
            type=type,
            sort=sort,
            upload_date=upload_date,
            duration=duration,
            cursor=cursor,
            idempotency_key=idempotency_key,
        )
        return SearchPage.from_dict(self._request_json("/api/v1/search", params, headers))

    def iter_search(
        self,
        query: str,
        *,
        type: SearchType = "video",
        sort: SearchSort = "relevance",
        upload_date: UploadDateFilter = "all",
        duration: DurationFilter = "all",
        max_pages: int = 5,
    ) -> Iterator[SearchPage]:
        """Iterate YouTube search result pages up to `max_pages` (default 5 pages)."""
        _validate_max_pages(max_pages)
        page = self.search(
            query, type=type, sort=sort, upload_date=upload_date, duration=duration
        )
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = self.search(cursor=page.next_cursor)
            yield page

    def batch_transcripts(
        self,
        *,
        videos: Sequence[str] | None = None,
        playlist: str | None = None,
        channel: str | None = None,
        tab: ChannelTab = "videos",
        limit: int = 20,
        lang: str | None = None,
        translate: str | None = None,
        format: BatchFormat = "json",
        timestamps: bool = False,
        webhook_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> BatchJobCreated:
        """Create an async batch transcript job (202 Accepted; 1 credit per succeeded item)."""
        payload, headers = _build_batch_payload(
            videos=videos,
            playlist=playlist,
            channel=channel,
            tab=tab,
            limit=limit,
            lang=lang,
            translate=translate,
            format=format,
            timestamps=timestamps,
            webhook_url=webhook_url,
            idempotency_key=idempotency_key,
        )
        data = self._request_json_post("/api/v1/transcript/batch", payload, headers)
        return BatchJobCreated.from_dict(data)

    def job(self, job_id: str, *, limit: int = 50, offset: int = 0) -> BatchJob:
        """Poll an async batch transcript job (0 credits; results kept for 24 hours)."""
        return self._job(job_id, limit=limit, offset=offset)

    def _job(
        self,
        job_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        deadline: float | None = None,
    ) -> BatchJob:
        clean_id = _validate_job_id(job_id)
        _validate_int_range(limit, low=1, high=50, param="limit")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise SubtextError(
                "offset must be an integer >= 0",
                code="invalid_parameter",
                status=422,
                param="offset",
            )
        path = f"/api/v1/jobs/{urllib.parse.quote(clean_id, safe='')}"
        params = {"limit": str(limit), "offset": str(offset)}
        return BatchJob.from_dict(self._request_json(path, params, {}, deadline=deadline))

    def wait_for_job(
        self,
        job_id: str,
        *,
        poll_interval: float = 2.0,
        timeout: float = 300.0,
        limit: int = 50,
        offset: int = 0,
    ) -> BatchJob:
        """Poll `job()` until `completed` or `failed`, raising `SubtextError` on timeout."""
        interval, max_wait = _validate_wait_params(poll_interval, timeout)
        deadline = self._clock() + max_wait
        last_status = "unknown"
        while True:
            try:
                current = self._job(job_id, limit=limit, offset=offset, deadline=deadline)
            except SubtextError as exc:
                if exc.code == "timeout" and deadline - self._clock() <= 0:
                    raise SubtextError(
                        f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                        code="timeout",
                        status=504,
                        retryable=True,
                        raw=exc.raw,
                    ) from exc
                raise
            last_status = current.status
            if current.is_done:
                return current
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise SubtextError(
                    f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                    code="timeout",
                    status=504,
                    retryable=True,
                )
            self._sleep(min(interval, remaining))
            if deadline - self._clock() <= 0:
                raise SubtextError(
                    f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                    code="timeout",
                    status=504,
                    retryable=True,
                )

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
        content_type: str | None = None,
    ) -> tuple[str, dict[str, str]]:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{self._base_url}{path}{query}"
        headers = {
            "Accept": accept,
            "User-Agent": f"subtextapi-python/{__version__}",
            **extra_headers,
        }
        if content_type:
            headers["Content-Type"] = content_type
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return url, headers

    def _call_transport(
        self,
        url: str,
        headers: dict[str, str],
        *,
        method: str = "GET",
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        call_timeout = self._timeout if timeout is None else timeout
        if method == "GET" and body is None:
            return self._transport(url, headers, call_timeout)
        if not self._transport_supports_post:
            raise TypeError(
                "Custom transport must accept `method` and `body` keyword arguments for POST calls"
            )
        post_transport = cast(PostTransport, self._transport)
        return post_transport(url, headers, call_timeout, method=method, body=body)

    def _request_json(
        self,
        path: str,
        params: dict[str, str] | None,
        extra_headers: dict[str, str],
        *,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        resp = self._execute(
            path, params, extra_headers, accept="application/json", deadline=deadline
        )
        return _decode_json_body(resp)

    def _request_json_post(
        self, path: str, payload: dict[str, Any], extra_headers: dict[str, str]
    ) -> dict[str, Any]:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        resp = self._execute(
            path,
            None,
            extra_headers,
            accept="application/json",
            method="POST",
            body=encoded,
            content_type="application/json",
        )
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
        method: str = "GET",
        body: bytes | None = None,
        content_type: str | None = None,
        deadline: float | None = None,
    ) -> HttpResponse:
        url, headers = self._prepare_request(
            path, params, extra_headers, accept=accept, content_type=content_type
        )
        has_idem = "Idempotency-Key" in headers
        for attempt in range(self._max_retries + 1):
            call_timeout = self._timeout
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True
                    )
                call_timeout = min(call_timeout, remaining)
            try:
                resp = self._call_transport(
                    url, headers, method=method, body=body, timeout=call_timeout
                )
            except _NETWORK_ERRORS as exc:
                err = _transport_error(exc)
                if deadline is not None and deadline - self._clock() <= 0:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True, raw=exc
                    ) from exc
                if attempt >= self._max_retries or (method == "POST" and not has_idem):
                    raise err from exc
                delay = _retry_delay(attempt, None)
                if deadline is not None:
                    remaining = deadline - self._clock()
                    if remaining <= 0 or delay >= remaining:
                        raise SubtextError(
                            "Request timed out", code="timeout", status=504, retryable=True, raw=exc
                        ) from exc
                self._sleep(delay)
                continue

            if 200 <= resp.status < 300:
                return resp

            err = _parse_error(resp)
            if attempt >= self._max_retries or not _can_retry_http_error(
                err, method=method, has_idempotency_key=has_idem
            ):
                raise err

            delay = _retry_delay(attempt, err.retry_after)
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0 or delay >= remaining:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True
                    )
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
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sync = Subtext(
            api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            transport=transport,
            clock_fn=clock_fn,
        )
        self._asleep = sleep_fn
        self._clock = clock_fn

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
        _validate_max_pages(max_pages)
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

    async def video(self, video: str, *, idempotency_key: str | None = None) -> VideoMetadata:
        params = {"video": _validate_video(video)}
        headers = _idempotency_headers(idempotency_key)
        return VideoMetadata.from_dict(await self._arequest_json("/api/v1/video", params, headers))

    async def playlist(
        self,
        playlist: str | None = None,
        *,
        limit: int = 100,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> PlaylistPage:
        params, headers = _build_playlist_params(
            playlist, limit=limit, cursor=cursor, idempotency_key=idempotency_key
        )
        return PlaylistPage.from_dict(
            await self._arequest_json("/api/v1/playlist", params, headers)
        )

    async def aiter_playlist(
        self,
        playlist: str,
        *,
        limit: int = 100,
        max_pages: int = 5,
    ) -> AsyncIterator[PlaylistPage]:
        _validate_max_pages(max_pages)
        page = await self.playlist(playlist, limit=limit)
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = await self.playlist(cursor=page.next_cursor, limit=limit)
            yield page

    async def channel_videos(
        self,
        channel: str | None = None,
        *,
        tab: ChannelTab | None = None,
        limit: int = 100,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> ChannelVideosPage:
        params, headers = _build_channel_videos_params(
            channel, tab=tab, limit=limit, cursor=cursor, idempotency_key=idempotency_key
        )
        return ChannelVideosPage.from_dict(
            await self._arequest_json("/api/v1/channel/videos", params, headers)
        )

    async def aiter_channel_videos(
        self,
        channel: str,
        *,
        tab: ChannelTab = "videos",
        limit: int = 100,
        max_pages: int = 5,
    ) -> AsyncIterator[ChannelVideosPage]:
        _validate_max_pages(max_pages)
        page = await self.channel_videos(channel, tab=tab, limit=limit)
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = await self.channel_videos(cursor=page.next_cursor, limit=limit)
            yield page

    async def resolve_channel(self, channel: str) -> ChannelResolution:
        data = await self._arequest_json(
            "/api/v1/channel/resolve", {"channel": _validate_channel(channel)}, {}
        )
        return ChannelResolution.from_dict(data)

    async def channel_latest(self, channel: str) -> ChannelLatest:
        data = await self._arequest_json(
            "/api/v1/channel/latest", {"channel": _validate_channel(channel)}, {}
        )
        return ChannelLatest.from_dict(data)

    async def search(
        self,
        query: str | None = None,
        *,
        type: SearchType | None = None,
        sort: SearchSort | None = None,
        upload_date: UploadDateFilter | None = None,
        duration: DurationFilter | None = None,
        cursor: str | None = None,
        idempotency_key: str | None = None,
    ) -> SearchPage:
        params, headers = _build_search_params(
            query,
            type=type,
            sort=sort,
            upload_date=upload_date,
            duration=duration,
            cursor=cursor,
            idempotency_key=idempotency_key,
        )
        return SearchPage.from_dict(await self._arequest_json("/api/v1/search", params, headers))

    async def aiter_search(
        self,
        query: str,
        *,
        type: SearchType = "video",
        sort: SearchSort = "relevance",
        upload_date: UploadDateFilter = "all",
        duration: DurationFilter = "all",
        max_pages: int = 5,
    ) -> AsyncIterator[SearchPage]:
        _validate_max_pages(max_pages)
        page = await self.search(
            query, type=type, sort=sort, upload_date=upload_date, duration=duration
        )
        yield page
        for _ in range(max_pages - 1):
            if not page.has_more or not page.next_cursor:
                break
            page = await self.search(cursor=page.next_cursor)
            yield page

    async def batch_transcripts(
        self,
        *,
        videos: Sequence[str] | None = None,
        playlist: str | None = None,
        channel: str | None = None,
        tab: ChannelTab = "videos",
        limit: int = 20,
        lang: str | None = None,
        translate: str | None = None,
        format: BatchFormat = "json",
        timestamps: bool = False,
        webhook_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> BatchJobCreated:
        payload, headers = _build_batch_payload(
            videos=videos,
            playlist=playlist,
            channel=channel,
            tab=tab,
            limit=limit,
            lang=lang,
            translate=translate,
            format=format,
            timestamps=timestamps,
            webhook_url=webhook_url,
            idempotency_key=idempotency_key,
        )
        data = await self._arequest_json_post("/api/v1/transcript/batch", payload, headers)
        return BatchJobCreated.from_dict(data)

    async def job(self, job_id: str, *, limit: int = 50, offset: int = 0) -> BatchJob:
        return await self._ajob(job_id, limit=limit, offset=offset)

    async def _ajob(
        self,
        job_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        deadline: float | None = None,
    ) -> BatchJob:
        clean_id = _validate_job_id(job_id)
        _validate_int_range(limit, low=1, high=50, param="limit")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise SubtextError(
                "offset must be an integer >= 0",
                code="invalid_parameter",
                status=422,
                param="offset",
            )
        path = f"/api/v1/jobs/{urllib.parse.quote(clean_id, safe='')}"
        params = {"limit": str(limit), "offset": str(offset)}
        return BatchJob.from_dict(await self._arequest_json(path, params, {}, deadline=deadline))

    async def wait_for_job(
        self,
        job_id: str,
        *,
        poll_interval: float = 2.0,
        timeout: float = 300.0,
        limit: int = 50,
        offset: int = 0,
    ) -> BatchJob:
        interval, max_wait = _validate_wait_params(poll_interval, timeout)
        deadline = self._clock() + max_wait
        last_status = "unknown"
        while True:
            try:
                current = await self._ajob(job_id, limit=limit, offset=offset, deadline=deadline)
            except SubtextError as exc:
                if exc.code == "timeout" and deadline - self._clock() <= 0:
                    raise SubtextError(
                        f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                        code="timeout",
                        status=504,
                        retryable=True,
                        raw=exc.raw,
                    ) from exc
                raise
            last_status = current.status
            if current.is_done:
                return current
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise SubtextError(
                    f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                    code="timeout",
                    status=504,
                    retryable=True,
                )
            await self._asleep(min(interval, remaining))
            if deadline - self._clock() <= 0:
                raise SubtextError(
                    f"Timed out waiting for batch job {job_id} (last status: {last_status})",
                    code="timeout",
                    status=504,
                    retryable=True,
                )

    async def account(self) -> Account:
        return Account.from_dict(await self._arequest_json("/api/v1/account", None, {}))

    async def _arequest_json(
        self,
        path: str,
        params: dict[str, str] | None,
        extra_headers: dict[str, str],
        *,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        resp = await self._aexecute(
            path, params, extra_headers, accept="application/json", deadline=deadline
        )
        return _decode_json_body(resp)

    async def _arequest_json_post(
        self, path: str, payload: dict[str, Any], extra_headers: dict[str, str]
    ) -> dict[str, Any]:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        resp = await self._aexecute(
            path,
            None,
            extra_headers,
            accept="application/json",
            method="POST",
            body=encoded,
            content_type="application/json",
        )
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
        method: str = "GET",
        body: bytes | None = None,
        content_type: str | None = None,
        deadline: float | None = None,
    ) -> HttpResponse:
        url, headers = self._sync._prepare_request(
            path, params, extra_headers, accept=accept, content_type=content_type
        )
        has_idem = "Idempotency-Key" in headers
        for attempt in range(self._sync._max_retries + 1):
            call_timeout = self._sync._timeout
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True
                    )
                call_timeout = min(call_timeout, remaining)
            try:
                resp = await asyncio.to_thread(
                    self._sync._call_transport,
                    url,
                    headers,
                    method=method,
                    body=body,
                    timeout=call_timeout,
                )
            except _NETWORK_ERRORS as exc:
                err = _transport_error(exc)
                if deadline is not None and deadline - self._clock() <= 0:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True, raw=exc
                    ) from exc
                if attempt >= self._sync._max_retries or (method == "POST" and not has_idem):
                    raise err from exc
                delay = _retry_delay(attempt, None)
                if deadline is not None:
                    remaining = deadline - self._clock()
                    if remaining <= 0 or delay >= remaining:
                        raise SubtextError(
                            "Request timed out", code="timeout", status=504, retryable=True, raw=exc
                        ) from exc
                await self._asleep(delay)
                continue

            if 200 <= resp.status < 300:
                return resp

            err = _parse_error(resp)
            if attempt >= self._sync._max_retries or not _can_retry_http_error(
                err, method=method, has_idempotency_key=has_idem
            ):
                raise err

            delay = _retry_delay(attempt, err.retry_after)
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0 or delay >= remaining:
                    raise SubtextError(
                        "Request timed out", code="timeout", status=504, retryable=True
                    )
            if delay > 0:
                await self._asleep(delay)

        raise SubtextError("Request failed after retries", code="internal_error", status=500)
