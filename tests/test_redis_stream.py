from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from xraptor.antenna_implementations.redis_stream import RedisStreamAntenna

_FROM_URL = "xraptor.antenna_implementations.redis_stream.redis.Redis.from_url"


@pytest.fixture(autouse=True)
def _reset():
    RedisStreamAntenna._config = {}
    RedisStreamAntenna._client = None
    yield
    RedisStreamAntenna._config = {}
    RedisStreamAntenna._client = None


@pytest.mark.asyncio
async def test_post_without_config_raises():
    with pytest.raises(ValueError):
        await RedisStreamAntenna().post("chan", "msg")


@pytest.mark.asyncio
async def test_post_xadds_with_bounded_maxlen():
    RedisStreamAntenna.set_config({"url": "redis://localhost:6379/0", "maxlen": 50})
    client = MagicMock()
    client.xadd = AsyncMock()
    with patch(_FROM_URL, return_value=client):
        await RedisStreamAntenna().post("chan", "hello")
    client.xadd.assert_awaited_once()
    args, kwargs = client.xadd.call_args
    assert args[0] == "chan"
    assert kwargs["maxlen"] == 50
    assert kwargs["approximate"] is True


@pytest.mark.asyncio
async def test_post_defaults_maxlen_to_1000():
    RedisStreamAntenna.set_config({"url": "redis://localhost:6379/0"})
    client = MagicMock()
    client.xadd = AsyncMock()
    with patch(_FROM_URL, return_value=client):
        await RedisStreamAntenna().post("chan", "x")
    assert client.xadd.call_args.kwargs["maxlen"] == 1000


@pytest.mark.asyncio
async def test_fresh_subscribe_reads_from_dollar_and_yields_decoded():
    RedisStreamAntenna.set_config({"url": "redis://localhost:6379/0"})
    client = MagicMock()
    client.xread = AsyncMock(
        return_value=[
            [b"chan", [(b"5-0", {b"d": b"hello"}), (b"6-0", {b"d": b"world"})]]
        ]
    )
    with patch(_FROM_URL, return_value=client):
        agen = RedisStreamAntenna().subscribe_resumable("chan")
        got = []
        async for item in agen:
            got.append(item)
            if len(got) == 2:
                break
        await agen.aclose()

    assert got == [("5-0", "hello"), ("6-0", "world")]
    # fresh subscription tails only new entries
    assert client.xread.call_args.args[0] == {"chan": "$"}


@pytest.mark.asyncio
async def test_resume_reads_from_since_cursor():
    RedisStreamAntenna.set_config({"url": "redis://localhost:6379/0"})
    client = MagicMock()
    client.xread = AsyncMock(return_value=[[b"chan", [(b"8-0", {b"d": b"back"})]]])
    with patch(_FROM_URL, return_value=client):
        agen = RedisStreamAntenna().subscribe_resumable("chan", since="7-0")
        got = [item async for item in _take(agen, 1)]
        await agen.aclose()

    assert got == [("8-0", "back")]
    assert client.xread.call_args.args[0] == {"chan": "7-0"}  # replay after cursor


@pytest.mark.asyncio
async def test_is_alive_always_true():
    assert await RedisStreamAntenna().is_alive("chan") is True


@pytest.mark.asyncio
async def test_set_config_resets_client():
    RedisStreamAntenna.set_config({"url": "redis://a:6379/0"})
    client = MagicMock()
    client.xadd = AsyncMock()
    with patch(_FROM_URL, return_value=client) as mock_from_url:
        await RedisStreamAntenna().post("chan", "m")
        RedisStreamAntenna.set_config({"url": "redis://b:6379/0"})
        await RedisStreamAntenna().post("chan", "m")
    assert mock_from_url.call_count == 2


async def _take(agen, n):
    count = 0
    async for item in agen:
        yield item
        count += 1
        if count >= n:
            return
