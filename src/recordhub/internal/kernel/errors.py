from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Stable business failure independent of HTTP, CLI or storage."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


class ValidationError(DomainError):
    def __init__(self, message: str, *, code: str = "validation_error") -> None:
        super().__init__(code, message)


class NotFoundError(DomainError):
    def __init__(self, message: str, *, code: str = "not_found") -> None:
        super().__init__(code, message)

