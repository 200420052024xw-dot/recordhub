from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

from recordhub.external.llm.settings import DeepSeekSettings
from recordhub.external.errors import DeepSeekApiError, StructuredOutputError
from recordhub.external.http.transport import HttpTransport

logger = logging.getLogger(__name__)

T = TypeVar("T")
JsonValidator = Callable[[dict[str, Any]], T]


class DeepSeekClient:
    def __init__(self, settings: DeepSeekSettings, transport: HttpTransport) -> None:
        self.settings = settings
        self.transport = transport

    def complete_text(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> str:
        payload = self._complete(messages, temperature, max_tokens, None)
        return self._extract_content(payload)

    def complete_json(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        validator: JsonValidator[T] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 8192,
    ) -> dict[str, Any] | T:
        payload = self._complete(
            messages, temperature, max_tokens, {"type": "json_object"}
        )
        content = self._extract_content(payload)
        # 思维链与回答共用 max_tokens，截断原因要写明，避免空内容被误报成模型异常。
        truncation = (f" (truncated at max_tokens={max_tokens}, finish_reason=length)"
                      if self._finish_reason(payload) == "length" else "")
        if not content.strip():
            raise StructuredOutputError("DeepSeek returned empty structured output" + truncation,
                                        raw=content)
        try:
            result = json.loads(content)
        except json.JSONDecodeError as exc:
            raise StructuredOutputError("DeepSeek returned invalid JSON" + truncation,
                                        raw=content) from exc
        if not isinstance(result, (dict, list)):
            raise StructuredOutputError("Structured output root must be a JSON object or array",
                                        raw=content)
        if validator is None:
            return result
        try:
            return validator(result)
        except Exception as exc:
            detail = type(exc).__name__
            if hasattr(exc, "errors"):
                detail += ": " + json.dumps(exc.errors(include_input=False, include_context=False), default=str)
            raise StructuredOutputError(
                f"Structured output validation failed: {detail}", raw=content
            ) from exc

    def _complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        temperature: float,
        max_tokens: int,
        response_format: Mapping[str, str] | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [dict(message) for message in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if response_format:
            body["response_format"] = dict(response_format)
            # 思考模式下 max_tokens 含思维链，预算会被思维链占满导致回答为空，必须显式关闭。
            body["thinking"] = {"type": "disabled"}
        started = time.monotonic()
        try:
            response = self.transport.request(
                "POST", f"{self.settings.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.api_key}",
                         "Content-Type": "application/json; charset=utf-8"}, json_body=body)
        except Exception:
            logger.info("llm_request_finished", extra={"fields": {"model": self.settings.model,
                "status": "transport_error", "elapsed_ms": round((time.monotonic() - started) * 1000)}})
            raise
        data = response.data if isinstance(response.data, dict) else {}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        fields = {"model": self.settings.model,
                  "status_code": response.status_code,
                  "elapsed_ms": round((time.monotonic() - started) * 1000),
                  **{key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens") if key in usage}}
        finish_reason = self._finish_reason(data)
        if finish_reason is not None:
            fields["finish_reason"] = finish_reason
        logger.info("llm_request_finished", extra={"fields": fields})
        if not 200 <= response.status_code < 300 or "error" in data:
            error = data.get("error", {}) if isinstance(data, dict) else {}
            raise DeepSeekApiError(
                str(error.get("message") or "DeepSeek API request failed"),
                status_code=response.status_code,
                code=error.get("code"),
                details=data,
            )
        return data

    @staticmethod
    def _finish_reason(payload: Mapping[str, Any]) -> str | None:
        try:
            reason = payload["choices"][0]["finish_reason"]
        except (KeyError, IndexError, TypeError):
            return None
        return reason if isinstance(reason, str) else None

    @staticmethod
    def _extract_content(payload: Mapping[str, Any]) -> str:
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise DeepSeekApiError("DeepSeek response did not contain message content") from exc
        if not isinstance(content, str):
            raise DeepSeekApiError("DeepSeek message content was not text")
        return content
