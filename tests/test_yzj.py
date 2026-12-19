"""No host installation or network. Fake only the public SDK and transport."""

import asyncio
import importlib.util
import json
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp

ROOT = Path(__file__).resolve().parents[1] / "yzj"
MANIFEST = json.loads((ROOT / "plugin.json").read_text())
URL = "https://example.invalid:8443/send?yzjtype=12&yzjtoken=fake%2Btest"
MESSAGE = {
    "type": 2,
    "robotId": "robot",
    "robotName": "小助手",
    "operatorOpenid": "sender",
    "operatorName": "小明",
    "msgId": "m1",
    "time": 1,
    "content": "  @小助手 你好  ",
    "groupType": 3,
}


@dataclass(frozen=True)
class ChannelMessage:
    sender_id: str
    content: tuple
    sender_name: str
    session_id: str
    session_scope: str
    acl_sender_id: str
    reply_to: str
    metadata: dict
    message_id: str
    is_group: bool
    mentioned: bool


class Scope:
    def __init__(self):
        self.handles = []
        self.closed = False

    def child(self):
        result = Scope()
        self.defer(result.close)
        return result

    def defer(self, callback, description="cleanup"):
        self.handles.append(callback)

    def connection(self, client, description):
        self.defer(client.close)
        return client

    def task(self, coro, description):
        task = asyncio.create_task(coro)

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.defer(stop)
        return task

    async def close(self):
        while self.handles:
            await self.handles[-1]()
            self.handles.pop()
        self.closed = True


def load_plugin():
    # Same relative import layout as QwenPaw's Python backend.
    entry = ROOT / MANIFEST["entry"]["backend"]
    spec = importlib.util.spec_from_file_location(
        "plugin_yzj", entry, submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    stubs = {
        spec.name: module,
        "qwenpaw": SimpleNamespace(),
        "qwenpaw.plugins": SimpleNamespace(PluginContext=object),
        "qwenpaw.plugins.channels": SimpleNamespace(
            ChannelSpec=SimpleNamespace,
            ChannelContext=object,
            ChannelMessage=ChannelMessage,
            OutgoingMessage=SimpleNamespace,
        ),
        "qwenpaw.plugins.messages": SimpleNamespace(ContentBlock=SimpleNamespace),
        "qwenpaw.plugins.resources": SimpleNamespace(ResourceScope=Scope),
    }
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
        host = Mock()
        module.plugin.register(host)
        host.register_channel.assert_called_once()
        return host.register_channel.call_args.args[0], module.channel, module.protocol


SPEC, channel, protocol = load_plugin()


def incoming(**kwargs):
    return protocol.decode_frame(json.dumps({**MESSAGE, **kwargs}))


def outgoing(target="sender", metadata=None, kind="text"):
    return SimpleNamespace(
        target=target,
        content=(SimpleNamespace(type=kind, text="**你好**"),),
        metadata=metadata or {},
    )


class ProtocolTests(unittest.TestCase):
    def test_registration(self):
        self.assertIn("channels", MANIFEST["sdk"]["capabilities"])
        self.assertEqual(SPEC.name, "yzj")
        self.assertFalse(SPEC.streaming)
        fields = {item["name"]: item for item in SPEC.config_fields}
        self.assertEqual(fields["sendMsgUrl"]["type"], "password")
        self.assertEqual(fields["timeout"]["default"], 10000)

    def test_url(self):
        self.assertEqual(
            protocol.websocket_url(URL),
            "wss://example.invalid:8443/xuntong/websocket?yzjtoken=fake%2Btest",
        )
        for url in [
            "bad",
            "https://example.invalid",
            "https://example.invalid/send?yzjtoken=%20",
            "https://example.invalid:fake?yzjtoken=x",
        ]:
            with self.assertRaises(ValueError) as error:
                protocol.websocket_url(url)
            self.assertNotIn("fake", str(error.exception))

    def test_group_and_reference(self):
        msg = incoming()
        nested = {"type": "robotMessage", "msg": MESSAGE}
        self.assertEqual(msg, protocol.decode_frame(json.dumps(nested)))
        self.assertEqual(msg.content[0].text, "@小助手 你好")
        self.assertEqual(msg.sender_name, "小明")
        self.assertEqual(msg.session_id, "yzj:robot")
        self.assertEqual(msg.session_scope, "group")
        self.assertEqual(msg.reply_to, msg.acl_sender_id)
        self.assertTrue(msg.is_group and msg.mentioned)
        self.assertFalse(incoming(content="你好").mentioned)
        self.assertFalse(incoming(content="@小助手二号").mentioned)
        self.assertIsNone(incoming(type=4))
        self.assertEqual(
            protocol.outbound_payload(outgoing(metadata=msg.metadata)),
            {
                "msgtype": 2,
                "content": "**你好**",
                "notifyParams": [],
                "paramType": 3,
                "param": {
                    "replyMsgId": "m1",
                    "replyTitle": "",
                    "isReference": True,
                    "replySummary": "@小助手 你好",
                    "replyPersonName": "小明",
                },
            },
        )
        other = protocol.outbound_payload(
            outgoing(metadata=incoming(groupType=0).metadata)
        )
        self.assertEqual(
            other["notifyParams"], [{"type": "openIds", "values": ["sender"]}]
        )
        with self.assertRaises(ValueError):
            protocol.outbound_payload(outgoing(kind="image"))

    def test_control(self):
        for frame in (
            "ping",
            '"PONG"',
            '{"cmd":"auth"}',
            '{"event":"messageRead"}',
            '{"type":"msgChg","needAck":true,"seq":false}',
        ):
            self.assertIsNone(protocol.decode_frame(frame))
        for frame in ("{}", "???", '{"type":2}', '{"type":"robotMessage","msg":{}}'):
            with self.assertRaises(ValueError):
                protocol.decode_frame(frame)


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ctx = Mock(resources=Scope())
        self.ctx.config.secret.return_value = URL
        self.ctx.config.get.return_value = 1234
        self.client = Mock(closed=False)

        async def close():
            self.client.closed = True

        self.client.close = close
        self.socket = Mock(closed=False)
        self.frames = asyncio.Queue()

        async def receive(timeout):
            return await self.frames.get()

        self.socket.receive = AsyncMock(side_effect=receive)
        self.socket.send_json = AsyncMock()
        self.socket.pong = AsyncMock()

        async def disconnect():
            self.socket.closed = True

        self.socket.close = AsyncMock(side_effect=disconnect)
        self.client.ws_connect = AsyncMock(return_value=self.socket)
        self.factory = self.enterContext(
            patch.object(aiohttp, "ClientSession", return_value=self.client)
        )
        self.bot = SPEC.create()
        self.addAsyncCleanup(self.ctx.resources.close)

    async def start(self):
        await self.bot.start(self.ctx)
        await asyncio.sleep(0)

    async def test_inbound_and_shutdown(self):
        await self.start()
        self.client.ws_connect.assert_awaited_once_with(
            protocol.websocket_url(URL), autoping=False
        )
        self.ctx.config.secret.assert_called_once_with("sendMsgUrl")
        self.assertEqual(self.factory.call_args.kwargs["timeout"].total, 1.234)
        for data in (
            '{"cmd":"directPush","needAck":true,"seq":7}',
            json.dumps(MESSAGE),
            json.dumps({"type": "robotMessage", "msg": MESSAGE}),
        ):
            self.frames.put_nowait(
                SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=data)
            )
        self.frames.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.PING, data=b"x"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.socket.send_json.assert_awaited_once_with({"cmd": "ack", "seq": 7})
        self.socket.pong.assert_awaited_once_with(b"x")
        self.ctx.receive.assert_called_once_with(incoming())
        reader = self.bot._task
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertTrue(reader.done() and self.socket.closed and self.client.closed)
        self.assertTrue(await self.bot.stop(self.ctx))

    async def test_thread_callback_expiry_and_stale_callbacks(self):
        await self.start()
        inbox = self.bot._inbox
        owner = asyncio.get_running_loop()
        delivered = []
        self.ctx.receive.side_effect = lambda msg: delivered.append(
            asyncio.get_running_loop()
        )
        await asyncio.to_thread(inbox.submit, incoming())
        self.assertEqual(delivered, [owner])
        inbox.seen["m1"] -= 600
        inbox.submit(incoming())
        inbox.submit(incoming(msgId=""))
        inbox.submit(incoming(msgId=""))
        await asyncio.sleep(0)
        self.assertEqual(delivered, [owner] * 4)
        inbox.submit(incoming(msgId="late"))
        self.assertTrue(await self.bot.stop(self.ctx))
        inbox.submit(incoming(msgId="later"))
        await asyncio.sleep(0)
        self.assertEqual(len(delivered), 4)

    async def test_stop_retry(self):
        await self.start()
        self.socket.close.side_effect = RuntimeError(URL)
        self.assertFalse(await self.bot.stop(self.ctx))
        self.assertIsNotNone(self.bot._scope)
        self.socket.closed = True
        self.assertTrue(await self.bot.stop(self.ctx))

    async def test_parent_scope_close(self):
        self.ctx.config.get.return_value = None
        await self.start()
        self.assertEqual(self.factory.call_args.kwargs["timeout"].total, 10)
        await self.ctx.resources.close()
        self.assertTrue(self.bot._task.done())
        self.assertTrue(self.socket.closed and self.client.closed)
        self.bot._inbox.submit(incoming())
        await asyncio.sleep(0)
        self.ctx.receive.assert_not_called()
        self.assertTrue(await self.bot.stop(self.ctx))

    async def test_start_rejects_invalid_config(self):
        self.ctx.config.get.return_value = 0
        with self.assertRaises(ValueError):
            await self.start()
        self.ctx.config.secret.return_value = None
        with self.assertRaises(ValueError):
            await self.start()
        self.factory.assert_not_called()

    async def test_http(self):
        await self.start()
        response = SimpleNamespace(status=204)
        self.client.post.return_value = AsyncMock()
        self.client.post.return_value.__aenter__.return_value = response
        await self.bot.send(self.ctx, outgoing(kind="markdown"))
        self.client.post.assert_called_once_with(
            URL,
            json={
                "msgtype": 2,
                "content": "**你好**",
                "notifyParams": [{"type": "openIds", "values": ["sender"]}],
            },
            allow_redirects=False,
        )
        response.status = 403
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            await self.bot.send(self.ctx, outgoing())
        self.client.post.side_effect = aiohttp.ClientError(URL)
        with self.assertRaises(RuntimeError) as error:
            await self.bot.send(self.ctx, outgoing())
        self.assertNotIn("fake", str(error.exception))
        self.assertNotIn("fake", str(self.ctx.logger.mock_calls))

    async def test_invalid_frames_and_backoff(self):
        self.client.ws_connect.side_effect = [OSError(URL), OSError(URL), self.socket]
        for data in ["bad", "bad", "pong", "bad", "bad", "bad"]:
            self.frames.put_nowait(
                SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=data)
            )
        with patch.object(channel, "BACKOFF", (0, 0, 10)):
            await self.start()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertTrue(self.socket.closed)
            self.assertEqual(self.socket.receive.await_count, 6)
            self.assertNotIn("fake", str(self.ctx.logger.mock_calls))
            self.assertTrue(await self.bot.stop(self.ctx))
        self.assertEqual(channel.BACKOFF, (1, 2, 5, 10, 30, 60))

    async def test_heartbeat_and_stale(self):
        clock = Mock()
        clock.time.return_value = 0
        inbox = SimpleNamespace(loop=clock, active=True)

        async def tick(timeout):
            clock.time.return_value += timeout
            if clock.time.return_value == 15:
                return SimpleNamespace(type=aiohttp.WSMsgType.PONG)
            raise TimeoutError

        self.socket.receive.side_effect = tick
        self.socket.ping = AsyncMock()
        await channel._read(self.socket, inbox)
        self.assertEqual(clock.time.return_value, 60)
        self.assertEqual(self.socket.ping.await_count, 3)
