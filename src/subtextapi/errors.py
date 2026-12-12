"""Structured exceptions raised by the Subtext SDK."""

from __future__ import annotations

from typing import Any


class SubtextError(Exception):
    """Error returned by the Subtext API or client-side parameter validation."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: int,
        retryable: bool = False,
        request_id: str | None = None,
        docs_url: str | None = None,
        retry_after: float | None = None,
        param: str | None = None,
        credits_remaining: int | None = None,
        topup_url: str | None = None,
        trial_exhausted: bool | None = None,
        available_languages: list[str] | None = None,
        raw: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.retryable = retryable
        self.request_id = request_id
        self.docs_url = docs_url
        self.retry_after = retry_after
        self.param = param
        self.credits_remaining = credits_remaining
        self.topup_url = topup_url
        self.trial_exhausted = trial_exhausted
        self.available_languages = available_languages
        self.raw = raw

    def __repr__(self) -> str:
        return (
            f"SubtextError(code={self.code!r}, status={self.status!r}, "
            f"retryable={self.retryable!r}, message={self.message!r})"
        )
