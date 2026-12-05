from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Sequence

from recordhub.external.llm.deepseek_service import PromptService
from recordhub.external.llm.errors import LLMError, LLMValidationError
from recordhub.internal.prompt import (
    GenerationError,
    GenerationOutcome,
    GenerationRequest,
)


class DeepSeekStructuredGenerator:
    def __init__(self, service: PromptService, *, concurrency: int = 3) -> None:
        self.service = service
        self.concurrency = concurrency

    def execute(
        self,
        *,
        prompt_code: str,
        template: str,
        input_data: Any,
        output_model: type[Any],
        semantic_validator: Any = None,
        array_root: bool = False,
    ) -> Any:
        try:
            return self.service.execute(
                prompt_code=prompt_code,
                template=template,
                input_data=input_data,
                output_model=output_model,
                semantic_validator=semantic_validator,
                array_root=array_root,
            )
        except LLMValidationError as exc:
            raw = getattr(exc, "raw", None)
            cause = exc.__cause__
            while raw is None and cause is not None:
                raw = getattr(cause, "raw", None)
                cause = getattr(cause, "__cause__", None)
            raise GenerationError(
                str(exc),
                code="unparsed_output",
                retryable=False,
                details={"raw_output": raw or ""},
            ) from exc
        except LLMError as exc:
            raise GenerationError(str(exc), retryable=True) from exc

    def execute_batch(
        self,
        requests: Sequence[GenerationRequest],
    ) -> list[GenerationOutcome]:
        def run(request: GenerationRequest) -> GenerationOutcome:
            try:
                output = self.execute(
                    prompt_code=request.prompt_code,
                    template=request.template,
                    input_data=request.input_data,
                    output_model=request.output_model,
                    semantic_validator=request.semantic_validator,
                    array_root=request.array_root,
                )
                return GenerationOutcome(key=request.key, output=output)
            except GenerationError as exc:
                return GenerationOutcome(key=request.key, error=exc)

        if not requests:
            return []
        with ThreadPoolExecutor(max_workers=max(1, self.concurrency)) as pool:
            return list(pool.map(run, requests))
