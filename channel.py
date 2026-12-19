"""One robot, one SDK-owned connection pool and WebSocket reader."""

import asyncio
import math
from collections import OrderedDict

import aiohttp
from qwenpaw.plugins.channels import ChannelContext, ChannelMessage, OutgoingMessage
from qwenpaw.plugins.resources import ResourceScope

from .protocol import decode_frame, outbound_payload, websocket_url

HEARTBEAT = 15
STALE = 45
BACKOFF = (1, 2, 5, 10, 30, 60)
DEDUPE_TTL = 600
TRANSPORT_ERRORS = (aiohttp.ClientError, OSError, RuntimeError, ValueError)


async def _reject_redirect(session, context, params):
    # ws_connect has no allow_redirects flag. Never leave the configured WSS endpoint.
    params.response.close()
    raise RuntimeError("YunZhiJia WebSocket redirect refused")


class Inbox:
    """Per-start callback. Old callbacks cannot enqueue into a new instance."""

    def __init__(self, context: ChannelContext):
        self.context = context
        self.loop = asyncio.get_running_loop()
        self.active = True
        self.seen: OrderedDict[str, float] = OrderedDict()

    def submit(self, message: ChannelMessage) -> None:
        # Synchronous platform callbacks may arrive from a non-asyncio thread.
        if not self.active:
            return
        try:
            # asyncio logs callback arguments on slow or failed callbacks.
            self.loop.call_soon_threadsafe(lambda: self._deliver(message))
        except RuntimeError:
            if not self.loop.is_closed():
                raise

    async def close(self) -> None:
        self.active = False
        self.seen.clear()

    def _deliver(self, message: ChannelMessage) -> None:
        if not self.active:
            return
        now = self.loop.time()
        while self.seen and next(iter(self.seen.values())) <= now:
            self.seen.popitem(last=False)
        mid = message.message_id
        if mid and mid in self.seen:
            return
        try:
            self.context.receive(message)
        except Exception as exc:  # noqa: BLE001 - host errors may include message text
            reason = type(exc).__name__
        else:
            if mid:
                self.seen[mid] = now + DEDUPE_TTL
            return
        self.context.logger.warning(
            "YunZhiJia inbound delivery failed", fields={"reason": reason}
        )


class YunZhiJia:
    def __init__(self):
        self._stop_lock = asyncio.Lock()
        self._scope: ResourceScope | None = None
        self._session: aiohttp.ClientSession | None = None
        self._socket: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task | None = None
        self._inbox: Inbox | None = None
        self._send_url = ""

    async def start(self, context: ChannelContext) -> None:
        if self._scope is not None:
            raise RuntimeError("YunZhiJia has not stopped")
        # YZJ_SEND_MSG_URL appears only in the TS wizard help, not accounts.ts.
        url = (context.config.secret("sendMsgUrl") or "").strip()
        endpoint = websocket_url(url)
        # accounts.ts and onboarding.ts use 10000 ms. Unlike TS fetch, we
        # enforce the configured timeout on HTTP requests and the WS handshake.
        try:
            millis = context.config.get("timeout")
            timeout = float(10000 if millis is None else millis) / 1000
            if isinstance(millis, bool) or not math.isfinite(timeout) or timeout <= 0:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Expected a positive timeout in milliseconds") from None

        scope = self._scope = context.resources.child()
        self._send_url = url
        self._inbox = Inbox(context)
        try:
            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(_reject_redirect)
            # LIFO release: cancel reader, close current socket, close HTTP pool.
            # One deferred closer covers all reconnects without retaining old sockets.
            self._session = scope.connection(
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=timeout),
                    cookie_jar=aiohttp.DummyCookieJar(),
                    trace_configs=[trace],
                ),
                "yzj HTTP",
            )
            scope.defer(self._disconnect, "yzj WebSocket")
            self._task = scope.task(self._run(endpoint, self._inbox), "yzj reader")
            scope.defer(self._inbox.close, "yzj callbacks")
        except BaseException:
            await self.stop(context)
            raise

    async def stop(self, context: ChannelContext) -> bool:
        scope = self._scope
        async with self._stop_lock:
            if scope is None or scope is not self._scope:
                return True
            if self._inbox:
                self._inbox.active = False
            self._send_url = ""
            try:
                await scope.close()
            except (RuntimeError, TimeoutError):
                # SDK retains failed registrations. Leave ownership for a retry.
                return False
            if (
                not scope.closed
                or (self._task is not None and not self._task.done())
                or self._socket is not None
                or (self._session is not None and not self._session.closed)
            ):
                return False
            self._scope = self._session = self._task = self._inbox = None
            return True

    async def send(self, context: ChannelContext, message: OutgoingMessage) -> None:
        if not self._inbox or not self._inbox.active or self._session is None:
            raise RuntimeError("YunZhiJia is not running")
        payload = outbound_payload(message)
        # The host owns and drains send calls before stop. Never retry a POST
        # with unknown outcome, or expose a request URL/body in an exception.
        try:
            async with self._session.post(
                self._send_url, json=payload, allow_redirects=False
            ) as response:
                status = response.status
        except (*TRANSPORT_ERRORS, TypeError):
            raise RuntimeError("YunZhiJia HTTP request failed") from None
        if not 200 <= status < 300:
            raise RuntimeError(f"YunZhiJia HTTP {status}")

    async def _disconnect(self) -> None:
        socket = self._socket
        if socket is None:
            return
        try:
            if not socket.closed:
                async with asyncio.timeout(3):
                    await socket.close()
        except TRANSPORT_ERRORS:
            raise RuntimeError("YunZhiJia WebSocket close failed") from None
        if not socket.closed:
            raise RuntimeError("YunZhiJia WebSocket still open")
        self._socket = None

    async def _run(self, endpoint: str, inbox: Inbox) -> None:
        attempt = 0
        while inbox.active:
            reason = "disconnected"
            try:
                # A previous failed close must succeed before opening a replacement.
                await self._disconnect()
                self._socket = await self._session.ws_connect(endpoint, autoping=False)
                attempt = 0
                try:
                    await _read(self._socket, inbox)
                finally:
                    await self._disconnect()
            except TRANSPORT_ERRORS as exc:
                # Only log the class. Handshake errors may contain the full URL.
                reason = type(exc).__name__
            if inbox.active:
                delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
                attempt += 1
                inbox.context.logger.warning(
                    "YunZhiJia WebSocket disconnected",
                    fields={"reason": reason, "retry_seconds": delay},
                )
                await asyncio.sleep(delay)


async def _read(socket: aiohttp.ClientWebSocketResponse, inbox: Inbox) -> None:
    # One reader owns heartbeat timing. Incoming traffic must not reset the
    # 15-second ping schedule. Disable aiohttp autoping to observe native PONG.
    last = inbox.loop.time()
    ping_at = last + HEARTBEAT
    invalid = 0
    while inbox.active:
        now = inbox.loop.time()
        if now >= ping_at:
            if now - last >= STALE:
                return
            async with asyncio.timeout(HEARTBEAT):
                await socket.ping()
            ping_at = now + HEARTBEAT
            continue
        try:
            frame = await socket.receive(timeout=ping_at - now)
        except TimeoutError:
            continue
        last = inbox.loop.time()
        if frame.type == aiohttp.WSMsgType.PING:
            async with asyncio.timeout(HEARTBEAT):
                await socket.pong(frame.data)
            continue
        if frame.type == aiohttp.WSMsgType.PONG:
            continue
        if frame.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            return
        try:
            if frame.type == aiohttp.WSMsgType.BINARY:
                raise ValueError
            result = decode_frame(frame.data)
        except (ValueError, RecursionError):
            invalid += 1
            if invalid >= 3:
                return
            continue
        invalid = 0
        if isinstance(result, ChannelMessage):
            inbox.submit(result)
        elif result is not None:
            async with asyncio.timeout(HEARTBEAT):
                await socket.send_json(result)
