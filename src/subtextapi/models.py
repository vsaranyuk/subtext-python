"""Typed data models for the Subtext API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Segment:
    start: float
    duration: float
    text: str


@dataclass(frozen=True)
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
                start=float(s.get("start", 0.0)),
                duration=float(s.get("duration", 0.0)),
                text=str(s.get("text", "")),
            )
            for s in raw_segments
        ]
        return cls(
            video_id=str(data.get("video_id", "")),
            url=str(data.get("url", "")),
            title=str(data.get("title", "")),
            author=str(data.get("author", "")),
            author_url=str(data.get("author_url", "")),
            language=str(data.get("language", "")),
            language_name=str(data.get("language_name", "")),
            source_language=str(data.get("source_language", "")),
            translated=bool(data.get("translated", False)),
            auto_generated=bool(data.get("auto_generated", False)),
            duration=float(data.get("duration", 0.0)),
            segments=segments,
            truncated=bool(data.get("truncated", False)),
        )


@dataclass(frozen=True)
class Track:
    code: str
    name: str
    auto_generated: bool
    translatable: bool


@dataclass(frozen=True)
class TranslationLanguage:
    code: str
    name: str


@dataclass(frozen=True)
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
        tracks = [
            Track(
                code=str(t.get("code", "")),
                name=str(t.get("name", "")),
                auto_generated=bool(t.get("auto_generated", False)),
                translatable=bool(t.get("translatable", False)),
            )
            for t in (data.get("languages") or [])
        ]
        tl_langs = [
            TranslationLanguage(code=str(t.get("code", "")), name=str(t.get("name", "")))
            for t in (data.get("translation_languages") or [])
        ]
        return cls(
            video_id=str(data.get("video_id", "")),
            title=str(data.get("title", "")),
            author=str(data.get("author", "")),
            author_url=str(data.get("author_url", "")),
            default_language=str(data.get("default_language", "")),
            languages=tracks,
            translation_languages=tl_langs,
        )


@dataclass(frozen=True)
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
            comment_id=str(data.get("comment_id", "")),
            parent_id=data.get("parent_id"),
            is_reply=bool(data.get("is_reply", False)),
            author=str(data.get("author", "")),
            author_id=str(data.get("author_id", "")),
            author_url=str(data.get("author_url", "")),
            author_is_creator=bool(data.get("author_is_creator", False)),
            author_is_verified=bool(data.get("author_is_verified", False)),
            author_is_member=bool(data.get("author_is_member", False)),
            text=str(data.get("text", "")),
            published_time=str(data.get("published_time", "")),
            like_count=int(data.get("like_count", 0)),
            like_count_text=str(data.get("like_count_text", "")),
            reply_count=int(data.get("reply_count", 0)),
            is_pinned=bool(data.get("is_pinned", False)),
            is_hearted=bool(data.get("is_hearted", False)),
            url=str(data.get("url", "")),
        )


@dataclass(frozen=True)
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
            replies_cursor=data.get("replies_cursor"),
        )


@dataclass(frozen=True)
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
        total = data.get("total_count_approx")
        return cls(
            video_id=str(data.get("video_id", "")),
            url=str(data.get("url", "")),
            title=str(data.get("title", "")),
            author=str(data.get("author", "")),
            author_url=str(data.get("author_url", "")),
            sort=str(data.get("sort", "top")),
            parent_id=data.get("parent_id"),
            total_count_approx=int(total) if total is not None else None,
            thread_count=int(data.get("thread_count", len(threads))),
            comment_count=int(data.get("comment_count", len(threads))),
            has_more=bool(data.get("has_more", False)),
            next_cursor=data.get("next_cursor"),
            threads=threads,
            truncated=bool(data.get("truncated", False)),
            partial=bool(data.get("partial", False)),
        )


@dataclass(frozen=True)
class Account:
    credits_remaining: int
    plan: str
    rate_limit_per_minute: int
    key_credit_limit: int | None = None
    key_credits_spent: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Account:
        limit = data.get("key_credit_limit")
        spent = data.get("key_credits_spent")
        return cls(
            credits_remaining=int(data.get("credits_remaining", 0)),
            plan=str(data.get("plan", "")),
            rate_limit_per_minute=int(data.get("rate_limit_per_minute", 0)),
            key_credit_limit=int(limit) if limit is not None else None,
            key_credits_spent=int(spent) if spent is not None else None,
        )
