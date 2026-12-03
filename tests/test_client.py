"""End-to-end tests for XRaptorClient against a real in-process server."""

import asyncio
from collections.abc import AsyncIterator
from typing import ClassVar

import pytest
import pytest_asyncio

import xraptor
from xraptor.antenna_implementations.memory import MemoryAntenna
from xraptor.client import XRaptorClient
from xraptor.core.interfaces import ResumableAntenna


@xraptor.XRaptor.register("/client_echo").as_get
async def _echo(request: xraptor.Request) -> xraptor.Response:
    return xraptor.Response.create(
        request_id=request.request_id,
        header={},
        payload=request.payload,
        method=request.method,
    )


@xraptor.XRaptor.register("/client_stream").as_sub
async def _stream(request: xraptor.Request) -> None:
    return None


@xraptor.XRaptor.register("/client_stream").as_unsub
async def _stream_unsub(request: xraptor.Request) -> None:
    return None


class ResumableMemory(ResumableAntenna):
    """In-memory resumable antenna (test only): assigns ids and replays history."""

    _log: ClassVar[dict[str, list[tuple[str, str]]]] = {}
    _queues: ClassVar[dict[str, list[asyncio.Queue]]] = {}
    seen_since: ClassVar[list[str | None]] = []

    def __init__(self) -> None:
        self._running = True

    @classmethod
    def reset(cls) -> None:
        cls._log = {}
        cls._queues = {}
        cls.seen_since = []

    async def post(self, antenna_id: str, message: str) -> None:
        log = self._log.setdefault(antenna_id, [])
        msg_id = str(len(log) + 1)
        log.append((msg_id, message))
        for queue in list(self._queues.get(antenna_id, [])):
            queue.put_nowait((msg_id, message))

    async def subscribe_resumable(
        self, antenna_id: str, since: str | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        self._running = True
        self.seen_since.append(since)
        queue: asyncio.Queue = asyncio.Queue()
        history = list(self._log.get(antenna_id, []))
        self._queues.setdefault(antenna_id, []).append(queue)
        try:
            if since is not None:
                for msg_id, data in history:
                    if int(msg_id) > int(since):
                        yield msg_id, data
            while self._running:
                yield await queue.get()
        finally:
            self._queues.get(antenna_id, []).remove(queue)

    async def stop_listening(self) -> None:
        self._running = False

    async def is_alive(self, antenna_id: str) -> bool:
        return True

    @classmethod
    def set_config(cls, config: dict) -> None:
        pass


async def _start(antenna):
    xraptor.XRaptor.set_antenna(antenna)
    server = xraptor.XRaptor("localhost", 0)
    server.load_routes()
    task = asyncio.ensure_future(server.serve())
    for _ in range(200):
        if server._server is not None:
            break
        await asyncio.sleep(0.01)
    assert server._server is not None
    port = server._server.sockets[0].getsockname()[1]
    return server, port, task


@pytest_asyncio.fixture
async def memory_server():
    MemoryAntenna._queues.clear()
    MemoryAntenna._subscribers.clear()
    server, port, task = await _start(MemoryAntenna)
    yield port
    server.stop()
    await asyncio.wait_for(task, timeout=2)


@pytest_asyncio.fixture
async def resumable_server():
    ResumableMemory.reset()
    server, port, task = await _start(ResumableMemory)
    yield port
    server.stop()
    await asyncio.wait_for(task, timeout=2)


async def _next(agen, seconds=3):
    return await asyncio.wait_for(agen.__anext__(), seconds)


@pytest.mark.asyncio
async def test_request_round_trip(memory_server):
    async with XRaptorClient(f"ws://localhost:{memory_server}") as client:
        reply = await client.request("/client_echo", "GET", payload={"x": 1})
    assert reply["payload"] == {"x": 1}
    assert reply["request_id"]


@pytest.mark.asyncio
async def test_subscribe_receives_pushed_message(memory_server):
    async with XRaptorClient(f"ws://localhost:{memory_server}") as client:
        rid = await client.subscribe("/client_stream")
        await asyncio.sleep(0.1)  # let the server register the subscription
        await MemoryAntenna().post(rid, "pushed")
        messages = client.messages()
        msg = await _next(messages)
    assert msg["request_id"] == rid
    assert msg["payload"] == "pushed"


@pytest.mark.asyncio
async def test_reconnects_and_resubscribes(memory_server):
    async with XRaptorClient(
        f"ws://localhost:{memory_server}", initial_backoff=0.02, max_backoff=0.05
    ) as client:
        rid = await client.subscribe("/client_stream")
        await asyncio.sleep(0.1)
        messages = client.messages()

        await MemoryAntenna().post(rid, "before")
        assert (await _next(messages))["payload"] == "before"

        # Drop the socket: the client must reconnect and re-send the SUB.
        await client._ws.close()
        for _ in range(100):  # wait for reconnection
            if client._connected.is_set():
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)  # let the re-subscription register

        await MemoryAntenna().post(rid, "after")
        assert (await _next(messages))["payload"] == "after"


@pytest.mark.asyncio
async def test_resume_replays_gap_with_cursor(resumable_server):
    async with XRaptorClient(
        f"ws://localhost:{resumable_server}", initial_backoff=0.02, max_backoff=0.05
    ) as client:
        rid = await client.subscribe("/client_stream", request_id="stable-rid")
        await asyncio.sleep(0.1)
        messages = client.messages()

        # Deliver one live message; the client records its cursor ("1").
        await ResumableMemory().post(rid, "m1")
        first = await _next(messages)
        assert first["payload"] == "m1"
        assert first["header"]["cursor"] == "1"

        # Produce a message while the client is disconnected (the gap).
        await client._ws.close()
        await asyncio.sleep(0.05)
        await ResumableMemory().post(rid, "m2")

        for _ in range(100):  # wait for reconnection + resume
            if client._connected.is_set():
                break
            await asyncio.sleep(0.02)

        # On resume the gap message is replayed from the stored cursor.
        second = await _next(messages)
        assert second["payload"] == "m2"
        assert second["header"]["cursor"] == "2"

    # The reconnect carried since="1" (the last cursor seen before the drop).
    assert "1" in ResumableMemory.seen_since
