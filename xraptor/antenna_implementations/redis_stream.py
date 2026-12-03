from collections.abc import AsyncIterator
from typing import ClassVar, TypedDict

import redis.asyncio as redis

from xraptor.core.interfaces import ResumableAntenna

# Field name under which the payload string is stored in each stream entry.
_FIELD = b"d"
# Block for this long (ms) on XREAD so a stopped subscriber can exit promptly.
_BLOCK_MS = 5000


class ConfigStreamAntenna(TypedDict, total=False):
    """Config shape for RedisStreamAntenna (passed to set_config).

    ``url`` is required. ``maxlen`` bounds the retained history per channel
    (approximate XADD trimming); it defaults to 1000.
    """

    url: str
    maxlen: int


class RedisStreamAntenna(ResumableAntenna):
    """Redis **Streams**-backed antenna with bounded history and resume.

    Unlike the Pub/Sub ``RedisAntenna`` (at-most-once), each message is appended
    to a per-channel stream (``XADD``) trimmed to ``maxlen`` entries, and
    delivered with its stream id. A (re)subscriber may pass ``since`` to replay
    everything produced after that id before tailing live — so a client that
    briefly disconnects can catch up.

    Like NATS, Streams expose no per-channel subscriber count, so ``is_alive``
    always returns ``True``; ``Broadcast`` member pruning relies on the
    connection layer (websocket keepalive + disconnect) for this backend.
    """

    _config: ClassVar[dict] = {}
    _client: ClassVar["redis.Redis | None"] = None

    def __init__(self) -> None:
        self._running = True

    @classmethod
    def _get_client(cls) -> "redis.Redis":
        if cls._client is None:
            url = cls._config.get("url")
            if not url:
                raise ValueError(
                    "RedisStreamAntenna is not configured; call "
                    "RedisStreamAntenna.set_config({'url': ...}) before use"
                )
            cls._client = redis.Redis.from_url(url=url)
        return cls._client

    async def post(self, antenna_id: str, message: str) -> None:
        maxlen = self._config.get("maxlen", 1000)
        await self._get_client().xadd(
            antenna_id, {_FIELD: message}, maxlen=maxlen, approximate=True
        )

    async def subscribe_resumable(
        self, antenna_id: str, since: str | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        client = self._get_client()
        self._running = True
        # "$" => only messages added after this call; an explicit id => replay
        # everything after it (history) and then keep tailing.
        last_id = since if since else "$"
        while self._running:
            response = await client.xread({antenna_id: last_id}, block=_BLOCK_MS)
            if not response:
                continue  # block timed out; re-check _running and keep tailing
            _stream, entries = response[0]
            for entry_id, fields in entries:
                eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
                last_id = eid
                data = fields.get(_FIELD, fields.get("d"))
                if isinstance(data, bytes):
                    data = data.decode()
                yield eid, data

    async def stop_listening(self) -> None:
        self._running = False

    async def is_alive(self, antenna_id: str) -> bool:
        # Streams have no per-channel subscriber count; see the class docstring.
        return True

    @classmethod
    def set_config(cls, config: dict) -> None:
        cls._config = config
        cls._client = None  # re-create the client with the new config on next use
