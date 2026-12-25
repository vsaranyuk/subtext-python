"""Typed data models for the Subtext API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ChannelTab = Literal["videos", "shorts", "streams"]
SearchType = Literal["video", "channel", "playlist"]
SearchSort = Literal["relevance", "views", "date"]
UploadDateFilter = Literal["all", "hour", "today", "week", "month", "year"]
DurationFilter = Literal["all", "short", "medium", "long"]
BatchFormat = Literal["json", "text", "md", "srt", "vtt"]


def _str(value: Any, default: str = "") -> str:
    return default if value is None else str(value)


def _int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    return int(value)


def _float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    return float(value)


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    return int(value)


def _opt_str(value: Any) -> str | None:
    return str(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class Segment:
    start: float
    duration: float
    text: str


@dataclass(frozen=True, slots=True)
class Transcript:
    video_id: str
    url: str
    title: str
    author: str
    author_url: str
    language: str
    language_name: str
    source_language: str
    translated: bool
    auto_generated: bool
    duration: float
    segments: list[Segment] = field(default_factory=list)
    truncated: bool = False

    @property
    def text(self) -> str:
        """Plain text joined from all non-empty segments."""
        parts = (" ".join(seg.text.split()) for seg in self.segments if seg.text)
        return " ".join(p for p in parts if p)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Transcript:
        raw_segments = data.get("segments") or []
        segments = [
            Segment(
                start=_float(s.get("start"), 0.0),
                duration=_float(s.get("duration"), 0.0),
                text=_str(s.get("text")),
            )
            for s in raw_segments
        ]
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            language=_str(data.get("language")),
            language_name=_str(data.get("language_name")),
            source_language=_str(data.get("source_language")),
            translated=bool(data.get("translated", False)),
            auto_generated=bool(data.get("auto_generated", False)),
            duration=_float(data.get("duration"), 0.0),
            segments=segments,
            truncated=bool(data.get("truncated", False)),
        )


@dataclass(frozen=True, slots=True)
class Track:
    code: str
    name: str
    auto_generated: bool
    translatable: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Track:
        return cls(
            code=_str(data.get("code")),
            name=_str(data.get("name")),
            auto_generated=bool(data.get("auto_generated", False)),
            translatable=bool(data.get("translatable", False)),
        )


@dataclass(frozen=True, slots=True)
class TranslationLanguage:
    code: str
    name: str


@dataclass(frozen=True, slots=True)
class Languages:
    video_id: str
    title: str
    author: str
    author_url: str
    default_language: str
    languages: list[Track] = field(default_factory=list)
    translation_languages: list[TranslationLanguage] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Languages:
        tracks = [Track.from_dict(t) for t in (data.get("languages") or [])]
        tl_langs = [
            TranslationLanguage(code=_str(t.get("code")), name=_str(t.get("name")))
            for t in (data.get("translation_languages") or [])
        ]
        return cls(
            video_id=_str(data.get("video_id")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            default_language=_str(data.get("default_language")),
            languages=tracks,
            translation_languages=tl_langs,
        )


@dataclass(frozen=True, slots=True)
class CommentItem:
    comment_id: str
    parent_id: str | None
    is_reply: bool
    author: str
    author_id: str
    author_url: str
    author_is_creator: bool
    author_is_verified: bool
    author_is_member: bool
    text: str
    published_time: str
    like_count: int
    like_count_text: str
    reply_count: int
    is_pinned: bool
    is_hearted: bool
    url: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommentItem:
        return cls(
            comment_id=_str(data.get("comment_id")),
            parent_id=_opt_str(data.get("parent_id")),
            is_reply=bool(data.get("is_reply", False)),
            author=_str(data.get("author")),
            author_id=_str(data.get("author_id")),
            author_url=_str(data.get("author_url")),
            author_is_creator=bool(data.get("author_is_creator", False)),
            author_is_verified=bool(data.get("author_is_verified", False)),
            author_is_member=bool(data.get("author_is_member", False)),
            text=_str(data.get("text")),
            published_time=_str(data.get("published_time")),
            like_count=_int(data.get("like_count"), 0),
            like_count_text=_str(data.get("like_count_text")),
            reply_count=_int(data.get("reply_count"), 0),
            is_pinned=bool(data.get("is_pinned", False)),
            is_hearted=bool(data.get("is_hearted", False)),
            url=_str(data.get("url")),
        )


@dataclass(frozen=True, slots=True)
class CommentThread(CommentItem):
    replies: list[CommentItem] = field(default_factory=list)
    has_more_replies: bool = False
    replies_cursor: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommentThread:
        base = CommentItem.from_dict(data)
        replies = [CommentItem.from_dict(r) for r in (data.get("replies") or [])]
        return cls(
            comment_id=base.comment_id,
            parent_id=base.parent_id,
            is_reply=base.is_reply,
            author=base.author,
            author_id=base.author_id,
            author_url=base.author_url,
            author_is_creator=base.author_is_creator,
            author_is_verified=base.author_is_verified,
            author_is_member=base.author_is_member,
            text=base.text,
            published_time=base.published_time,
            like_count=base.like_count,
            like_count_text=base.like_count_text,
            reply_count=base.reply_count,
            is_pinned=base.is_pinned,
            is_hearted=base.is_hearted,
            url=base.url,
            replies=replies,
            has_more_replies=bool(data.get("has_more_replies", False)),
            replies_cursor=_opt_str(data.get("replies_cursor")),
        )


@dataclass(frozen=True, slots=True)
class CommentsPage:
    video_id: str
    url: str
    title: str
    author: str
    author_url: str
    sort: str
    parent_id: str | None
    total_count_approx: int | None
    thread_count: int
    comment_count: int
    has_more: bool
    next_cursor: str | None
    threads: list[CommentThread] = field(default_factory=list)
    truncated: bool = False
    partial: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommentsPage:
        threads = [CommentThread.from_dict(t) for t in (data.get("threads") or [])]
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            sort=_str(data.get("sort"), "top"),
            parent_id=_opt_str(data.get("parent_id")),
            total_count_approx=_opt_int(data.get("total_count_approx")),
            thread_count=_int(data.get("thread_count"), len(threads)),
            comment_count=_int(data.get("comment_count"), len(threads)),
            has_more=bool(data.get("has_more", False)),
            next_cursor=_opt_str(data.get("next_cursor")),
            threads=threads,
            truncated=bool(data.get("truncated", False)),
            partial=bool(data.get("partial", False)),
        )


@dataclass(frozen=True, slots=True)
class Account:
    credits_remaining: int
    plan: str
    rate_limit_per_minute: int
    key_credit_limit: int | None = None
    key_credits_spent: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Account:
        return cls(
            credits_remaining=_int(data.get("credits_remaining"), 0),
            plan=_str(data.get("plan")),
            rate_limit_per_minute=_int(data.get("rate_limit_per_minute"), 0),
            key_credit_limit=_opt_int(data.get("key_credit_limit")),
            key_credits_spent=_opt_int(data.get("key_credits_spent")),
        )


# Discovery & video metadata models ------------------------------------------------


@dataclass(frozen=True, slots=True)
class Chapter:
    title: str
    start: int
    time_text: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Chapter:
        return cls(
            title=_str(data.get("title")),
            start=_int(data.get("start"), 0),
            time_text=_str(data.get("time_text")),
        )


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    video_id: str
    url: str
    title: str
    description: str
    author: str
    author_id: str
    author_url: str
    duration: int
    views: int | None
    likes: int | None
    published_at: str
    tags: list[str] = field(default_factory=list)
    chapters: list[Chapter] = field(default_factory=list)
    thumbnail_url: str = ""
    is_live: bool = False
    default_language: str = ""
    available_languages: list[Track] = field(default_factory=list)
    credits_remaining: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VideoMetadata:
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            description=_str(data.get("description")),
            author=_str(data.get("author")),
            author_id=_str(data.get("author_id")),
            author_url=_str(data.get("author_url")),
            duration=_int(data.get("duration"), 0),
            views=_opt_int(data.get("views")),
            likes=_opt_int(data.get("likes")),
            published_at=_str(data.get("published_at")),
            tags=[_str(t) for t in (data.get("tags") or []) if t is not None],
            chapters=[Chapter.from_dict(c) for c in (data.get("chapters") or [])],
            thumbnail_url=_str(data.get("thumbnail_url")),
            is_live=bool(data.get("is_live", False)),
            default_language=_str(data.get("default_language")),
            available_languages=[
                Track.from_dict(t) for t in (data.get("available_languages") or [])
            ],
            credits_remaining=_opt_int(data.get("credits_remaining")),
        )


@dataclass(frozen=True, slots=True)
class PlaylistItem:
    video_id: str
    url: str
    title: str
    author: str
    author_url: str
    duration: int
    duration_text: str
    thumbnail_url: str
    index: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlaylistItem:
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            duration=_int(data.get("duration"), 0),
            duration_text=_str(data.get("duration_text")),
            thumbnail_url=_str(data.get("thumbnail_url")),
            index=_int(data.get("index"), 0),
        )


@dataclass(frozen=True, slots=True)
class PlaylistPage:
    playlist_id: str
    title: str
    author: str
    author_url: str
    video_count: int | None
    items: list[PlaylistItem] = field(default_factory=list)
    has_more: bool = False
    next_cursor: str | None = None
    credits_remaining: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlaylistPage:
        return cls(
            playlist_id=_str(data.get("playlist_id")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            video_count=_opt_int(data.get("video_count")),
            items=[PlaylistItem.from_dict(i) for i in (data.get("items") or [])],
            has_more=bool(data.get("has_more", False)),
            next_cursor=_opt_str(data.get("next_cursor")),
            credits_remaining=_opt_int(data.get("credits_remaining")),
        )


@dataclass(frozen=True, slots=True)
class ChannelVideoItem:
    video_id: str
    url: str
    title: str
    author: str
    duration: int
    duration_text: str
    published_text: str
    view_count_text: str
    thumbnail_url: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelVideoItem:
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            duration=_int(data.get("duration"), 0),
            duration_text=_str(data.get("duration_text")),
            published_text=_str(data.get("published_text")),
            view_count_text=_str(data.get("view_count_text")),
            thumbnail_url=_str(data.get("thumbnail_url")),
        )


@dataclass(frozen=True, slots=True)
class ChannelVideosPage:
    channel_id: str
    channel_title: str
    handle: str
    channel_url: str
    tab: str
    items: list[ChannelVideoItem] = field(default_factory=list)
    has_more: bool = False
    next_cursor: str | None = None
    credits_remaining: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelVideosPage:
        return cls(
            channel_id=_str(data.get("channel_id")),
            channel_title=_str(data.get("channel_title")),
            handle=_str(data.get("handle")),
            channel_url=_str(data.get("channel_url")),
            tab=_str(data.get("tab"), "videos"),
            items=[ChannelVideoItem.from_dict(i) for i in (data.get("items") or [])],
            has_more=bool(data.get("has_more", False)),
            next_cursor=_opt_str(data.get("next_cursor")),
            credits_remaining=_opt_int(data.get("credits_remaining")),
        )


@dataclass(frozen=True, slots=True)
class ChannelResolution:
    channel_id: str
    handle: str
    title: str
    channel_url: str
    rss_url: str
    resolved_from: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelResolution:
        return cls(
            channel_id=_str(data.get("channel_id")),
            handle=_str(data.get("handle")),
            title=_str(data.get("title")),
            channel_url=_str(data.get("channel_url")),
            rss_url=_str(data.get("rss_url")),
            resolved_from=_str(data.get("resolved_from")),
        )


@dataclass(frozen=True, slots=True)
class RssVideoItem:
    video_id: str
    url: str
    title: str
    author: str
    published_at: str
    updated_at: str
    description: str
    views: int | None
    thumbnail_url: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RssVideoItem:
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            published_at=_str(data.get("published_at")),
            updated_at=_str(data.get("updated_at")),
            description=_str(data.get("description")),
            views=_opt_int(data.get("views")),
            thumbnail_url=_str(data.get("thumbnail_url")),
        )


@dataclass(frozen=True, slots=True)
class ChannelLatest:
    channel_id: str
    channel_title: str
    channel_url: str
    rss_url: str
    source: str
    items: list[RssVideoItem] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelLatest:
        return cls(
            channel_id=_str(data.get("channel_id")),
            channel_title=_str(data.get("channel_title")),
            channel_url=_str(data.get("channel_url")),
            rss_url=_str(data.get("rss_url")),
            source=_str(data.get("source"), "rss"),
            items=[RssVideoItem.from_dict(i) for i in (data.get("items") or [])],
        )


@dataclass(frozen=True, slots=True)
class SearchVideoItem:
    video_id: str
    url: str
    title: str
    author: str
    author_url: str
    duration: int
    duration_text: str
    published_text: str
    view_count_text: str
    thumbnail_url: str
    kind: Literal["video"] = "video"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SearchVideoItem:
        return cls(
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            author_url=_str(data.get("author_url")),
            duration=_int(data.get("duration"), 0),
            duration_text=_str(data.get("duration_text")),
            published_text=_str(data.get("published_text")),
            view_count_text=_str(data.get("view_count_text")),
            thumbnail_url=_str(data.get("thumbnail_url")),
        )


@dataclass(frozen=True, slots=True)
class SearchChannelItem:
    channel_id: str
    channel_url: str
    title: str
    handle: str
    subscriber_text: str
    description: str
    thumbnail_url: str
    kind: Literal["channel"] = "channel"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SearchChannelItem:
        return cls(
            channel_id=_str(data.get("channel_id")),
            channel_url=_str(data.get("channel_url")),
            title=_str(data.get("title")),
            handle=_str(data.get("handle")),
            subscriber_text=_str(data.get("subscriber_text")),
            description=_str(data.get("description")),
            thumbnail_url=_str(data.get("thumbnail_url")),
        )


@dataclass(frozen=True, slots=True)
class SearchPlaylistItem:
    playlist_id: str
    playlist_url: str
    title: str
    author: str
    video_count: int | None
    thumbnail_url: str
    kind: Literal["playlist"] = "playlist"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SearchPlaylistItem:
        return cls(
            playlist_id=_str(data.get("playlist_id")),
            playlist_url=_str(data.get("playlist_url")),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            video_count=_opt_int(data.get("video_count")),
            thumbnail_url=_str(data.get("thumbnail_url")),
        )


SearchItem = SearchVideoItem | SearchChannelItem | SearchPlaylistItem


def _parse_search_item(data: dict[str, Any], default_kind: str) -> SearchItem:
    kind = _str(data.get("kind"), default_kind)
    if kind == "channel":
        return SearchChannelItem.from_dict(data)
    if kind == "playlist":
        return SearchPlaylistItem.from_dict(data)
    return SearchVideoItem.from_dict(data)


@dataclass(frozen=True, slots=True)
class SearchPage:
    query: str
    type: str
    items: list[SearchItem] = field(default_factory=list)
    has_more: bool = False
    next_cursor: str | None = None
    credits_remaining: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SearchPage:
        search_type = _str(data.get("type"), "video")
        items = [_parse_search_item(i, search_type) for i in (data.get("items") or [])]
        return cls(
            query=_str(data.get("query")),
            type=search_type,
            items=items,
            has_more=bool(data.get("has_more", False)),
            next_cursor=_opt_str(data.get("next_cursor")),
            credits_remaining=_opt_int(data.get("credits_remaining")),
        )


# Async batch transcript job models ------------------------------------------------


@dataclass(frozen=True, slots=True)
class BatchJobCreated:
    job_id: str
    status: str
    kind: str
    total_items: int
    poll_url: str
    created_at: int
    expires_at: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchJobCreated:
        return cls(
            job_id=_str(data.get("job_id")),
            status=_str(data.get("status"), "queued"),
            kind=_str(data.get("kind"), "videos"),
            total_items=_int(data.get("total_items"), 0),
            poll_url=_str(data.get("poll_url")),
            created_at=_int(data.get("created_at"), 0),
            expires_at=_int(data.get("expires_at"), 0),
        )


@dataclass(frozen=True, slots=True)
class BatchItem:
    index: int
    video_id: str
    url: str
    status: str
    title: str
    author: str
    language: str
    duration: float
    charged: int
    transcript: dict[str, Any] | str | None = None
    error_code: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchItem:
        raw_tx = data.get("transcript")
        tx: dict[str, Any] | str | None = (
            raw_tx if isinstance(raw_tx, (dict, str)) else None
        )
        return cls(
            index=_int(data.get("index"), 0),
            video_id=_str(data.get("video_id")),
            url=_str(data.get("url")),
            status=_str(data.get("status"), "pending"),
            title=_str(data.get("title")),
            author=_str(data.get("author")),
            language=_str(data.get("language")),
            duration=_float(data.get("duration"), 0.0),
            charged=_int(data.get("charged"), 0),
            transcript=tx,
            error_code=_opt_str(data.get("error_code")),
            error=_opt_str(data.get("error")),
        )


@dataclass(frozen=True, slots=True)
class BatchJob:
    job_id: str
    kind: str
    status: str
    total_items: int
    completed_items: int
    failed_items: int
    credits_charged: int
    has_webhook: bool
    created_at: int
    started_at: int | None
    finished_at: int | None
    expires_at: int
    error: str | None = None
    results: list[BatchItem] = field(default_factory=list)

    @property
    def is_done(self) -> bool:
        """Return True when the job has reached a terminal state (`completed` or `failed`)."""
        return self.status in ("completed", "failed")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchJob:
        return cls(
            job_id=_str(data.get("job_id")),
            kind=_str(data.get("kind"), "videos"),
            status=_str(data.get("status"), "queued"),
            total_items=_int(data.get("total_items"), 0),
            completed_items=_int(data.get("completed_items"), 0),
            failed_items=_int(data.get("failed_items"), 0),
            credits_charged=_int(data.get("credits_charged"), 0),
            has_webhook=bool(data.get("has_webhook", False)),
            created_at=_int(data.get("created_at"), 0),
            started_at=_opt_int(data.get("started_at")),
            finished_at=_opt_int(data.get("finished_at")),
            expires_at=_int(data.get("expires_at"), 0),
            error=_opt_str(data.get("error")),
            results=[BatchItem.from_dict(r) for r in (data.get("results") or [])],
        )
