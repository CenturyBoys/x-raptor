"""Per-connection rate limiting, usable as middleware.

A :class:`RateLimiter` holds one token bucket per connection: a connection gets
``max_messages`` tokens that refill continuously over ``window_seconds``. Each
inbound message spends one token; when the bucket is empty the message is
throttled — the middleware short-circuits with a rate-limit ``Response`` and the
``xraptor_rate_limited_total`` metric is incremented.

Rate limiting is **off by default**; opt in by registering a limiter::

    limiter = xraptor.RateLimiter(max_messages=100, window_seconds=60)
    limiter.register(priority=0)  # runs before other middlewares/handlers
"""

import logging
import time
from collections.abc import Awaitable, Callable

from xraptor.connection import Connection
from xraptor.domain.request import Request
from xraptor.domain.response import Response

logger = logging.getLogger("xraptor")

# Drop idle buckets every N checks to bound memory under connection churn.
_PRUNE_EVERY = 10_000

Middleware = Callable[[Request, Connection], Awaitable[Response | None]]


class RateLimiter:
    """Token-bucket rate limiter keyed per connection."""

    def __init__(self, max_messages: int, window_seconds: float = 1.0) -> None:
        """
        :param max_messages: bucket capacity (burst) and the number of messages
            allowed per window; must be >= 1.
        :param window_seconds: time over which a full bucket refills; must be > 0.
        """
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self._capacity = float(max_messages)
        self._window = float(window_seconds)
        self._rate = self._capacity / self._window  # tokens per second
        # key -> (tokens, last_seen_monotonic)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._checks = 0

    def allow(self, key: str) -> bool:
        """Consume a token for ``key``; return False if the bucket is empty."""
        now = time.monotonic()
        tokens, last = self._buckets.get(key, (self._capacity, now))
        tokens = min(self._capacity, tokens + (now - last) * self._rate)

        self._checks += 1
        if self._checks % _PRUNE_EVERY == 0:
            self._prune(now)

        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return False
        self._buckets[key] = (tokens - 1.0, now)
        return True

    def _prune(self, now: float) -> None:
        # A bucket idle longer than the window would refill to full anyway, so
        # dropping it is lossless and keeps memory bounded for churny clients.
        stale = [
            key for key, (_, last) in self._buckets.items() if now - last > self._window
        ]
        for key in stale:
            del self._buckets[key]

    def as_middleware(self) -> Middleware:
        """Return an xraptor middleware enforcing this limiter per connection."""

        async def _rate_limit_middleware(
            request: Request, connection: Connection
        ) -> Response | None:
            if self.allow(connection.connection_id):
                return None
            # Lazy import avoids an import cycle (server imports connection).
            from xraptor.server import XRaptor

            XRaptor.get_metrics().rate_limited_total += 1
            logger.debug(
                "rate limited connection %s on %s",
                connection.connection_id,
                request.route,
            )
            return Response.create(
                request_id=request.request_id,
                header={"retry_after": round(self._window / self._capacity, 3)},
                payload={"error": "rate limited"},
                method=request.method,
            )

        return _rate_limit_middleware

    def register(self, priority: int, pattern: str | None = None) -> Middleware:
        """Register this limiter as an xraptor middleware and return it."""
        from xraptor.server import XRaptor

        middleware = self.as_middleware()
        XRaptor.middleware(priority=priority, pattern=pattern)(middleware)
        return middleware
