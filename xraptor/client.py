"""A thin async client with automatic reconnection and subscription resume.

:class:`XRaptorClient` wraps ``websockets.connect`` and adds the pieces an
x-raptor client usually hand-rolls:

- builds request envelopes and decodes response envelopes (JSON);
- keeps a registry of active ``SUB``scriptions and re-sends them on reconnect;
- tracks the last ``cursor`` (message id) seen per subscription and replays it
  as ``header["since"]`` when re-subscribing, so a resumable server backend
  (e.g. ``RedisStreamAntenna``) can deliver what was missed during the gap;
- exponential backoff between reconnect attempts.

Example::

    async with XRaptorClient("ws://localhost:8765") as client:
        await client.subscribe("/chat", payload={"room": "1"})
        async for message in client.messages():
            print(message)
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import orjson
import websockets

from xraptor.domain.methods import MethodType
from xraptor.domain.request import Request

logger = logging.getLogger("xraptor")

_SENTINEL = object()  # pushed onto the queue to end messages()


class XRaptorClient:
    """Async x-raptor client with reconnection and subscription resume."""

    def __init__(
        self,
        uri: str,
        *,
        reconnect: bool = True,
        initial_backoff: float = 0.5,
        max_backoff: float = 30.0,
        **connect_kwargs: Any,
    ) -> None:
        """
        :param uri: ``ws://`` / ``wss://`` server URI.
        :param reconnect: reconnect automatically when the connection drops.
        :param initial_backoff: first reconnect delay in seconds (doubles up to
            ``max_backoff``).
        :param connect_kwargs: forwarded to ``websockets.connect`` (e.g.
            ``subprotocols=["xraptor.v1+json"]``, ``ssl=...``).
        """
        self._uri = uri
        self._reconnect = reconnect
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._connect_kwargs = connect_kwargs

        self._ws: websockets.WebSocketClientProtocol | None = None
        self._subs: dict[str, dict] = {}  # request_id -> {route, payload, header}
        self._cursors: dict[str, str] = {}  # request_id -> last message id
        self._pending: dict[str, asyncio.Future] = {}  # request_id -> one-shot reply
        self._incoming: asyncio.Queue = asyncio.Queue()
        self._connected = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._closed = False
        self._error: Exception | None = None

    async def __aenter__(self) -> "XRaptorClient":
        return await self.start()

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def start(self) -> "XRaptorClient":
        """Spawn the background connection loop (idempotent)."""
        if self._task is None:
            self._closed = False
            self._task = asyncio.create_task(self._run())
        return self

    async def _run(self) -> None:
        backoff = self._initial_backoff
        while not self._closed:
            try:
                async with websockets.connect(self._uri, **self._connect_kwargs) as ws:
                    self._ws = ws
                    backoff = self._initial_backoff
                    await self._resubscribe()
                    self._connected.set()
                    async for raw in ws:
                        self._handle(raw)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # surface via waiters + debug log
                self._error = error
                logger.debug("xraptor client connection error: %r", error)
            finally:
                self._connected.clear()
                self._ws = None
            if self._closed or not self._reconnect:
                break
            await asyncio.sleep(backoff)
            backoff = min(self._max_backoff, backoff * 2)
        self._closed = True
        self._connected.set()  # unblock any waiters so they can observe close
        self._incoming.put_nowait(_SENTINEL)

    def _handle(self, raw: str | bytes) -> None:
        try:
            data = orjson.loads(raw)
        except orjson.JSONDecodeError:
            logger.warning("dropping malformed server message")
            return
        request_id = data.get("request_id")
        cursor = (data.get("header") or {}).get("cursor")
        if request_id is not None and cursor is not None:
            self._cursors[request_id] = cursor
        future = self._pending.pop(request_id, None)
        if future is not None and not future.done():
            future.set_result(data)
            return
        self._incoming.put_nowait(data)

    async def _ensure_ready(self) -> None:
        await self._connected.wait()
        if self._closed:
            raise ConnectionError(
                f"xraptor client is closed: {self._error!r}"
                if self._error
                else "xraptor client is closed"
            )

    async def _raw_send(
        self,
        request_id: str,
        route: str,
        payload: Any,
        header: dict,
        method: MethodType,
    ) -> None:
        envelope = Request(
            request_id=request_id,
            payload=payload,
            header=header,
            route=route,
            method=method,
        ).json()
        assert self._ws is not None  # guaranteed by _ensure_ready / _resubscribe
        await self._ws.send(envelope)

    async def _send_sub(self, request_id: str) -> None:
        sub = self._subs[request_id]
        header = dict(sub["header"])
        cursor = self._cursors.get(request_id)
        if cursor is not None:
            header["since"] = cursor  # resume from the last message we saw
        await self._raw_send(
            request_id, sub["route"], sub["payload"], header, MethodType.SUB
        )

    async def _resubscribe(self) -> None:
        for request_id in list(self._subs):
            await self._send_sub(request_id)

    async def subscribe(
        self,
        route: str,
        *,
        payload: Any = "",
        header: dict | None = None,
        request_id: str | None = None,
    ) -> str:
        """Open a subscription and remember it for reconnects. Returns its id."""
        request_id = request_id or str(uuid4())
        # Wait for a live connection BEFORE registering, so the connect-time
        # _resubscribe() can't also send this sub and double-subscribe it.
        # Registering and sending below run without an await in between, so a
        # reconnect can't interleave either.
        await self._ensure_ready()
        self._subs[request_id] = {
            "route": route,
            "payload": payload,
            "header": dict(header or {}),
        }
        await self._send_sub(request_id)
        return request_id

    async def unsubscribe(self, request_id: str) -> None:
        """Close a subscription and stop resuming it."""
        sub = self._subs.pop(request_id, None)
        self._cursors.pop(request_id, None)
        if sub and self._connected.is_set():
            with contextlib.suppress(Exception):
                await self._raw_send(
                    request_id,
                    sub["route"],
                    sub["payload"],
                    dict(sub["header"]),
                    MethodType.UNSUB,
                )

    async def request(
        self,
        route: str,
        method: MethodType | str,
        *,
        payload: Any = "",
        header: dict | None = None,
        timeout: float = 10.0,  # noqa: ASYNC109 - public API convenience
    ) -> dict:
        """Send a one-shot request (GET/POST/PUT) and await its response."""
        if isinstance(method, str):
            method = MethodType[method.upper()]
        request_id = str(uuid4())
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._ensure_ready()
            await self._raw_send(request_id, route, payload, dict(header or {}), method)
            result: dict = await asyncio.wait_for(future, timeout)
            return result
        finally:
            self._pending.pop(request_id, None)

    async def messages(self) -> AsyncIterator[dict]:
        """Yield server messages (subscription deliveries and unmatched replies)."""
        while True:
            item = await self._incoming.get()
            if item is _SENTINEL:
                break
            yield item

    async def close(self) -> None:
        """Stop reconnecting and close the connection."""
        self._closed = True
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._incoming.put_nowait(_SENTINEL)
