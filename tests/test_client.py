from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse

import pytest

from subtextapi import AsyncSubtext, HttpResponse, Subtext, SubtextError


def _json_resp(
    payload: dict, status: int = 200, headers: dict[str, str] | None = None
) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"content-type": "application/json", **(headers or {})},
        body=json.dumps(payload).encode("utf-8"),
    )


def test_transcript_forwards_params_headers_and_text_property():
    seen: list[tuple[str, dict[str, str]]] = []

    def transport(url: str, headers: dict[str, str], _timeout: float) -> HttpResponse:
        seen.append((url, headers))
        return _json_resp(
            {
                "video_id": "dQw4w9WgXcQ",
                "url": "https://youtu.be/dQw4w9WgXcQ",
                "title": "Demo",
                "author": "Channel",
                "author_url": "https://youtube.com/@channel",
                "language": "en",
                "language_name": "English",
                "source_language": "en",
                "translated": False,
                "auto_generated": False,
                "duration": 120.0,
                "segments": [
                    {"start": 0.0, "duration": 2.0, "text": "Hello"},
                    {"start": 2.0, "duration": 3.0, "text": "world"},
                ],
                "truncated": False,
            }
        )

    client = Subtext("stx_test_123", transport=transport)
    tx = client.transcript(
        "dQw4w9WgXcQ",
        lang="en",
        start=0,
        end=60,
        max_chars=15_000,
        idempotency_key="py-tx-1",
    )

    assert len(seen) == 1
    parsed = urllib.parse.urlsplit(seen[0][0])
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.path == "/api/v1/transcript"
    assert qs["video"] == ["dQw4w9WgXcQ"]
    assert qs["format"] == ["json"]
    assert qs["lang"] == ["en"]
    assert qs["start"] == ["0"]
    assert qs["end"] == ["60"]
    assert qs["max_chars"] == ["15000"]
    assert seen[0][1]["Authorization"] == "Bearer stx_test_123"
    assert seen[0][1]["Idempotency-Key"] == "py-tx-1"
    assert tx.text == "Hello world"
    assert tx.title == "Demo"


def test_anonymous_trial_omits_authorization_header(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SUBTEXT_API_KEY", raising=False)
    seen_headers: dict[str, str] = {}

    def transport(_url: str, headers: dict[str, str], _timeout: float) -> HttpResponse:
        seen_headers.update(headers)
        return HttpResponse(status=200, headers={}, body=b"[0:00] Plain text")

    client = Subtext(transport=transport)
    out = client.transcript_text("dQw4w9WgXcQ", format="text", timestamps=True)
    assert out == "[0:00] Plain text"
    assert "Authorization" not in seen_headers


def test_languages_comments_comments_text_and_account():
    paths: list[str] = []

    def transport(url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        parsed = urllib.parse.urlsplit(url)
        paths.append(parsed.path)
        if parsed.path == "/api/v1/languages":
            return _json_resp(
                {
                    "video_id": "dQw4w9WgXcQ",
                    "title": "Demo",
                    "author": "Channel",
                    "author_url": "",
                    "default_language": "en",
                    "languages": [
                        {
                            "code": "en",
                            "name": "English",
                            "auto_generated": False,
                            "translatable": True,
                        }
                    ],
                    "translation_languages": [{"code": "es", "name": "Spanish"}],
                }
            )
        if parsed.path == "/api/v1/comments" and "format=json" in parsed.query:
            return _json_resp(
                {
                    "video_id": "dQw4w9WgXcQ",
                    "url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Demo",
                    "author": "Channel",
                    "author_url": "",
                    "sort": "top",
                    "parent_id": None,
                    "total_count_approx": 100,
                    "thread_count": 1,
                    "comment_count": 1,
                    "has_more": False,
                    "next_cursor": None,
                    "threads": [
                        {
                            "comment_id": "c1",
                            "parent_id": None,
                            "is_reply": False,
                            "author": "@alice",
                            "author_id": "u1",
                            "author_url": "",
                            "author_is_creator": False,
                            "author_is_verified": False,
                            "author_is_member": False,
                            "text": "Great point",
                            "published_time": "1 day ago",
                            "like_count": 42,
                            "like_count_text": "42",
                            "reply_count": 0,
                            "is_pinned": False,
                            "is_hearted": False,
                            "url": "",
                            "replies": [],
                            "has_more_replies": False,
                            "replies_cursor": None,
                        }
                    ],
                    "truncated": False,
                }
            )
        if parsed.path == "/api/v1/comments":
            return HttpResponse(status=200, headers={}, body=b"# Comments")
        return _json_resp(
            {
                "credits_remaining": 25,
                "plan": "free",
                "rate_limit_per_minute": 60,
                "key_credit_limit": None,
                "key_credits_spent": None,
            }
        )

    with Subtext("stx_key", transport=transport) as client:
        langs = client.languages("dQw4w9WgXcQ")
        assert langs.default_language == "en"
        assert langs.languages[0].code == "en"

        page = client.comments("dQw4w9WgXcQ", limit=25, include_replies=True, search="point")
        assert page.threads[0].like_count == 42

        md = client.comments_text("dQw4w9WgXcQ", format="md")
        assert md == "# Comments"

        acc = client.account()
        assert acc.credits_remaining == 25

    assert paths == ["/api/v1/languages", "/api/v1/comments", "/api/v1/comments", "/api/v1/account"]


def test_iter_comments_respects_max_pages():
    calls = 0

    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return _json_resp(
            {
                "video_id": "dQw4w9WgXcQ",
                "url": "",
                "title": "",
                "author": "",
                "author_url": "",
                "sort": "top",
                "parent_id": None,
                "total_count_approx": None,
                "thread_count": 0,
                "comment_count": 0,
                "has_more": True,
                "next_cursor": f"stxc_{calls}",
                "threads": [],
                "truncated": False,
            }
        )

    client = Subtext("stx_key", transport=transport)
    pages = list(client.iter_comments("dQw4w9WgXcQ", max_pages=2))
    assert len(pages) == 2
    assert calls == 2


def test_retry_on_503_and_typed_404_error():
    attempts = 0
    sleeps: list[float] = []

    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return _json_resp(
                {"error": {"code": "busy", "message": "Busy", "retryable": True}},
                status=503,
                headers={"retry-after": "1"},
            )
        return _json_resp(
            {
                "error": {
                    "code": "language_not_available",
                    "message": "No German captions.",
                    "retryable": False,
                    "request_id": "req_404",
                    "available_languages": [{"code": "en", "name": "English"}],
                }
            },
            status=404,
        )

    client = Subtext("stx_key", max_retries=2, transport=transport, sleep_fn=sleeps.append)
    with pytest.raises(SubtextError) as exc_info:
        client.transcript("dQw4w9WgXcQ", lang="de")

    err = exc_info.value
    assert err.code == "language_not_available"
    assert err.status == 404
    assert err.retryable is False
    assert err.request_id == "req_404"
    assert err.available_languages == ["en"]
    assert attempts == 2
    assert sleeps == [1.0]


def test_validation_rejects_invalid_params_before_network():
    called = False

    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        nonlocal called
        called = True
        return _json_resp({})

    client = Subtext("stx_key", transport=transport)
    with pytest.raises(SubtextError):
        client.transcript("dQw4w9WgXcQ", start=100, end=50)
    with pytest.raises(SubtextError):
        client.transcript("dQw4w9WgXcQ", max_chars=50)
    with pytest.raises(SubtextError):
        client.transcript("dQw4w9WgXcQ", idempotency_key="bad key!")
    with pytest.raises(SubtextError):
        client.comments("dQw4w9WgXcQ", limit=101)
    with pytest.raises(SubtextError):
        client.transcript_text("dQw4w9WgXcQ", format="json")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        client.comments_text("dQw4w9WgXcQ", format="txt")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        client.comments("dQw4w9WgXcQ", sort="recent")  # type: ignore[arg-type]
    with pytest.raises(SubtextError):
        Subtext("stx_key", base_url="ftp://example.com")
    with pytest.raises(SubtextError):
        Subtext("stx_key", timeout=0)
    with pytest.raises(SubtextError):
        Subtext("stx_key", max_retries=-1)
    assert called is False


def test_base_url_normalization_whitespace_cleanup_and_omitted_fields():
    seen_urls: list[str] = []

    def transport(url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        seen_urls.append(url)
        parsed = urllib.parse.urlsplit(url)
        if parsed.path == "/api/v1/transcript":
            return _json_resp(
                {
                    "video_id": "dQw4w9WgXcQ",
                    "segments": [
                        {"start": 0.0, "duration": 1.0, "text": "  Hello\n there  "},
                        {"start": 1.0, "duration": 1.0, "text": "   "},
                        {"start": 2.0, "duration": 1.0, "text": "world\t!"},
                    ],
                }
            )
        return _json_resp({"video_id": "dQw4w9WgXcQ", "threads": []})

    client = Subtext("stx_key", base_url="https://subtextapi.com/api/v1/", transport=transport)
    tx = client.transcript("dQw4w9WgXcQ")
    assert tx.truncated is False
    assert tx.text == "Hello there world !"

    page = client.comments("dQw4w9WgXcQ")
    assert page.truncated is False
    assert page.partial is False
    assert all("/api/v1/api/v1" not in u for u in seen_urls)


def test_network_retry_malformed_json_and_error_headers():
    attempts = 0
    sleeps: list[float] = []

    def flaky_transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise urllib.error.URLError("temporary dns failure")
        return _json_resp({"credits_remaining": 15, "plan": "free", "rate_limit_per_minute": 60})

    client = Subtext("stx_key", max_retries=1, transport=flaky_transport, sleep_fn=sleeps.append)
    assert client.account().credits_remaining == 15
    assert attempts == 2
    assert sleeps == [1.0]

    def timeout_transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        raise TimeoutError("timed out")

    with pytest.raises(SubtextError) as timeout_exc:
        Subtext("stx_key", max_retries=0, transport=timeout_transport).account()
    assert timeout_exc.value.code == "timeout"
    assert timeout_exc.value.status == 504
    assert timeout_exc.value.retryable is True

    def bad_json_transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        return HttpResponse(status=200, headers={"x-request-id": "req_bad"}, body=b"not-json")

    with pytest.raises(SubtextError) as bad_json_exc:
        Subtext("stx_key", max_retries=0, transport=bad_json_transport).account()
    assert bad_json_exc.value.code == "invalid_response"
    assert bad_json_exc.value.request_id == "req_bad"

    def header_err_transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        return _json_resp(
            {
                "error": {
                    "code": "insufficient_credits",
                    "message": "Out of credits",
                    "retryable": False,
                    "topup_url": "https://subtextapi.com/pricing",
                    "trial_exhausted": False,
                }
            },
            status=402,
            headers={"x-request-id": "req_hdr", "x-credits-remaining": "0"},
        )

    with pytest.raises(SubtextError) as err_exc:
        Subtext("stx_key", max_retries=0, transport=header_err_transport).transcript("dQw4w9WgXcQ")
    assert err_exc.value.request_id == "req_hdr"
    assert err_exc.value.credits_remaining == 0
    assert err_exc.value.topup_url == "https://subtextapi.com/pricing"
    assert err_exc.value.trial_exhausted is False


def test_async_client_works_end_to_end():
    attempts = 0
    sleeps: list[float] = []

    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return _json_resp(
                {"error": {"code": "busy", "message": "Busy", "retryable": True}},
                status=503,
                headers={"retry-after": "2"},
            )
        return _json_resp(
            {
                "credits_remaining": 25,
                "plan": "free",
                "rate_limit_per_minute": 60,
                "key_credit_limit": None,
                "key_credits_spent": None,
            }
        )

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def run() -> int:
        async with AsyncSubtext(
            "stx_async", max_retries=2, transport=transport, sleep_fn=fake_sleep
        ) as client:
            acc = await client.account()
            return acc.credits_remaining

    assert asyncio.run(run()) == 25
    assert attempts == 2
    assert sleeps == [2.0]


def test_async_retry_sleep_is_cancellable():
    def transport(_url: str, _headers: dict[str, str], _timeout: float) -> HttpResponse:
        return _json_resp(
            {"error": {"code": "busy", "message": "Busy", "retryable": True}},
            status=503,
            headers={"retry-after": "30"},
        )

    async def run() -> None:
        async with AsyncSubtext("stx_async", max_retries=2, transport=transport) as client:
            task = asyncio.create_task(client.account())
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
