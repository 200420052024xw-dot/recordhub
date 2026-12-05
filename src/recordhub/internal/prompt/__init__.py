"""Prompt selection and structured generation contracts."""

from recordhub.internal.prompt.models import (
    GenerationError,
    GenerationOutcome,
    GenerationRequest,
    PromptSelection,
)
from recordhub.internal.prompt.ports import PromptProvider, StructuredGenerator

__all__ = [
    "GenerationError",
    "GenerationOutcome",
    "GenerationRequest",
    "PromptProvider",
    "PromptSelection",
    "StructuredGenerator",
]
