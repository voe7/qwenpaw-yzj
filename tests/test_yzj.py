"""No host installation or network. Fake only the public SDK and transport."""

import asyncio
import importlib.util
import json
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, call, create_autospec, patch

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "plugin.json").read_text())
URL = "https://example.invalid:8443/send?yzjtype=12&yzjtoken=fake%2Btest"
MIXED_PUSH = {
    "cmd": "directPush",
    "type": "robotMessage",
    "needAck": True,
    "seq": 7,
    "msg": {},
}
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


# Public value signatures from plugins/{messages,events,channels}.py.
@dataclass(frozen=True)
class ContentBlock:
    type: str = "text"
    text: str = ""
    attachment: object = None
    id: str = ""
    name: str = ""
    arguments: str = ""
    output: str | tuple = ()
    state: str = ""
    metadata: dict = field(default_factory=dict)
    attributes: dict = field(default_factory=dict)


@dataclass(frozen=True)
class StreamContent:
    type: str
    text: str = ""
    delta: bool = False
    index: int | None = None
    status: str | None = None
    object: str = "content"
    msg_id: str | None = None
    data: object = None
    attributes: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ChannelMessageV1:
    sender_id: str
    content: tuple
    session_id: str = ""
    reply_to: str = ""
    metadata: dict = field(default_factory=dict)
    is_group: bool = False
    mentioned: bool = False
    message_id: str = ""
    acl_sender_id: str = ""
    session_scope: str = "default"


@dataclass(frozen=True)
class ChannelMessage(ChannelMessageV1):
    sender_name: str = ""
    thread_id: str = ""
    actor_unknown: bool = False


@dataclass(frozen=True)
class OutgoingMessage:
    target: str
    content: tuple
    metadata: dict = field(default_factory=dict)
    run_id: str = ""
    require_delivery: bool = False


@dataclass(frozen=True)
class ChannelSpec:
    name: str
    label: str
    create: object
    config_fields: tuple = ()
    streaming: bool = False
    description: str = ""
    icon: str = ""
    doc_url: str = ""


class ChannelContext:
    def receive(self, message: ChannelMessage) -> None: ...


class PluginContext:
    def register_channel(self, spec: ChannelSpec): ...


class PluginConfig:
    def secret(self, name): ...
    def get(self, name, default=None): ...


class PluginLogger:
    def warning(self, message, *, fields=None): ...


class Scope:
    """Model SDK LIFO cleanup, failed handle retention and child detachment."""

    def __init__(self):
        self.handles = []
        self.closed = False
        self.parent = None

    def child(self, *, workspace_id="", instance_id=""):
        result = Scope()
        result.parent = self
        self.defer(result.close)
        return result

    def defer(self, callback, description="cleanup"):
        self.handles.append(callback)

    def connection(self, client, description="connection", timeout=None):
        self.defer(client.close)
        return client

    def task(self, coroutine, description="task"):
        task = asyncio.create_task(coroutine)

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.defer(stop)
        return task

    async def close(self):
        errors = []
        for close in reversed(self.handles.copy()):
            try:
                await close()
            except (RuntimeError, TimeoutError) as exc:
                errors.append(str(exc))
            else:
                if close in self.handles:
                    self.handles.remove(close)
        if errors:
            raise RuntimeError("; ".join(errors))
        self.closed = True
        if self.parent:
            self.parent.handles.remove(self.close)
            self.parent = None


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
        "qwenpaw.plugins": SimpleNamespace(PluginContext=PluginContext),
        "qwenpaw.plugins.channels": SimpleNamespace(
            ChannelSpec=ChannelSpec,
            ChannelContext=ChannelContext,
            ChannelMessage=ChannelMessage,
            OutgoingMessage=OutgoingMessage,
        ),
        "qwenpaw.plugins.messages": SimpleNamespace(ContentBlock=ContentBlock),
        "qwenpaw.plugins.resources": SimpleNamespace(ResourceScope=Scope),
    }
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
        host = create_autospec(PluginContext, instance=True, spec_set=True)
        module.plugin.register(host)
        host.register_channel.assert_called_once()
        return host.register_channel.call_args.args[0], module.channel, module.protocol


SPEC, channel, protocol = load_plugin()


def incoming(**kwargs):
    return protocol.decode_frame(json.dumps({**MESSAGE, **kwargs}))


def outgoing(target="sender", metadata=None, kind="text"):
    return OutgoingMessage(target, (StreamContent(kind, "**你好**"),), metadata or {})


class ProtocolTests(unittest.TestCase):
    def test_registration(self):
        self.assertEqual(MANIFEST["id"], SPEC.name)
        self.assertTrue(MANIFEST["version"])
        self.assertEqual(MANIFEST["sdk"]["version"], "1.0.0")
        self.assertIn("channels", MANIFEST["sdk"]["capabilities"])
        self.assertEqual(SPEC.name, "yzj")
        self.assertFalse(SPEC.streaming)
        fields = {item["name"]: item for item in SPEC.config_fields}
        self.assertEqual(fields["sendMsgUrl"]["type"], "password")
        self.assertTrue(fields["sendMsgUrl"]["required"])
        self.assertEqual(fields["timeout"]["type"], "number")
        self.assertEqual(fields["timeout"]["default"], 10000)

    def test_url(self):
        self.assertEqual(
            protocol.websocket_url(URL),
            "wss://example.invalid:8443/xuntong/websocket?yzjtoken=fake%2Btest",
        )
        for url in [
            "bad",
            "http://example.invalid/send?yzjtoken=fake",
            "https://user:fake@example.invalid/send?yzjtoken=x",
            "https://example.\ninvalid/send?yzjtoken=fake",
            "https://example.invalid/send?yzjtoken=fake%ff",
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
        other = protocol.outbound_payload(
            outgoing(metadata=incoming(groupType=0).metadata)
        )
        self.assertEqual(
            other["notifyParams"], [{"type": "openIds", "values": ["sender"]}]
        )
        with self.assertRaises(ValueError):
            protocol.outbound_payload(outgoing(kind="image"))

    def test_sdk_1_0_and_1_1_message(self):
        with patch.object(protocol, "ChannelMessage", ChannelMessageV1):
            msg = incoming()
        self.assertEqual(msg.sender_id, MESSAGE["operatorOpenid"])
        self.assertEqual(msg.metadata["replyPersonName"], "小明")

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

    def test_ack_requires_explicit_request_and_numeric_seq(self):
        for control in ({"cmd": "directPush"}, {"type": "msgChg"}):
            for fields in (
                {"needAck": False, "seq": 9},
                {"needAck": True},
                {"needAck": 1, "seq": 9},
                {"needAck": True, "seq": "9"},
            ):
                self.assertIsNone(protocol.decode_frame(json.dumps(control | fields)))
            frame = control | {"needAck": True, "seq": 0}
            self.assertEqual(
                protocol.decode_frame(json.dumps(frame)), {"cmd": "ack", "seq": 0}
            )

    def test_mixed_push_uses_outer_ack_fields(self):
        self.assertEqual(
            protocol.decode_frame(json.dumps(MIXED_PUSH)), {"cmd": "ack", "seq": 7}
        )
        frame = MIXED_PUSH | {"needAck": False, "msg": {"needAck": True, "seq": 8}}
        self.assertIsNone(protocol.decode_frame(json.dumps(frame)))

    def test_complete_business_frame_takes_precedence_over_control_name(self):
        # classifyWebSocketPayload normalizes a direct message before checking cmd.
        self.assertEqual(incoming(cmd="directPush"), incoming())

    def test_missing_fields_and_wrong_types(self):
        for key in MESSAGE.keys() - {"groupType"}:
            with self.subTest(field=key), self.assertRaises(ValueError):
                protocol.decode_frame(
                    json.dumps({k: v for k, v in MESSAGE.items() if k != key})
                )
        for invalid in (
            {"time": False},
            {"type": True},
            {"msgId": 1},
            {"content": " "},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                incoming(**invalid)
        msg = incoming(groupType="3", operatorName=" ", msgId=" ")
        self.assertEqual(msg.metadata["groupType"], 0)
        self.assertEqual(msg.sender_name, "未知用户")
        self.assertNotIn(
            "param", protocol.outbound_payload(outgoing(metadata=msg.metadata))
        )


def websocket():
    socket = Mock(closed=False)
    socket.frames = asyncio.Queue()

    async def receive(timeout):
        return await socket.frames.get()

    async def disconnect():
        socket.closed = True

    socket.receive = AsyncMock(side_effect=receive)
    socket.send_json = AsyncMock()
    socket.pong = AsyncMock()
    socket.ping = AsyncMock()
    socket.close = AsyncMock(side_effect=disconnect)
    return socket


def push(socket, data, kind=aiohttp.WSMsgType.TEXT):
    if isinstance(data, dict):
        data = json.dumps(data)
    socket.frames.put_nowait(SimpleNamespace(type=kind, data=data))


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ctx = create_autospec(ChannelContext, instance=True)
        self.ctx.resources = Scope()
        self.ctx.logger = create_autospec(PluginLogger, instance=True, spec_set=True)
        self.ctx.config = create_autospec(PluginConfig, instance=True, spec_set=True)
        self.ctx.config.secret.return_value = URL
        self.ctx.config.get.return_value = 1234
        self.factory = self.enterContext(patch.object(aiohttp, "ClientSession"))
        self.new_transport()
        self.bot = SPEC.create()
        self.addAsyncCleanup(self.ctx.resources.close)

    def new_transport(self):
        client = self.client = self.factory.return_value = Mock(closed=False)
        self.socket = websocket()
        client.close = AsyncMock(side_effect=lambda: setattr(client, "closed", True))
        client.ws_connect = AsyncMock(return_value=self.socket)
        client.post.return_value = AsyncMock()
        self.response = client.post.return_value.__aenter__.return_value
        self.response.status = 204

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
        push(self.socket, {"success": True, "cmd": "auth"})
        push(self.socket, {"cmd": "directPush", "needAck": True, "seq": 7})
        push(self.socket, MESSAGE)
        push(self.socket, {"type": "robotMessage", "msg": MESSAGE})
        push(self.socket, b"x", aiohttp.WSMsgType.PING)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.socket.send_json.assert_awaited_once_with({"cmd": "ack", "seq": 7})
        self.socket.pong.assert_awaited_once_with(b"x")
        self.ctx.receive.assert_called_once_with(incoming())
        reader = self.bot._task
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertTrue(reader.done() and self.socket.closed and self.client.closed)
        self.assertTrue(await self.bot.stop(self.ctx))

    async def test_group_mention_policy_and_markdown_as_text(self):
        queued = []
        require_mention = False

        def receive(message):
            # The SDK adapter applies BaseChannel._check_group_mention after receive.
            if not (message.is_group and require_mention) or message.mentioned:
                queued.append(message)

        self.ctx.receive.side_effect = receive
        markdown = "**进度**\n|任务|状态|\n|---|---|\n|A|完成|"
        push(
            self.socket,
            {"type": "robotMessage", "msg": MESSAGE | {"content": markdown}},
        )
        push(self.socket, MESSAGE | {"type": 4, "msgId": "media"})
        await self.start()
        await asyncio.sleep(0)
        self.assertEqual(len(queued), 1)
        msg = queued[0]
        self.assertEqual(msg.content, (ContentBlock(text=markdown),))
        self.assertFalse(msg.mentioned)
        self.assertEqual(
            (msg.sender_id, msg.acl_sender_id, msg.reply_to), ("sender",) * 3
        )

        require_mention = True
        for mid, text in (("m2", "你好"), ("m3", "@小助手二号"), ("m4", "@小助手，早")):
            push(self.socket, MESSAGE | {"content": text, "msgId": mid, "groupType": 0})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(self.ctx.receive.call_count, 4)
        self.assertEqual([m.message_id for m in queued], ["m1", "m4"])

    async def test_dedupe_expires_at_ten_minutes_and_is_per_instance(self):
        first, second = channel.Inbox(self.ctx), channel.Inbox(self.ctx)
        # Keep the event loop's own clock intact while varying delivery timestamps.
        first.loop = Mock(wraps=first.loop)
        first.loop.time.return_value = 0
        first.submit(incoming())
        second.submit(incoming())
        await asyncio.sleep(0)
        self.assertEqual(self.ctx.receive.call_count, 2)
        first.loop.time.return_value = 599
        first.submit(incoming(msgId=" m1 "))
        await asyncio.sleep(0)
        self.assertEqual(self.ctx.receive.call_count, 2)
        first.loop.time.return_value = 600
        first.submit(incoming())
        await asyncio.sleep(0)
        self.assertEqual(self.ctx.receive.call_count, 3)
        await first.close()
        await second.close()

    async def test_thread_callback_empty_ids_and_stale_callbacks(self):
        await self.start()
        inbox = self.bot._inbox
        owner = asyncio.get_running_loop()
        inbox.loop = Mock(wraps=owner)
        delivered = []
        self.ctx.receive.side_effect = lambda msg: delivered.append(
            asyncio.get_running_loop()
        )
        await asyncio.to_thread(inbox.submit, incoming(content=URL))
        inbox.loop.call_soon_threadsafe.assert_called_once_with(ANY)
        await asyncio.sleep(0)  # The thread can finish before its callback runs.
        self.assertEqual(delivered, [owner])
        inbox.submit(incoming())
        inbox.submit(incoming(msgId=""))
        inbox.submit(incoming(msgId=""))
        await asyncio.sleep(0)
        self.assertEqual(delivered, [owner] * 3)
        inbox.submit(incoming(msgId="late"))
        self.assertTrue(await self.bot.stop(self.ctx))
        inbox.submit(incoming(msgId="later"))
        await asyncio.sleep(0)
        self.assertEqual(len(delivered), 3)

    async def test_thread_submit_after_loop_shutdown(self):
        inbox = channel.Inbox(self.ctx)
        inbox.loop = asyncio.new_event_loop()
        inbox.loop.close()
        await asyncio.to_thread(inbox.submit, incoming())
        self.ctx.receive.assert_not_called()

    async def test_stop_retry(self):
        await self.start()
        self.socket.close.side_effect = RuntimeError(URL)
        self.assertFalse(await self.bot.stop(self.ctx))
        self.assertIsNotNone(self.bot._scope)
        self.assertTrue(self.ctx.resources.handles)
        with self.assertRaisesRegex(RuntimeError, "has not stopped"):
            await self.start()
        with self.assertRaisesRegex(RuntimeError, "not running"):
            await self.bot.send(self.ctx, outgoing())
        self.socket.closed = True
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertFalse(self.ctx.resources.handles)

    async def test_concurrent_stop_closes_once(self):
        await self.start()
        results = await asyncio.gather(self.bot.stop(self.ctx), self.bot.stop(self.ctx))
        self.assertEqual(results, [True, True])
        self.client.close.assert_awaited_once()
        self.socket.close.assert_awaited_once()

    async def test_ws_redirect_closes_response_before_following(self):
        await self.start()
        (trace,) = self.factory.call_args.kwargs["trace_configs"]
        trace.freeze()
        response = Mock()
        with self.assertRaisesRegex(RuntimeError, "redirect"):
            await trace.on_request_redirect.send(
                self.client, None, SimpleNamespace(response=response)
            )
        response.close.assert_called_once()

    async def test_stop_during_handshake_cancels_reader(self):
        cancelled = asyncio.Event()

        async def handshake(endpoint, *, autoping):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.client.ws_connect.side_effect = handshake
        await self.start()
        reader = self.bot._task
        self.assertIs(await asyncio.wait_for(self.bot.stop(self.ctx), timeout=1), True)
        self.assertTrue(cancelled.is_set() and reader.cancelled())
        self.assertTrue(self.client.closed)
        self.assertFalse(self.ctx.resources.handles)
        self.client.ws_connect.assert_awaited_once()

    async def test_stop_waits_for_reader_socket_and_pool(self):
        closing, release = asyncio.Event(), asyncio.Event()

        async def delayed_close():
            closing.set()
            await release.wait()
            self.socket.closed = True

        self.socket.close.side_effect = delayed_close
        await self.start()
        reader, scope = self.bot._task, self.bot._scope
        stopping = asyncio.create_task(self.bot.stop(self.ctx))
        try:
            await asyncio.wait_for(closing.wait(), timeout=1)
            self.assertFalse(stopping.done())
            self.assertFalse(reader.done())
            self.assertFalse(scope.closed)
            self.client.close.assert_not_awaited()
        finally:
            release.set()
            result = await asyncio.wait_for(stopping, timeout=1)
        self.assertIs(result, True)
        self.assertTrue(reader.done() and self.socket.closed and self.client.closed)
        self.assertTrue(scope.closed)
        self.assertFalse(scope.handles or self.ctx.resources.handles)

    async def test_stop_requires_confirmed_http_close(self):
        self.client.close.side_effect = None  # Returns without closing the pool.
        await self.start()
        self.assertIs(await self.bot.stop(self.ctx), False)
        self.assertTrue(self.bot._task.done() and self.socket.closed)
        self.client.closed = True
        self.assertIs(await self.bot.stop(self.ctx), True)

    async def test_reload_discards_old_callbacks_and_dedupe_state(self):
        push(self.socket, MESSAGE)
        await self.start()
        await asyncio.sleep(0)
        self.ctx.receive.assert_called_once()
        old_inbox, reader = self.bot._inbox, self.bot._task
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertFalse(self.ctx.resources.handles or old_inbox.seen)
        self.assertTrue(reader.done() and self.socket.closed and self.client.closed)

        self.new_transport()
        self.bot = SPEC.create()
        push(self.socket, MESSAGE)
        await self.start()
        await asyncio.to_thread(old_inbox.submit, incoming(msgId="stale"))
        await asyncio.sleep(0)
        self.assertEqual(self.ctx.receive.call_args_list, [call(incoming())] * 2)
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertFalse(self.ctx.resources.handles)
        self.assertTrue(self.socket.closed and self.client.closed)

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
        for timeout in (True, 0, -1, "bad", float("inf"), float("nan")):
            self.ctx.config.get.return_value = timeout
            with (
                self.subTest(timeout=timeout),
                self.assertRaisesRegex(ValueError, "milliseconds"),
            ):
                await self.start()
        self.ctx.config.get.return_value = 10000
        self.ctx.config.secret.return_value = None
        with self.assertRaisesRegex(ValueError, "sendMsgUrl"):
            await self.start()
        self.factory.assert_not_called()
        self.assertFalse(self.ctx.resources.handles)

    async def test_http_reference_from_ws_and_markdown_blocks(self):
        push(self.socket, MESSAGE)
        await self.start()
        await asyncio.sleep(0)
        msg = self.ctx.receive.call_args.args[0]
        reply = OutgoingMessage(
            msg.reply_to,
            (StreamContent("text", "结果\n"), StreamContent("markdown", "**完成**")),
            msg.metadata,
        )
        await self.bot.send(self.ctx, reply)
        self.client.post.assert_called_once_with(
            URL,
            json={
                "msgtype": 2,
                "content": "结果\n**完成**",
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
            allow_redirects=False,
        )

    async def test_http_status_only_and_no_retry(self):
        await self.start()
        for status in (200, 299, 302, 401, 403, 429, 500):
            with self.subTest(status=status):
                self.client.post.reset_mock()
                self.response.status = status
                if status < 300:
                    await self.bot.send(self.ctx, outgoing(target=""))
                else:
                    with self.assertRaisesRegex(RuntimeError, f"HTTP {status}$"):
                        await self.bot.send(self.ctx, outgoing(target=""))
                self.client.post.assert_called_once_with(
                    URL,
                    json={"msgtype": 2, "content": "**你好**"},
                    allow_redirects=False,
                )
                self.response.json.assert_not_called()
                self.response.text.assert_not_called()

    async def test_http_timeout_in_milliseconds(self):
        self.ctx.config.get.return_value = 250
        await self.start()
        self.ctx.config.get.assert_called_once_with("timeout")
        self.assertEqual(self.factory.call_args.kwargs["timeout"].total, 0.25)
        self.client.post.return_value.__aenter__.side_effect = TimeoutError(URL)
        with self.assertRaisesRegex(RuntimeError, "^YunZhiJia HTTP request failed$"):
            await self.bot.send(self.ctx, outgoing())
        self.client.post.assert_called_once()

    async def test_http_serialization_error_redacted(self):
        await self.start()
        self.client.post.side_effect = TypeError(URL)
        with self.assertRaisesRegex(RuntimeError, "^YunZhiJia HTTP request failed$"):
            await self.bot.send(self.ctx, outgoing())
        self.client.post.assert_called_once()

    async def test_http_markdown_notifies_target(self):
        await self.start()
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

    async def test_three_mixed_pushes_keep_connection_open(self):
        for seq in (7, 8, 9):
            push(self.socket, MIXED_PUSH | {"seq": seq})
        push(self.socket, MIXED_PUSH | {"msg": MESSAGE})
        await self.start()
        await asyncio.sleep(0)
        self.assertFalse(self.socket.closed)
        self.client.ws_connect.assert_awaited_once()
        self.assertEqual(
            self.socket.send_json.await_args_list,
            [call({"cmd": "ack", "seq": seq}) for seq in (7, 8, 9)],
        )
        self.ctx.receive.assert_called_once_with(incoming())

    async def test_only_three_consecutive_invalid_frames_trigger_reconnect(self):
        for data in ["bad", "bad", "pong", "bad", {"type": 2}]:
            push(self.socket, data)
        await self.start()
        self.assertFalse(self.socket.closed)
        push(self.socket, b"bad", aiohttp.WSMsgType.BINARY)
        await asyncio.sleep(0)
        self.assertTrue(self.socket.closed)
        self.assertEqual(self.socket.receive.await_count, 6)
        self.ctx.receive.assert_not_called()
        self.ctx.logger.warning.assert_called_once_with(
            "YunZhiJia WebSocket disconnected",
            fields={"reason": "disconnected", "retry_seconds": 1},
        )

    async def test_backoff_cap_reset_and_dedupe_across_reconnects(self):
        second, third = websocket(), websocket()
        push(self.socket, MESSAGE)
        push(self.socket, None, aiohttp.WSMsgType.CLOSE)
        push(second, MESSAGE)
        push(second, None, aiohttp.WSMsgType.ERROR)
        push(third, MESSAGE | {"msgId": "m2"})
        self.client.ws_connect.side_effect = [
            *[aiohttp.ClientConnectionError(URL) for _ in range(8)],
            self.socket,
            TimeoutError(URL),
            second,
            third,
        ]
        delivered = asyncio.Event()

        def received(msg):
            if msg.message_id == "m2":
                delivered.set()

        self.ctx.receive.side_effect = received
        # Skip wall time but exercise the actual retry loop and its delay choices.
        with patch.object(channel.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await self.bot.start(self.ctx)
            await asyncio.wait_for(delivered.wait(), timeout=1)
        expected = [1, 2, 5, 10, 30, 60, 60, 60, 1, 2, 1]
        self.assertEqual(sleep.await_args_list, [call(s) for s in expected])
        self.assertEqual(self.client.ws_connect.await_count, len(expected) + 1)
        self.assertEqual(
            self.ctx.receive.call_args_list,
            [call(incoming()), call(incoming(msgId="m2"))],
        )
        self.assertTrue(self.socket.closed and second.closed)
        self.assertFalse(third.closed)
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertTrue(third.closed)

    async def test_stop_cancels_backoff_and_redacts_transport_errors(self):
        markers = ("dummy-token", "dummy-secret", "dummy-webhook")
        detail = f"https://example.invalid/{markers[2]}?yzjtoken={markers[0]}&secret={markers[1]}"
        self.ctx.config.secret.return_value = detail
        self.client.ws_connect.side_effect = aiohttp.ClientConnectionError(detail)
        await self.start()
        self.ctx.logger.warning.assert_called_once_with(
            "YunZhiJia WebSocket disconnected",
            fields={"reason": "ClientConnectionError", "retry_seconds": 1},
        )
        self.ctx.receive.side_effect = KeyError(detail)
        self.bot._inbox.submit(incoming(content=detail))
        await asyncio.sleep(0)
        self.ctx.logger.warning.assert_called_with(
            "YunZhiJia inbound delivery failed", fields={"reason": "KeyError"}
        )
        self.ctx.receive.side_effect = None
        self.bot._inbox.submit(incoming())
        await asyncio.sleep(0)
        self.ctx.receive.assert_called_with(incoming())
        self.client.post.side_effect = aiohttp.ClientError(detail)
        with self.assertRaises(RuntimeError) as error:
            await self.bot.send(self.ctx, outgoing())
        reader = self.bot._task
        self.assertTrue(await self.bot.stop(self.ctx))
        self.assertTrue(reader.cancelled() and self.client.closed)
        self.client.ws_connect.assert_awaited_once()
        for marker in markers:
            self.assertNotIn(marker, str(self.ctx.logger.mock_calls))
            self.assertNotIn(marker, str(error.exception))

    async def test_heartbeat_and_stale(self):
        clock = Mock()
        clock.time.return_value = 0
        inbox = SimpleNamespace(loop=clock, active=True)
        ping_times = []

        async def tick(timeout):
            if clock.time.return_value == 0:
                clock.time.return_value = 9
                return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data="ping")
            clock.time.return_value += timeout
            if clock.time.return_value == 15:
                return SimpleNamespace(type=aiohttp.WSMsgType.PONG)
            raise TimeoutError

        self.socket.receive.side_effect = tick
        self.socket.ping.side_effect = lambda: ping_times.append(clock.time())
        await channel._read(self.socket, inbox)
        self.assertEqual(clock.time.return_value, 60)
        self.assertEqual(ping_times, [15, 30, 45])
        self.assertEqual(self.socket.ping.await_args_list, [call()] * 3)
        self.socket.send_json.assert_not_awaited()
