from __future__ import annotations

import unittest

from recordhub.external.errors import ProviderApiError, TransportError
from recordhub.external.http.transport import HttpResponse
from recordhub.external.wecom.client import WeComAccount, WeComClient


class FakeTransport:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, str, dict | None, dict | None]] = []

    def request(self, method, url, *, headers=None, query=None, json_body=None):
        self.requests.append((method, url, json_body, query))
        return self.responses.pop(0)


def token_response(token="tok-1", expires_in=7200):
    return HttpResponse(200, {"errcode": 0, "access_token": token, "expires_in": expires_in}, {})


def send_response(errcode=0, errmsg="ok"):
    return HttpResponse(200, {"errcode": errcode, "errmsg": errmsg}, {})


def account(name: str = "default") -> WeComAccount:
    return WeComAccount(corp_id=f"corp-{name}", secret=f"secret-{name}", agent_id=100000)


class TokenTests(unittest.TestCase):
    def test_token_is_fetched_and_cached(self):
        transport = FakeTransport([token_response("tok-1"), send_response(), send_response()])
        client = WeComClient({"default": account()}, transport)
        client.send_text("zhangsan", "你好")
        client.send_text("lisi", "第二条")
        token_calls = [r for r in transport.requests if r[1].endswith("/gettoken")]
        self.assertEqual(1, len(token_calls))
        self.assertEqual(("corp-default", "secret-default"),
                         (token_calls[0][3]["corpid"], token_calls[0][3]["corpsecret"]))

    def test_expired_token_is_refreshed_once(self):
        transport = FakeTransport([token_response("old"), send_response(errcode=42001, errmsg="access_token expired"),
                                   token_response("new"), send_response()])
        client = WeComClient({"default": account()}, transport)
        result = client.send_text("zhangsan", "你好")
        self.assertEqual({"errcode": 0, "errmsg": "ok"}, result)
        sends = [r for r in transport.requests if r[1].endswith("/message/send")]
        self.assertEqual(2, len(sends))

    def test_non_retryable_error_raises_provider_error(self):
        transport = FakeTransport([token_response(), send_response(errcode=81013, errmsg="userid not found")])
        client = WeComClient({"default": account()}, transport)
        with self.assertRaises(ProviderApiError) as ctx:
            client.send_text("ghost", "你好")
        self.assertEqual("wecom", ctx.exception.provider)
        self.assertEqual(81013, ctx.exception.code)

    def test_transport_failure_raises_transport_error(self):
        class BrokenTransport:
            def request(self, *args, **kwargs):
                raise TransportError("connection refused")

        client = WeComClient({"default": account()}, BrokenTransport())
        with self.assertRaises(TransportError):
            client.send_text("zhangsan", "你好")


class SendTests(unittest.TestCase):
    def test_invalid_recipient_is_not_counted_as_delivered(self):
        transport = FakeTransport([
            token_response(), HttpResponse(200, {"errcode": 0, "invaliduser": "unknown"}, {}),
        ])
        client = WeComClient({"default": account()}, transport)
        with self.assertRaises(ProviderApiError):
            client.send_text("unknown", "测试")

    def test_send_payload_targets_agent_and_userid(self):
        transport = FakeTransport([token_response(), send_response()])
        client = WeComClient({"default": account()}, transport)
        client.send_text("zhangsan", "第一行\n第二行")
        send_calls = [r for r in transport.requests if r[1].endswith("/message/send")]
        body = send_calls[0][2]
        self.assertEqual("zhangsan", body["touser"])
        self.assertEqual("text", body["msgtype"])
        self.assertEqual(100000, body["agentid"])
        self.assertEqual({"content": "第一行\n第二行"}, body["text"])
        self.assertEqual("tok-1", send_calls[0][3]["access_token"])

    def test_unknown_account_is_rejected_without_network_call(self):
        transport = FakeTransport([])
        client = WeComClient({"default": account()}, transport)
        with self.assertRaises(KeyError):
            client.send_text("zhangsan", "你好", account="corp-b")
        self.assertEqual([], transport.requests)

    def test_account_routes_to_its_own_credentials(self):
        transport = FakeTransport([
            token_response("tok-a"), send_response(),
            token_response("tok-b"), send_response(),
        ])
        client = WeComClient({"corp-a": account("a"), "corp-b": account("b")}, transport)
        client.send_text("u1", "一", account="corp-a")
        client.send_text("u2", "二", account="corp-b")
        token_calls = [r for r in transport.requests if r[1].endswith("/gettoken")]
        self.assertEqual("corp-a", token_calls[0][3]["corpid"])
        self.assertEqual("corp-b", token_calls[1][3]["corpid"])

    def test_send_supports_multiple_recipients(self):
        transport = FakeTransport([token_response(), send_response()])
        client = WeComClient({"default": account()}, transport)
        client.send_text("zhangsan|lisi", "群发")
        body = [r for r in transport.requests if r[1].endswith("/message/send")][0][2]
        self.assertEqual("zhangsan|lisi", body["touser"])


if __name__ == "__main__":
    unittest.main()
