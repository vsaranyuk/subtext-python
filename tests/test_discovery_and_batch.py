from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse

import pytest

from subtextapi import (
    AsyncSubtext,
    BatchFormat,
    ChannelTab,
    HttpResponse,
    SearchChannelItem,
    SearchPlaylistItem,
    SearchVideoItem,
    Subtext,
    SubtextError,
    __version__,
)


def _json_resp(
    payload: dict, status: int = 200, headers: dict[str, str] | None = None
) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"content-type": "application/json", **(headers or {})},
        body=json.dumps(payload).encode("utf-8"),
    )


def _queued_batch_resp(job_id: str = "job_retry1") -> HttpResponse:
    return _json_resp(
        {
            "job_id": job_id,
            "status": "queued",
            "kind": "videos",
            "total_items": 1,
            "poll_url": f"/api/v1/jobs/{job_id}",
            "created_at": 1,
            "expires_at": 2,
        },
        status=202,
    )


def test_version_and_public_type_alias_exports():
    assert __version__ == "1.1.0"
    fmt: BatchFormat = "md"
    tab: ChannelTab = "videos"
    assert fmt == "md" and tab == "videos"


def test_video_metadata_and_idempotency():
    seen: list[tuple[str, dict[str, str]]] = []

    def transport(url: str, headers: dict[str, str], _timeout: float) -> HttpResponse:
        seen.append((url, headers))
        return _json_resp(
            {
                "video_id": "dQw4w9WgXcQ",
                "url": "https://youtu.be/dQw4w9WgXcQ",
                "title": "Demo video",
                "description": "Details",
                "author": "Channel",
                "author_id": "UCYO_jab_esuFRV4b17AJtAw",
                "author_url": "https://www.youtube.com/channel/UCYO_jab_esuFRV4b17AJtAw",
                "duration": 212,
                "views": 1000,
                "likes": 50,
                "published_at": "2026-01-01",
                "tags": ["tutorial"],
                "chapters": [{"title": "Intro", "start": 0, "time_text": "0:00"}],
                "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                "is_live": False,
                "default_language": "en",
                "available_languages": [
                    {
                        "code": "en",
                        "name": "English",
                        "auto_generated": False,
                        "translatable": True,
                    }
                ],
                "credits_remaining": 98,
            }
        )

    client = Subtext("stx_test", transport=transport)
    meta = client.video("dQw4w9WgXcQ", idempotency_key="vid-1")
    parsed = urllib.parse.urlsplit(seen[0][0])
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.path == "/api/v1/video"
    assert qs == {"video": ["dQw4w9WgXcQ"]}
    assert seen[0][1]["Idempotency-Key"] == "vid-1"
    assert meta.title == "Demo video"
    assert meta.views == 1000
    assert meta.chapters[0].title == "Intro"
    assert meta.available_languages[0].code == "en"
    assert meta.credits_remaining == 98


def test_models_handle_explicit_json_null_values_safely():
    def transport(url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        parsed = urllib.parse.urlsplit(url)
        if parsed.path == "/api/v1/video":
            return _json_resp(
                {
                    "video_id": "live1234567",
                    "url": None,
                    "title": None,
                    "description": None,
                    "author": None,
                    "author_id": None,
                    "author_url": None,
                    "duration": None,
                    "views": None,
                    "likes": None,
                    "published_at": None,
                    "tags": None,
                    "chapters": None,
                    "thumbnail_url": None,
                    "is_live": True,
                    "default_language": None,
                    "available_languages": None,
                    "credits_remaining": None,
                }
            )
        return _json_resp(
            {
                "job_id": "job_nulls1",
                "kind": "videos",
                "status": "running",
                "total_items": 1,
                "completed_items": 0,
                "failed_items": 0,
                "credits_charged": 0,
                "has_webhook": False,
                "created_at": 1,
                "started_at": None,
                "finished_at": None,
                "expires_at": 2,
                "error": None,
                "results": [
                    {
                        "index": 0,
                        "video_id": "dQw4w9WgXcQ",
                        "url": None,
                        "status": "pending",
                        "title": None,
                        "author": None,
                        "language": None,
                        "duration": None,
                        "charged": None,
                        "transcript": None,
                        "error_code": None,
                        "error": None,
                    }
                ],
            }
        )

    client = Subtext("stx_test", transport=transport)
    meta = client.video("live1234567")
    assert meta.title == ""
    assert meta.duration == 0
    assert meta.views is None
    assert meta.tags == []

    job = client.job("job_nulls1")
    item = job.results[0]
    assert item.title == ""
    assert item.author == ""
    assert item.language == ""
    assert item.duration == 0.0
    assert item.charged == 0
    assert item.transcript is None


def test_playlist_channel_and_search_pagination_and_bare_cursor():
    seen_queries: list[tuple[str, dict[str, list[str]]]] = []

    def transport(url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        seen_queries.append((parsed.path, qs))
        if parsed.path == "/api/v1/playlist":
            is_second = "cursor" in qs
            return _json_resp(
                {
                    "playlist_id": "PL1234567890",
                    "title": "Course",
                    "author": "Teacher",
                    "author_url": "",
                    "video_count": 2,
                    "items": [
                        {
                            "video_id": "v2" if is_second else "v1",
                            "url": "https://youtu.be/v1",
                            "title": "Lesson",
                            "author": "Teacher",
                            "author_url": "",
                            "duration": 60,
                            "duration_text": "1:00",
                            "thumbnail_url": "",
                            "index": 1 if is_second else 0,
                        }
                    ],
                    "has_more": not is_second,
                    "next_cursor": None if is_second else "cur_v1.pl_next",
                    "credits_remaining": 97,
                }
            )
        if parsed.path == "/api/v1/channel/videos":
            is_second = "cursor" in qs
            return _json_resp(
                {
                    "channel_id": "UC1234567890123456789012",
                    "channel_title": "Chan",
                    "handle": "@chan",
                    "channel_url": "https://www.youtube.com/channel/UC1234567890123456789012",
                    "tab": "shorts",
                    "items": [
                        {
                            "video_id": "s2" if is_second else "s1",
                            "url": "",
                            "title": "Short",
                            "author": "Chan",
                            "duration": 30,
                            "duration_text": "0:30",
                            "published_text": "1 day ago",
                            "view_count_text": "5K views",
                            "thumbnail_url": "",
                        }
                    ],
                    "has_more": not is_second,
                    "next_cursor": None if is_second else "cur_v1.ch_next",
                    "credits_remaining": 96,
                }
            )
        if parsed.path == "/api/v1/search":
            is_second = "cursor" in qs
            return _json_resp(
                {
                    "query": "neural networks",
                    "type": "video",
                    "items": [
                        {
                            "video_id": "sr2" if is_second else "sr1",
                            "url": "",
                            "title": "NN",
                            "author": "3b1b",
                            "author_url": "",
                            "duration": 100,
                            "duration_text": "1:40",
                            "published_text": "1 year ago",
                            "view_count_text": "1M views",
                            "thumbnail_url": "",
                            "kind": "video",
                        }
                    ],
                    "has_more": not is_second,
                    "next_cursor": None if is_second else "cur_v1.sr_next",
                    "credits_remaining": 95,
                }
            )
        raise AssertionError(f"Unexpected path: {parsed.path}")

    client = Subtext("stx_test", transport=transport)
    pl_pages = list(client.iter_playlist("PL1234567890", limit=10))
    assert [p.items[0].video_id for p in pl_pages] == ["v1", "v2"]

    ch_pages = list(client.iter_channel_videos("@chan", tab="shorts", limit=15))
    assert [p.items[0].video_id for p in ch_pages] == ["s1", "s2"]

    sr_pages = list(
        client.iter_search(
            "neural networks",
            type="video",
            sort="views",
            upload_date="month",
            duration="medium",
        )
    )
    assert [p.items[0].video_id for p in sr_pages] == ["sr1", "sr2"]
    assert isinstance(sr_pages[0].items[0], SearchVideoItem)

    # Bare cur_v1. cursor passed positionally also maps cleanly to cursor query param.
    client.playlist("cur_v1.direct_pl", limit=5)

    assert seen_queries[0] == ("/api/v1/playlist", {"limit": ["10"], "playlist": ["PL1234567890"]})
    assert seen_queries[1] == ("/api/v1/playlist", {"limit": ["10"], "cursor": ["cur_v1.pl_next"]})
    assert seen_queries[2] == (
        "/api/v1/channel/videos",
        {"limit": ["15"], "channel": ["@chan"], "tab": ["shorts"]},
    )
    assert seen_queries[3] == (
        "/api/v1/channel/videos",
        {"limit": ["15"], "cursor": ["cur_v1.ch_next"]},
    )
    assert seen_queries[4] == (
        "/api/v1/search",
        {
            "q": ["neural networks"],
            "type": ["video"],
            "sort": ["views"],
            "upload_date": ["month"],
            "duration": ["medium"],
        },
    )
    assert seen_queries[5] == ("/api/v1/search", {"cursor": ["cur_v1.sr_next"]})
    assert seen_queries[6] == ("/api/v1/playlist", {"limit": ["5"], "cursor": ["cur_v1.direct_pl"]})


def test_resolve_channel_latest_and_search_item_discriminated_union():
    def transport(url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/api/v1/channel/resolve":
            return _json_resp(
                {
                    "channel_id": "UCYO_jab_esuFRV4b17AJtAw",
                    "handle": "@3blue1brown",
                    "title": "3Blue1Brown",
                    "channel_url": "https://www.youtube.com/channel/UCYO_jab_esuFRV4b17AJtAw",
                    "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCYO_jab_esuFRV4b17AJtAw",
                    "resolved_from": "handle",
                }
            )
        if parsed.path == "/api/v1/channel/latest":
            return _json_resp(
                {
                    "channel_id": "UCYO_jab_esuFRV4b17AJtAw",
                    "channel_title": "3Blue1Brown",
                    "channel_url": "https://www.youtube.com/channel/UCYO_jab_esuFRV4b17AJtAw",
                    "rss_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCYO_jab_esuFRV4b17AJtAw",
                    "source": "rss",
                    "items": [
                        {
                            "video_id": "dQw4w9WgXcQ",
                            "url": "https://youtu.be/dQw4w9WgXcQ",
                            "title": "Latest",
                            "author": "3Blue1Brown",
                            "published_at": "2026-01-01T00:00:00+00:00",
                            "updated_at": "2026-01-01T00:00:00+00:00",
                            "description": "Desc",
                            "views": 4200,
                            "thumbnail_url": "",
                        }
                    ],
                }
            )
        if parsed.path == "/api/v1/search" and qs.get("type") == ["channel"]:
            return _json_resp(
                {
                    "query": "3b1b",
                    "type": "channel",
                    "items": [
                        {
                            "channel_id": "UCYO_jab_esuFRV4b17AJtAw",
                            "channel_url": "https://www.youtube.com/channel/UCYO_jab_esuFRV4b17AJtAw",
                            "title": "3Blue1Brown",
                            "handle": "@3blue1brown",
                            "subscriber_text": "6M subscribers",
                            "description": "Math",
                            "thumbnail_url": "",
                            "kind": "channel",
                        }
                    ],
                    "has_more": False,
                    "next_cursor": None,
                }
            )
        return _json_resp(
            {
                "query": "math",
                "type": "playlist",
                "items": [
                    {
                        "playlist_id": "PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi",
                        "playlist_url": "https://www.youtube.com/playlist?list=PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi",
                        "title": "Neural networks",
                        "author": "3Blue1Brown",
                        "video_count": 4,
                        "thumbnail_url": "",
                        "kind": "playlist",
                    }
                ],
                "has_more": False,
                "next_cursor": None,
            }
        )

    client = Subtext("stx_test", transport=transport)
    resolved = client.resolve_channel("@3blue1brown")
    assert resolved.channel_id == "UCYO_jab_esuFRV4b17AJtAw"
    assert resolved.resolved_from == "handle"

    latest = client.channel_latest("@3blue1brown")
    assert latest.source == "rss"
    assert latest.items[0].views == 4200

    ch_search = client.search("3b1b", type="channel")
    assert isinstance(ch_search.items[0], SearchChannelItem)
    assert ch_search.items[0].handle == "@3blue1brown"

    pl_search = client.search("math", type="playlist")
    assert isinstance(pl_search.items[0], SearchPlaylistItem)
    assert pl_search.items[0].video_count == 4


def test_batch_transcripts_post_job_polling_and_wait_for_job():
    calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
    polls = 0

    def transport(
        url: str,
        headers: dict[str, str],
        _timeout: float,
        *,
        method: str = "GET",
        body: bytes | None = None,
    ) -> HttpResponse:
        nonlocal polls
        calls.append((method, url, headers, body))
        parsed = urllib.parse.urlsplit(url)
        if method == "POST" and parsed.path == "/api/v1/transcript/batch":
            return _queued_batch_resp("job_01example")
        if method == "GET" and parsed.path == "/api/v1/jobs/job_01example":
            polls += 1
            status = "running" if polls == 1 else "completed"
            return _json_resp(
                {
                    "job_id": "job_01example",
                    "kind": "videos",
                    "status": status,
                    "total_items": 2,
                    "completed_items": 2 if status == "completed" else 1,
                    "failed_items": 0,
                    "credits_charged": 2 if status == "completed" else 1,
                    "has_webhook": True,
                    "created_at": 1797392900,
                    "started_at": 1797392901,
                    "finished_at": 1797392905 if status == "completed" else None,
                    "expires_at": 1797479300,
                    "error": None,
                    "results": [
                        {
                            "index": 0,
                            "video_id": "dQw4w9WgXcQ",
                            "url": "https://youtu.be/dQw4w9WgXcQ",
                            "status": "completed",
                            "title": "Demo",
                            "author": "Chan",
                            "language": "en",
                            "duration": 212.0,
                            "charged": 1,
                            "transcript": "Hello world",
                            "error_code": None,
                            "error": None,
                        }
                    ],
                }
            )
        raise AssertionError(f"Unexpected call: {method} {url}")

    sleeps: list[float] = []
    client = Subtext("stx_batch", transport=transport, sleep_fn=sleeps.append)
    created = client.batch_transcripts(
        videos=["dQw4w9WgXcQ", "arj7oStGLkU"],
        format="text",
        timestamps=True,
        lang="en",
        webhook_url="HTTPS://hooks.example.com/subtext",
        idempotency_key="batch-1",
    )
    assert created.job_id == "job_01example"
    assert created.status == "queued"

    post_method, _post_url, post_headers, post_body = calls[0]
    assert post_method == "POST"
    assert post_headers["Content-Type"] == "application/json"
    assert post_headers["Idempotency-Key"] == "batch-1"
    assert post_body is not None
    assert json.loads(post_body.decode("utf-8")) == {
        "format": "text",
        "videos": ["dQw4w9WgXcQ", "arj7oStGLkU"],
        "lang": "en",
        "timestamps": True,
        "webhook_url": "HTTPS://hooks.example.com/subtext",
    }

    done = client.wait_for_job("job_01example", poll_interval=0.5, timeout=10.0)
    assert done.is_done is True
    assert done.status == "completed"
    assert done.credits_charged == 2
    assert done.results[0].transcript == "Hello world"
    assert sleeps == [0.5]


def test_wait_for_job_caps_per_call_timeout_and_retry_sleeps_to_deadline():
    now = 100.0
    seen_timeouts: list[float] = []

    def fake_clock() -> float:
        return now

    def fake_sleep(dt: float) -> None:
        nonlocal now
        now += dt

    def slow_transport(_url: str, _headers: dict[str, str], timeout: float) -> HttpResponse:
        nonlocal now
        seen_timeouts.append(timeout)
        now += 3.0
        return _json_resp(
            {"error": {"code": "rate_limited", "message": "Slow down", "retryable": True}},
            status=429,
            headers={"retry-after": "30"},
        )

    client = Subtext(
        "stx_key",
        timeout=60.0,
        max_retries=2,
        transport=slow_transport,
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
    )
    with pytest.raises(SubtextError) as exc_info:
        client.wait_for_job("job_slow1", poll_interval=1.0, timeout=5.0)
    assert exc_info.value.code == "timeout"
    assert exc_info.value.status == 504
    assert seen_timeouts == [5.0]
    assert now == 103.0  # did NOT sleep 30s past the 5s deadline


@pytest.mark.parametrize("is_async", [False, True])
def test_wait_for_job_timeout_across_polls_sync_and_async_include_context(is_async: bool):
    now = 100.0

    def fake_clock() -> float:
        return now

    def fake_sleep(dt: float) -> None:
        nonlocal now
        now += dt

    async def fake_asleep(dt: float) -> None:
        nonlocal now
        now += dt

    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        return _json_resp(
            {
                "job_id": "job_slow2",
                "kind": "videos",
                "status": "running",
                "total_items": 1,
                "completed_items": 0,
                "failed_items": 0,
                "credits_charged": 0,
                "has_webhook": False,
                "created_at": 1,
                "started_at": 2,
                "finished_at": None,
                "expires_at": 999,
                "results": [],
            }
        )

    if not is_async:
        client = Subtext("stx_key", transport=transport, sleep_fn=fake_sleep, clock_fn=fake_clock)
        with pytest.raises(SubtextError) as exc_info:
            client.wait_for_job("job_slow2", poll_interval=2.0, timeout=5.0)
        err = exc_info.value
    else:
        async def run_async() -> SubtextError:
            async with AsyncSubtext(
                "stx_key", transport=transport, sleep_fn=fake_asleep, clock_fn=fake_clock
            ) as aclient:
                with pytest.raises(SubtextError) as exc_info:
                    await aclient.wait_for_job("job_slow2", poll_interval=2.0, timeout=5.0)
                return exc_info.value

        err = asyncio.run(run_async())

    assert err.code == "timeout"
    assert err.status == 504
    assert err.retryable is True
    assert "job_slow2" in err.message
    assert "last status: running" in err.message


_ERR_500 = '{"error":{"code":"internal_error","message":"boom","retryable":true}}'
_ERR_504 = '{"error":{"code":"timeout","message":"timeout","retryable":true}}'
_ERR_429 = '{"error":{"code":"rate_limited","message":"slow","retryable":true}}'
_ERR_503_BUSY = '{"error":{"code":"busy","message":"db busy","retryable":true}}'


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize(
    ("status", "body", "idempotency_key", "expected_attempts", "should_succeed"),
    [
        # Without idempotency_key: 500/502/504 and generic proxy 503 make exactly 1 attempt.
        (500, _ERR_500, None, 1, False),
        (502, "Bad Gateway", None, 1, False),
        (504, _ERR_504, None, 1, False),
        (503, "Service Unavailable (proxy)", None, 1, False),
        # Without idempotency_key: explicit pre-commit 429 rate_limited & 503 busy DO retry.
        (429, _ERR_429, None, 2, True),
        (503, _ERR_503_BUSY, None, 2, True),
        # With idempotency_key: 500/502/503/504 all retry safely with identical key & body.
        (500, _ERR_500, "k-500", 2, True),
        (502, "Bad Gateway", "k-502", 2, True),
        (503, "Service Unavailable (proxy)", "k-503", 2, True),
        (504, _ERR_504, "k-504", 2, True),
    ],
)
def test_post_http_retry_matrix_sync_and_async(
    is_async: bool,
    status: int,
    body: str,
    idempotency_key: str | None,
    expected_attempts: int,
    should_succeed: bool,
):
    attempts = 0
    seen_keys: list[str | None] = []
    seen_bodies: list[bytes | None] = []

    def kwargs_transport(
        _url: str, headers: dict[str, str], _timeout: float, **kwargs: object
    ) -> HttpResponse:
        nonlocal attempts
        attempts += 1
        assert kwargs.get("method") == "POST"
        seen_keys.append(headers.get("Idempotency-Key"))
        raw_body = kwargs.get("body")
        seen_bodies.append(raw_body if isinstance(raw_body, bytes) else None)
        if attempts == 1:
            return HttpResponse(
                status=status,
                headers={"retry-after": "0"},
                body=body.encode("utf-8"),
            )
        return _queued_batch_resp()

    if not is_async:
        client = Subtext(
            "stx_key", max_retries=2, transport=kwargs_transport, sleep_fn=lambda _: None
        )
        if should_succeed:
            res = client.batch_transcripts(
                videos=["dQw4w9WgXcQ"], idempotency_key=idempotency_key
            )
            assert res.job_id == "job_retry1"
        else:
            with pytest.raises(SubtextError):
                client.batch_transcripts(videos=["dQw4w9WgXcQ"], idempotency_key=idempotency_key)
    else:
        async def fake_asleep(_dt: float) -> None:
            return None

        async def run_async() -> None:
            async with AsyncSubtext(
                "stx_key", max_retries=2, transport=kwargs_transport, sleep_fn=fake_asleep
            ) as aclient:
                if should_succeed:
                    res = await aclient.batch_transcripts(
                        videos=["dQw4w9WgXcQ"], idempotency_key=idempotency_key
                    )
                    assert res.job_id == "job_retry1"
                else:
                    with pytest.raises(SubtextError):
                        await aclient.batch_transcripts(
                            videos=["dQw4w9WgXcQ"], idempotency_key=idempotency_key
                        )

        asyncio.run(run_async())

    assert attempts == expected_attempts
    if expected_attempts == 2 and idempotency_key:
        assert seen_keys == [idempotency_key, idempotency_key]
        assert seen_bodies[0] == seen_bodies[1]


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize(("idem_key", "expected_attempts"), [(None, 1), ("safe-batch", 2)])
def test_post_network_error_retry_safety_sync_and_async(
    is_async: bool, idem_key: str | None, expected_attempts: int
):
    attempts = 0

    def flaky_post(
        _url: str,
        _headers: dict[str, str],
        _timeout: float,
        *,
        method: str = "GET",
        body: bytes | None = None,
    ) -> HttpResponse:
        nonlocal attempts
        attempts += 1
        assert method == "POST" and body is not None
        if attempts == 1:
            raise urllib.error.URLError("connection dropped after send")
        return _queued_batch_resp()

    if not is_async:
        client = Subtext("stx_key", max_retries=2, transport=flaky_post, sleep_fn=lambda _: None)
        if idem_key is None:
            with pytest.raises(SubtextError) as exc_info:
                client.batch_transcripts(videos=["dQw4w9WgXcQ"])
            assert exc_info.value.code == "network_error"
        else:
            res = client.batch_transcripts(videos=["dQw4w9WgXcQ"], idempotency_key=idem_key)
            assert res.job_id == "job_retry1"
    else:
        async def fake_asleep(_dt: float) -> None:
            return None

        async def run_async() -> None:
            async with AsyncSubtext(
                "stx_key", max_retries=2, transport=flaky_post, sleep_fn=fake_asleep
            ) as aclient:
                if idem_key is None:
                    with pytest.raises(SubtextError) as exc_info:
                        await aclient.batch_transcripts(videos=["dQw4w9WgXcQ"])
                    assert exc_info.value.code == "network_error"
                else:
                    res = await aclient.batch_transcripts(
                        videos=["dQw4w9WgXcQ"], idempotency_key=idem_key
                    )
                    assert res.job_id == "job_retry1"

        asyncio.run(run_async())

    assert attempts == expected_attempts


def test_legacy_3_arg_transport_raises_clear_type_error_on_post():
    def legacy_get_only(url: str, headers: dict[str, str], timeout: float) -> HttpResponse:
        return _json_resp({})

    client = Subtext("stx_key", transport=legacy_get_only)
    with pytest.raises(TypeError, match="method.*body"):
        client.batch_transcripts(videos=["dQw4w9WgXcQ"])


def test_discovery_and_batch_validation_rejects_bad_inputs_before_network():
    called = False

    def transport(
        _url: str,
        _headers: dict[str, str],
        _timeout: float,
        *,
        method: str = "GET",
        body: bytes | None = None,
    ) -> HttpResponse:
        nonlocal called
        called = True
        return _json_resp({})

    client = Subtext("stx_key", transport=transport)

    with pytest.raises(SubtextError):
        client.playlist()
    with pytest.raises(SubtextError):
        client.playlist("PL1234567890", cursor="cur_v1.abc")
    with pytest.raises(SubtextError):
        client.playlist("PL1234567890", limit=101)
    with pytest.raises(SubtextError):
        client.channel_videos()
    with pytest.raises(SubtextError):
        client.channel_videos("@chan", cursor="cur_v1.abc")
    with pytest.raises(SubtextError):
        client.channel_videos("@chan", tab="live")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        client.resolve_channel("   ")
    with pytest.raises(SubtextError):
        client.channel_latest("")
    with pytest.raises(SubtextError):
        client.search()
    with pytest.raises(SubtextError):
        client.search("ai", cursor="cur_v1.abc")
    with pytest.raises(SubtextError):
        client.search("a" * 201)
    with pytest.raises(SubtextError):
        client.search("ai", type="short")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        client.batch_transcripts()
    with pytest.raises(SubtextError):
        client.batch_transcripts(videos=["dQw4w9WgXcQ"], playlist="PL1234567890")
    with pytest.raises(SubtextError):
        client.batch_transcripts(videos=[])
    with pytest.raises(SubtextError):
        client.batch_transcripts(videos="dQw4w9WgXcQ")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        client.batch_transcripts(playlist="PL1234567890", limit=51)
    with pytest.raises(SubtextError):
        client.batch_transcripts(
            playlist="PL1234567890", webhook_url="http://insecure.example.com/hook"
        )
    with pytest.raises(SubtextError):
        client.batch_transcripts(playlist="PL1234567890", webhook_url="https://")
    with pytest.raises(SubtextError):
        client.batch_transcripts(playlist="PL1234567890", webhook_url="https://[invalid")
    with pytest.raises(SubtextError):
        client.batch_transcripts(playlist="PL1234567890", webhook_url="https:///hook")
    with pytest.raises(SubtextError):
        client.batch_transcripts(
            playlist="PL1234567890", webhook_url="https:hooks.example.com/x"
        )
    with pytest.raises(SubtextError):
        client.batch_transcripts(playlist="PL1234567890", webhook_url="   ")
    with pytest.raises(SubtextError):
        client.batch_transcripts(videos=["dQw4w9WgXcQ"], idempotency_key="   ")
    with pytest.raises(SubtextError):
        client.job("../etc")
    with pytest.raises(SubtextError):
        client.job("job_01example", limit=51)
    with pytest.raises(SubtextError):
        client.job("job_01example", offset=-1)
    with pytest.raises(SubtextError):
        client.wait_for_job("job_01example", poll_interval=0)
    with pytest.raises(SubtextError):
        client.wait_for_job("job_01example", poll_interval=-1)
    with pytest.raises(SubtextError):
        client.wait_for_job("job_01example", timeout=0)

    assert called is False


def test_async_discovery_and_batch_end_to_end():
    polls = 0

    def transport(
        url: str,
        _headers: dict[str, str],
        _timeout: float,
        *,
        method: str = "GET",
        body: bytes | None = None,
    ) -> HttpResponse:
        nonlocal polls
        parsed = urllib.parse.urlsplit(url)
        if parsed.path == "/api/v1/video":
            return _json_resp({"video_id": "dQw4w9WgXcQ", "title": "Async Video", "duration": 10})
        if parsed.path == "/api/v1/channel/resolve":
            return _json_resp({"channel_id": "UC1234567890123456789012", "handle": "@demo"})
        if parsed.path == "/api/v1/channel/latest":
            return _json_resp(
                {"channel_id": "UC1234567890123456789012", "source": "rss", "items": []}
            )
        if parsed.path == "/api/v1/playlist":
            return _json_resp(
                {"playlist_id": "PL1234567890", "items": [], "has_more": False, "next_cursor": None}
            )
        if parsed.path == "/api/v1/channel/videos":
            return _json_resp(
                {
                    "channel_id": "UC1234567890123456789012",
                    "tab": "videos",
                    "items": [],
                    "has_more": False,
                    "next_cursor": None,
                }
            )
        if parsed.path == "/api/v1/search":
            return _json_resp(
                {
                    "query": "demo",
                    "type": "video",
                    "items": [],
                    "has_more": False,
                    "next_cursor": None,
                }
            )
        if method == "POST" and parsed.path == "/api/v1/transcript/batch":
            assert body is not None and json.loads(body.decode("utf-8")) == {
                "format": "json",
                "limit": 5,
                "channel": "@demo",
                "tab": "videos",
            }
            return _queued_batch_resp("job_async1")
        if parsed.path == "/api/v1/jobs/job_async1":
            polls += 1
            return _json_resp(
                {
                    "job_id": "job_async1",
                    "kind": "channel",
                    "status": "completed" if polls >= 2 else "running",
                    "total_items": 5,
                    "completed_items": 5 if polls >= 2 else 1,
                    "failed_items": 0,
                    "credits_charged": 5 if polls >= 2 else 1,
                    "has_webhook": False,
                    "created_at": 1,
                    "started_at": 2,
                    "finished_at": 3 if polls >= 2 else None,
                    "expires_at": 999,
                    "results": [],
                }
            )
        raise AssertionError(f"Unexpected {method} {url}")

    async def fake_sleep(_dt: float) -> None:
        return None

    async def run() -> None:
        async with AsyncSubtext("stx_async", transport=transport, sleep_fn=fake_sleep) as client:
            assert (await client.video("dQw4w9WgXcQ")).title == "Async Video"
            assert (await client.resolve_channel("@demo")).channel_id == "UC1234567890123456789012"
            assert (await client.channel_latest("@demo")).source == "rss"
            assert len([p async for p in client.aiter_playlist("PL1234567890")]) == 1
            assert len([p async for p in client.aiter_channel_videos("@demo")]) == 1
            assert len([p async for p in client.aiter_search("demo")]) == 1
            created = await client.batch_transcripts(channel="@demo", tab="videos", limit=5)
            done = await client.wait_for_job(created.job_id, poll_interval=0.1, timeout=5.0)
            assert done.status == "completed" and done.completed_items == 5

    asyncio.run(run())
