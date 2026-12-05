from __future__ import annotations

from typing import Any, Protocol, Sequence

from recordhub.internal.prompt.models import (
    GenerationOutcome,
    GenerationRequest,
    PromptSelection,
)


class PromptProvider(Protocol):
    def builtin(self, prompt_code: str) -> str: ...

    def resolve(self, prompt_code: str, user_id: str) -> PromptSelection | None: ...


class StructuredGenerator(Protocol):
    def execute(
        self,
        *,
        prompt_code: str,
        template: str,
        input_data: Any,
        output_model: type[Any],
        semantic_validator: Any = None,
        array_root: bool = False,
    ) -> Any: ...

    def execute_batch(
        self,
        requests: Sequence[GenerationRequest],
    ) -> list[GenerationOutcome]: ...
