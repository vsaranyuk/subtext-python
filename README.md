# subtextapi (Python SDK)

Zero-dependency Python SDK (sync and async) for the [Subtext](https://subtextapi.com) YouTube Transcript, Comments, Discovery, and Async Batch API. Uses Python's standard library (`http.client` with persistent HTTP/1.1 Keep-Alive connection pooling and transparent `gzip`/`deflate` compression, falling back to `urllib.request` when system or environment proxies are configured), requires Python 3.10+, and ships PEP 561 type annotations (`py.typed`). Reuse a `Subtext` / `AsyncSubtext` instance (or use `with Subtext() as client:` / `client.close()` / `await client.aclose()`) to pool TLS connections across calls.

## Install

```bash
pip install subtextapi
```

## Quick start

Create a free API key (50 starter credits on browser sign-up, or 25 via headless `POST /api/v1/signup`; no credit card) at [subtextapi.com/account](https://subtextapi.com/account) and set `SUBTEXT_API_KEY`. `Subtext()` reads `SUBTEXT_API_KEY` from the environment when `api_key` is omitted.

If you omit the key, `transcript()`, `transcript_text()`, `video()`, page 1 of `search()`, and page 1 of top-level `comments()` / `comments_text()` (without `include_replies` or `cursor`) use the anonymous daily trial (2 calls/day per network). All other methods require an API key.

```python
from subtextapi import Subtext, SubtextError

client = Subtext()  # reads SUBTEXT_API_KEY from the environment

# 1. Fetch structured JSON transcript (1 credit; 24h free Idempotency-Key retries)
tx = client.transcript(
    "https://youtu.be/dQw4w9WgXcQ",
    lang="en",
    max_chars=30_000,
    idempotency_key="yt-dQw4w9WgXcQ-en-json",
)
print(tx.title, tx.text)

# 2. Fetch Markdown for an LLM prompt (1 credit)
markdown = client.transcript_text("dQw4w9WgXcQ", format="md", start=0, end=600)

# 3. Check available caption languages (0 credits, requires API key)
langs = client.languages("dQw4w9WgXcQ")
print(langs.default_language, [t.code for t in langs.languages])

# 4. Fetch top viewer comments (1 credit, or 2 with include_replies=True)
page = client.comments("dQw4w9WgXcQ", sort="top", limit=50, include_replies=True)
for thread in page.threads[:5]:
    print(thread.author, thread.like_count, thread.text)

# 5. Video metadata, search, playlists, and channels
meta = client.video("dQw4w9WgXcQ")
results = client.search("neural networks", type="video", sort="relevance")
latest = client.channel_latest("@3blue1brown")  # 0 credits (RSS)

# 6. Async batch transcripts (up to 50 videos, or a playlist / channel)
created = client.batch_transcripts(
    videos=["dQw4w9WgXcQ", "arj7oStGLkU"],
    format="md",
    idempotency_key="batch-2026-12-25-run-1",  # unique per logical batch; reuse only when retrying
)
done = client.wait_for_job(created.job_id)
for item in done.results:
    print(item.video_id, item.status, item.charged)

# 7. Check remaining balance (0 credits, requires API key)
print(client.account().credits_remaining)
```

## Async client

```python
import asyncio
from subtextapi import AsyncSubtext

async def main() -> None:
    async with AsyncSubtext() as client:
        tx = await client.transcript("dQw4w9WgXcQ", lang="en")
        print(tx.title, len(tx.segments))

        created = await client.batch_transcripts(playlist="PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi", limit=10)
        done = await client.wait_for_job(created.job_id)
        print(done.status, done.completed_items, done.credits_charged)

asyncio.run(main())
```

## Methods

Every sync method on `Subtext` has an async twin on `AsyncSubtext` (with `aiter_*` async iterators).

| Method | Endpoint | Credits | Returns |
| --- | --- | --- | --- |
| `transcript(video, ...)` | `GET /api/v1/transcript?format=json` | 1 | `Transcript` (`title`, `segments`, `.text`, `truncated`) |
| `transcript_text(video, ...)` | `GET /api/v1/transcript` | 1 | `str` (`md`, `text` with optional `timestamps`, `srt`, `vtt`) |
| `languages(video)` | `GET /api/v1/languages` | 0 | `Languages` (`default_language`, `languages`, `translation_languages`) |
| `comments(video, ...)` | `GET /api/v1/comments?format=json` | 1 (2 w/ replies) | `CommentsPage` (`threads`, `next_cursor`, `has_more`, `truncated`, `partial`) |
| `comments_text(video, ...)` | `GET /api/v1/comments` | 1 (2 w/ replies) | `str` (`md`, `text`, `csv`) |
| `iter_comments(video, ...)` | `GET /api/v1/comments` | 1/page (2 w/ replies) | Iterator (`aiter_comments`) with `max_pages` cap (default `5`) |
| `video(video, ...)` | `GET /api/v1/video` | 1 | `VideoMetadata` (`title`, `description`, `chapters`, `views`, `tags`, `available_languages`) |
| `playlist(playlist, ...)` | `GET /api/v1/playlist` | 1/page | `PlaylistPage` (`items`, `has_more`, `next_cursor`; pass `playlist` or `cursor`) |
| `iter_playlist(playlist, ...)` | `GET /api/v1/playlist` | 1/page | Iterator (`aiter_playlist`) with `max_pages` cap (default `5`) |
| `channel_videos(channel, ...)` | `GET /api/v1/channel/videos` | 1/page | `ChannelVideosPage` (`items`, `tab`, `has_more`, `next_cursor`) |
| `iter_channel_videos(channel, ...)` | `GET /api/v1/channel/videos` | 1/page | Iterator (`aiter_channel_videos`) with `max_pages` cap (default `5`) |
| `resolve_channel(channel)` | `GET /api/v1/channel/resolve` | 0 | `ChannelResolution` (`channel_id`, `handle`, `rss_url`) |
| `channel_latest(channel)` | `GET /api/v1/channel/latest` | 0 | `ChannelLatest` (`source`, latest ~15 `items` from Atom RSS) |
| `search(query, ...)` | `GET /api/v1/search` | 1/page | `SearchPage` (`items` of video/channel/playlist, `has_more`, `next_cursor`) |
| `iter_search(query, ...)` | `GET /api/v1/search` | 1/page | Iterator (`aiter_search`) with `max_pages` cap (default `5`) |
| `batch_transcripts(...)` | `POST /api/v1/transcript/batch` | 1/succeeded item | `BatchJobCreated` (`job_id`, `status`, `poll_url`, `expires_at`) |
| `job(job_id, ...)` | `GET /api/v1/jobs/{job_id}` | 0 | `BatchJob` (`status`, `completed_items`, `failed_items`, `results`, `.is_done`) |
| `wait_for_job(job_id, ...)` | `GET /api/v1/jobs/{job_id}` | 0 | Polls `job()` until `completed` or `failed` (`poll_interval`, `timeout`) |
| `account()` | `GET /api/v1/account` | 0 | `Account` (`credits_remaining`, `plan`, `rate_limit_per_minute`) |

## Error handling and retries

By default, the client retries retryable `429`, `500`, `502`, `503`, and `504` responses (plus transient network errors) on `GET` calls up to 2 times (`max_retries=2`), honoring `Retry-After` (capped at 30 seconds). On `POST /api/v1/transcript/batch` without an `idempotency_key`, only explicit pre-commit API rejections (`429 rate_limited`, `503 busy`) are retried — generic proxy `503`, `500`/`502`/`504`, and network drops do not retry unless `idempotency_key` is provided (preventing duplicate batch jobs). Pass `idempotency_key` on transcripts, comments, discovery, or batch calls for guaranteed zero double-charging. Pass `max_retries=0` to disable retries.

Custom `transport` callables for testing accept `(url, headers, timeout)` for `GET` calls; to intercept `POST` calls such as `batch_transcripts()`, also accept keyword arguments `method: str = "GET"` and `body: bytes | None = None` (or `**kwargs`).

Refused calls (`no_captions`, `language_not_available`, `comments_disabled`, `video_unavailable`) cost 0 credits and raise `SubtextError`:

```python
try:
    client.transcript("dQw4w9WgXcQ", lang="de")
except SubtextError as exc:
    if exc.code == "language_not_available":
        print("Available:", exc.available_languages)
```

## Migrating from `youtube-transcript-api`

```python
# Before (youtube-transcript-api: often hits IpBlocked or RequestBlocked from cloud IPs)
from youtube_transcript_api import YouTubeTranscriptApi
transcript = YouTubeTranscriptApi().fetch("dQw4w9WgXcQ", languages=["en"])

# After (subtextapi)
from subtextapi import Subtext
tx = Subtext().transcript("dQw4w9WgXcQ", lang="en", idempotency_key="yt-dQw4w9WgXcQ-en")
```

## Links

- [Fix `youtube-transcript-api` `RequestBlocked` / `IpBlocked`](https://subtextapi.com/youtube-transcript-api-python-blocked)
- [API docs](https://subtextapi.com/api) ([Markdown](https://subtextapi.com/api.md) / [OpenAPI 3.1](https://subtextapi.com/api/openapi.json))
- [JavaScript / TypeScript SDK (`subtextapi`)](https://github.com/vsaranyuk/subtext-js)
- [Hosted MCP Server & Agent Skill](https://subtextapi.com/youtube-mcp-server)
- [n8n Community Node (`n8n-nodes-subtext`)](https://github.com/vsaranyuk/n8n-nodes-subtext)

## License

[MIT](LICENSE)
