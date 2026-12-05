import json
from unittest import TestCase

from recordhub.external.wecom.bot import BotAccount, WeComBotClient


class Socket:
    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self, *, timeout):
        return json.dumps({"headers": self.sent[-1]["headers"], "errcode": 0})

    def close(self):
        pass


class BotTests(TestCase):
    def test_each_enterprise_uses_its_bot_and_connection(self):
        connections = [Socket(), Socket()]
        remaining = iter(connections)
        client = WeComBotClient({
            "default": BotAccount("first", "first-secret"),
            "corp-b": BotAccount("second", "second-secret"),
        }, connector=lambda *args, **kwargs: next(remaining))
        client.send_text("alice", "第一条", account="default")
        client.send_text("bob", "第二条", account="default")
        client.send_text("alice", "另一个企业", account="corp-b")

        first, second = (connection.sent for connection in connections)
        self.assertEqual(["aibot_subscribe", "aibot_send_msg", "aibot_send_msg"], [frame["cmd"] for frame in first])
        self.assertEqual({"bot_id", "secret"}, set(first[0]["body"]))
        self.assertEqual("first", first[0]["body"]["bot_id"])
        self.assertEqual("second", second[0]["body"]["bot_id"])
        self.assertEqual("alice", second[1]["body"]["chatid"])
