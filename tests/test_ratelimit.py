from types import SimpleNamespace

import pytest

import xraptor
from xraptor import RateLimiter, Request
from xraptor.domain.methods import MethodType
from xraptor.server import XRaptor


@pytest.fixture(autouse=True)
def _clear_middlewares():
    XRaptor._middlewares = []
    yield
    XRaptor._middlewares = []


def _req() -> Request:
    return Request(
        request_id="r1", payload="", header={}, route="/x", method=MethodType.GET
    )


def test_invalid_config():
    with pytest.raises(ValueError, match="max_messages"):
        RateLimiter(max_messages=0)
    with pytest.raises(ValueError, match="window_seconds"):
        RateLimiter(max_messages=1, window_seconds=0)


def test_allow_up_to_capacity_then_denies(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("xraptor.ratelimit.time.monotonic", lambda: now[0])
    limiter = RateLimiter(max_messages=3, window_seconds=100)

    assert [limiter.allow("k") for _ in range(3)] == [True, True, True]
    assert limiter.allow("k") is False  # bucket empty


def test_refills_over_time(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("xraptor.ratelimit.time.monotonic", lambda: now[0])
    limiter = RateLimiter(max_messages=2, window_seconds=10)

    assert limiter.allow("k") and limiter.allow("k")
    assert limiter.allow("k") is False
    now[0] += 10  # a full window elapses -> bucket refills
    assert limiter.allow("k") is True


def test_buckets_are_per_key(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("xraptor.ratelimit.time.monotonic", lambda: now[0])
    limiter = RateLimiter(max_messages=1, window_seconds=100)

    assert limiter.allow("a") is True
    assert limiter.allow("a") is False
    assert limiter.allow("b") is True  # independent bucket


def test_prune_drops_idle_buckets():
    limiter = RateLimiter(max_messages=1, window_seconds=5)
    limiter._buckets = {"old": (0.0, 100.0), "fresh": (0.0, 199.0)}
    limiter._prune(now=200.0)  # old idle 100s > window, fresh idle 1s
    assert "old" not in limiter._buckets
    assert "fresh" in limiter._buckets


@pytest.mark.asyncio
async def test_middleware_allows_then_throttles(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("xraptor.ratelimit.time.monotonic", lambda: now[0])
    XRaptor._metrics = xraptor.Metrics()
    limiter = RateLimiter(max_messages=1, window_seconds=100)
    mw = limiter.as_middleware()
    conn = SimpleNamespace(connection_id="c1")

    assert await mw(_req(), conn) is None  # first allowed
    throttled = await mw(_req(), conn)
    assert isinstance(throttled, xraptor.Response)
    assert throttled.payload == {"error": "rate limited"}
    assert "retry_after" in throttled.header
    assert XRaptor.get_metrics().rate_limited_total == 1


def test_register_installs_middleware():
    limiter = RateLimiter(max_messages=5, window_seconds=1)
    limiter.register(priority=0)
    assert len(XRaptor._middlewares) == 1
    assert XRaptor._middlewares[0].priority == 0
