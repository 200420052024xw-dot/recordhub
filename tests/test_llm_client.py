from __future__ import annotations

import unittest

from recordhub.external.errors import StructuredOutputError
from recordhub.external.http.transport import HttpResponse
from recordhub.external.llm.deepseek_client import DeepSeekClient
from recordhub.external.llm.settings import DeepSeekSettings


def _payload(content: str, finish_reason: str = "stop") -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}}


class FakeTransport:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.bodies: list[dict] = []

    def request(self, method, url, *, headers=None, query=None, json_body=None):
        self.bodies.append(dict(json_body))
        return HttpResponse(200, self.payload, {})


class DeepSeekClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = DeepSeekSettings(api_key="test-key", model="deepseek-flash")
        self.messages = [{"role": "user", "content": "你好"}]

    def test_structured_call_disables_thinking(self):
        transport = FakeTransport(_payload('{"ok": 1}'))
        client = DeepSeekClient(self.settings, transport)
        self.assertEqual(client.complete_json(self.messages), {"ok": 1})
        body = transport.bodies[0]
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["max_tokens"], 8192)

    def test_text_call_keeps_legacy_body(self):
        transport = FakeTransport(_payload("你好"))
        client = DeepSeekClient(self.settings, transport)
        self.assertEqual(client.complete_text(self.messages), "你好")
        self.assertNotIn("thinking", transport.bodies[0])
        self.assertNotIn("response_format", transport.bodies[0])

    def test_empty_content_at_token_limit_names_truncation(self):
        transport = FakeTransport(_payload("", finish_reason="length"))
        client = DeepSeekClient(self.settings, transport)
        with self.assertRaises(StructuredOutputError) as ctx:
            client.complete_json(self.messages)
        message = str(ctx.exception)
        self.assertIn("empty structured output", message)
        self.assertIn("max_tokens=8192", message)
        self.assertIn("finish_reason=length", message)

    def test_truncated_json_names_truncation(self):
        transport = FakeTransport(_payload('{"items": [', finish_reason="length"))
        client = DeepSeekClient(self.settings, transport)
        with self.assertRaises(StructuredOutputError) as ctx:
            client.complete_json(self.messages)
        message = str(ctx.exception)
        self.assertIn("invalid JSON", message)
        self.assertIn("max_tokens=8192", message)

    def test_empty_content_without_truncation_keeps_original_message(self):
        transport = FakeTransport(_payload("", finish_reason="stop"))
        client = DeepSeekClient(self.settings, transport)
        with self.assertRaises(StructuredOutputError) as ctx:
            client.complete_json(self.messages)
        self.assertEqual(str(ctx.exception), "DeepSeek returned empty structured output")

    def test_missing_finish_reason_is_tolerated(self):
        payload = {"choices": [{"message": {"content": '{"ok": 1}'}}]}
        client = DeepSeekClient(self.settings, FakeTransport(payload))
        self.assertEqual(client.complete_json(self.messages), {"ok": 1})


if __name__ == "__main__":
    unittest.main()