from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from recordhub.internal.kernel import DomainError, StrictModel


class PromptSelection(StrictModel):
    template: str
    record_id: str | None = None
    source: Literal["TABLE", "BUILTIN"] = "TABLE"


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    key: str
    prompt_code: str
    template: str
    input_data: Any
    output_model: type[Any]
    semantic_validator: Callable[[Any], None] | None = None
    array_root: bool = False


@dataclass(frozen=True, slots=True)
class GenerationOutcome:
    key: str
    output: Any | None = None
    error: GenerationError | None = None


class GenerationError(DomainError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "generation_failed",
        retryable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, retryable=retryable, details=details)
