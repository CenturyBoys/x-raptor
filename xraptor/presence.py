"""Presence: who is currently in a channel / Broadcast room.

A :class:`Presence` store tracks the members of a channel plus optional metadata,
so you can render "online" lists or typing indicators. Call it from your ``sub``
and ``unsub`` handlers (the way you call :class:`~xraptor.Broadcast`).

Backends:

- :class:`MemoryPresence` — in-process, single process, **no expiry** (dev only).
- :class:`RedisPresence` — Redis-backed and cross-instance; members carry a TTL
  refreshed by :meth:`~Presence.heartbeat`, so a client that disconnects without
  an explicit ``leave`` is pruned once its TTL lapses (``redis_version`` extra).

Join/leave *events* are not a built-in bus — publish them yourself by ``post``-ing
to an antenna channel from your handlers when presence changes.
"""

import time
from abc import ABC, abstractmethod
from typing import Any, ClassVar, TypedDict

import orjson


class Presence(ABC):
    """Abstract presence store keyed by channel."""

    @abstractmethod
    async def join(self, channel: str, member: str, meta: dict | None = None) -> None:
        """Add ``member`` to ``channel`` with optional metadata."""

    @abstractmethod
    async def leave(self, channel: str, member: str) -> None:
        """Remove ``member`` from ``channel``."""

    @abstractmethod
    async def heartbeat(self, channel: str, member: str) -> None:
        """Refresh ``member``'s liveness (extends its TTL on TTL backends)."""

    @abstractmethod
    async def members(self, channel: str) -> dict[str, Any]:
        """Return ``{member: meta}`` for everyone currently in ``channel``."""


class MemoryPresence(Presence):
    """In-process presence (single process, no TTL). Not for production."""

    _rooms: ClassVar[dict[str, dict[str, Any]]] = {}

    async def join(self, channel: str, member: str, meta: dict | None = None) -> None:
        self._rooms.setdefault(channel, {})[member] = meta or {}

    async def leave(self, channel: str, member: str) -> None:
        room = self._rooms.get(channel)
        if room is not None:
            room.pop(member, None)
            if not room:
                self._rooms.pop(channel, None)

    async def heartbeat(self, channel: str, member: str) -> None:
        # No TTL in memory; liveness is managed by explicit join/leave.
        return None

    async def members(self, channel: str) -> dict[str, Any]:
        return dict(self._rooms.get(channel, {}))


class ConfigPresence(TypedDict, total=False):
    """Config shape for RedisPresence (passed to set_config).

    ``url`` is required. ``ttl`` is the seconds a member stays present without a
    heartbeat (default 30).
    """

    url: str
    ttl: float


class RedisPresence(Presence):
    """Redis-backed, cross-instance presence with per-member TTL.

    Membership lives in a sorted set scored by expiry timestamp; metadata in a
    companion hash. :meth:`members` prunes expired entries on read, and
    :meth:`heartbeat` pushes the expiry forward — so an ungraceful disconnect is
    cleaned up once the TTL lapses.
    """

    _config: ClassVar[dict] = {}
    _client: ClassVar[Any] = None

    @classmethod
    def set_config(cls, config: dict) -> None:
        cls._config = config
        cls._client = None  # re-create with the new config on next use

    @classmethod
    def _get_client(cls) -> Any:
        if cls._client is None:
            import redis.asyncio as redis

            url = cls._config.get("url")
            if not url:
                raise ValueError(
                    "RedisPresence is not configured; call "
                    "RedisPresence.set_config({'url': ...}) before use"
                )
            cls._client = redis.Redis.from_url(url=url)
        return cls._client

    @staticmethod
    def _keys(channel: str) -> tuple[str, str]:
        return f"xraptor:presence:{channel}", f"xraptor:presence:{channel}:meta"

    @staticmethod
    def _decode(value: Any) -> str:
        return value.decode() if isinstance(value, bytes) else value

    def _ttl(self) -> float:
        return float(self._config.get("ttl", 30))

    async def join(self, channel: str, member: str, meta: dict | None = None) -> None:
        client = self._get_client()
        zkey, hkey = self._keys(channel)
        await client.zadd(zkey, {member: time.time() + self._ttl()})
        await client.hset(hkey, member, orjson.dumps(meta or {}))

    async def heartbeat(self, channel: str, member: str) -> None:
        zkey, _hkey = self._keys(channel)
        await self._get_client().zadd(zkey, {member: time.time() + self._ttl()})

    async def leave(self, channel: str, member: str) -> None:
        client = self._get_client()
        zkey, hkey = self._keys(channel)
        await client.zrem(zkey, member)
        await client.hdel(hkey, member)

    async def members(self, channel: str) -> dict[str, Any]:
        client = self._get_client()
        zkey, hkey = self._keys(channel)
        now = time.time()
        # Drop members whose TTL has lapsed (and their metadata).
        expired = await client.zrangebyscore(zkey, "-inf", now)
        if expired:
            await client.hdel(hkey, *expired)
            await client.zrem(zkey, *expired)
        live = await client.zrange(zkey, 0, -1)
        raw_meta = await client.hgetall(hkey)
        result: dict[str, Any] = {}
        for raw_member in live:
            member = self._decode(raw_member)
            meta_bytes = raw_meta.get(raw_member)
            result[member] = orjson.loads(meta_bytes) if meta_bytes else {}
        return result
