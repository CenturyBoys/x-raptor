from unittest.mock import AsyncMock, MagicMock, patch

import orjson
import pytest

from xraptor.presence import MemoryPresence, RedisPresence

_FROM_URL = "redis.asyncio.Redis.from_url"


@pytest.fixture(autouse=True)
def _reset():
    MemoryPresence._rooms = {}
    RedisPresence._config = {}
    RedisPresence._client = None
    yield
    MemoryPresence._rooms = {}
    RedisPresence._config = {}
    RedisPresence._client = None


# ----------------------------- MemoryPresence -----------------------------


@pytest.mark.asyncio
async def test_memory_join_members_and_meta():
    p = MemoryPresence()
    await p.join("room", "alice", {"role": "admin"})
    await p.join("room", "bob")
    assert await p.members("room") == {"alice": {"role": "admin"}, "bob": {}}


@pytest.mark.asyncio
async def test_memory_leave_prunes_empty_room():
    p = MemoryPresence()
    await p.join("room", "alice")
    await p.leave("room", "alice")
    assert await p.members("room") == {}
    assert "room" not in MemoryPresence._rooms  # empty room dropped


@pytest.mark.asyncio
async def test_memory_members_is_a_copy():
    p = MemoryPresence()
    await p.join("room", "alice")
    snapshot = await p.members("room")
    snapshot["bob"] = {}  # mutating the snapshot must not affect the store
    assert "bob" not in await p.members("room")


@pytest.mark.asyncio
async def test_memory_heartbeat_is_noop():
    p = MemoryPresence()
    await p.join("room", "alice")
    await p.heartbeat("room", "alice")  # no error, no change
    assert "alice" in await p.members("room")


# ----------------------------- RedisPresence ------------------------------


def _client() -> MagicMock:
    client = MagicMock()
    client.zadd = AsyncMock()
    client.hset = AsyncMock()
    client.zrem = AsyncMock()
    client.hdel = AsyncMock()
    client.zrangebyscore = AsyncMock(return_value=[])
    client.zrange = AsyncMock(return_value=[])
    client.hgetall = AsyncMock(return_value={})
    return client


@pytest.mark.asyncio
async def test_redis_not_configured_raises():
    with pytest.raises(ValueError):
        await RedisPresence().join("room", "alice")


@pytest.mark.asyncio
async def test_redis_join_writes_zset_and_meta():
    RedisPresence.set_config({"url": "redis://localhost:6379/0", "ttl": 30})
    client = _client()
    with patch(_FROM_URL, return_value=client):
        await RedisPresence().join("room", "alice", {"role": "admin"})
    zkey, hkey = RedisPresence._keys("room")
    # scored by an expiry in the future
    member, score = next(iter(client.zadd.call_args.args[1].items()))
    assert member == "alice" and score > 0
    client.hset.assert_awaited_once()
    assert client.hset.call_args.args[0] == hkey
    assert orjson.loads(client.hset.call_args.args[2]) == {"role": "admin"}


@pytest.mark.asyncio
async def test_redis_heartbeat_refreshes_score():
    RedisPresence.set_config({"url": "redis://localhost:6379/0"})
    client = _client()
    with patch(_FROM_URL, return_value=client):
        await RedisPresence().heartbeat("room", "alice")
    client.zadd.assert_awaited_once()


@pytest.mark.asyncio
async def test_redis_leave_removes_member():
    RedisPresence.set_config({"url": "redis://localhost:6379/0"})
    client = _client()
    with patch(_FROM_URL, return_value=client):
        await RedisPresence().leave("room", "alice")
    client.zrem.assert_awaited_once()
    client.hdel.assert_awaited_once()


@pytest.mark.asyncio
async def test_redis_members_prunes_expired_and_decodes_meta():
    RedisPresence.set_config({"url": "redis://localhost:6379/0"})
    client = _client()
    client.zrangebyscore = AsyncMock(return_value=[b"ghost"])  # expired
    client.zrange = AsyncMock(return_value=[b"alice", b"bob"])  # live
    client.hgetall = AsyncMock(
        return_value={b"alice": orjson.dumps({"role": "admin"}), b"bob": b"{}"}
    )
    with patch(_FROM_URL, return_value=client):
        members = await RedisPresence().members("room")
    # expired member is pruned from both the zset and the meta hash
    client.hdel.assert_awaited_once()
    client.zrem.assert_awaited_once()
    assert members == {"alice": {"role": "admin"}, "bob": {}}
