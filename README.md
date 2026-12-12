# subtextapi (Python SDK)

Zero-dependency Python SDK (sync and async) for the [Subtext](https://subtextapi.com) YouTube Transcript and Comments API. Uses Python's standard library (`urllib.request`), requires Python 3.10+, and ships PEP 561 type annotations (`py.typed`).

## Install

```bash
pip install subtextapi
```

## Quick start

Create a free API key (25 starter credits, no credit card) at [subtextapi.com/account](https://subtextapi.com/account) and set `SUBTEXT_API_KEY`. `Subtext()` reads `SUBTEXT_API_KEY` from the environment when `api_key` is omitted.

If you omit the key, `transcript()`, `transcript_text()`, and page 1 of top-level `comments()` / `comments_text()` (without `include_replies` or `cursor`) use the anonymous daily trial (2 calls/day per network). `languages()` and `account()` require an API key.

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

# 4. Fetch top viewer comments and replies (1 credit, or 2 with include_replies=True)
page = client.comments("dQw4w9WgXcQ", sort="top", limit=50, include_replies=True)
for thread in page.threads[:5]:
    print(thread.author, thread.like_count, thread.text)

# 5. Check remaining balance (0 credits, requires API key)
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

asyncio.run(main())
```

## Methods

| Method | Endpoint | Credits | Returns |
| --- | --- | --- | --- |
| `transcript(video, ...)` | `GET /api/v1/transcript?format=json` | 1 | `Transcript` (`title`, `segments`, `.text`, `truncated`) |
| `transcript_text(video, ...)` | `GET /api/v1/transcript` | 1 | `str` (`md`, `text` with optional `timestamps`, `srt`, `vtt`) |
| `languages(video)` | `GET /api/v1/languages` | 0 | `Languages` (`default_language`, `languages`, `translation_languages`) |
| `comments(video, ...)` | `GET /api/v1/comments?format=json` | 1 (2 w/ replies) | `CommentsPage` (`threads`, `next_cursor`, `has_more`, `truncated`, `partial`) |
| `comments_text(video, ...)` | `GET /api/v1/comments` | 1 (2 w/ replies) | `str` (`md`, `text`, `csv`) |
| `iter_comments(video, ...)` | `GET /api/v1/comments` | 1/page (2 w/ replies) | Iterator (`aiter_comments` on `AsyncSubtext`) with `max_pages` cap (default `5`) |
| `account()` | `GET /api/v1/account` | 0 | `Account` (`credits_remaining`, `plan`, `rate_limit_per_minute`) |

## Error handling and retries

By default, the client retries retryable `429`, `500`, `502`, `503`, and `504` responses (plus transient network errors) up to 2 times (`max_retries=2`), honoring `Retry-After` (capped at 30 seconds). Pass `idempotency_key` on transcript or comment calls for guaranteed zero double-charging across mid-flight network drops. Pass `max_retries=0` to disable retries.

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
- [n8n Community Node (`n8n-nodes-subtext`)](https://github.com/vsaranyuk/n8n-nodes-subtext)

## License

[MIT](LICENSE)
