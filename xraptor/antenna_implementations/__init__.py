"""
Extras import
"""

from xraptor.antenna_implementations.memory import MemoryAntenna
from xraptor.core.interfaces import Antenna as IAntenna
from xraptor.core.interfaces import ResumableAntenna as IResumableAntenna

__all__ = ["IAntenna", "IResumableAntenna", "MemoryAntenna"]

# Redis edition extra
try:
    import redis.asyncio as redis  # noqa: F401

    from .redis import ConfigAntenna, RedisAntenna
    from .redis_stream import ConfigStreamAntenna, RedisStreamAntenna

    __all__ += [
        "ConfigAntenna",
        "ConfigStreamAntenna",
        "RedisAntenna",
        "RedisStreamAntenna",
    ]
except ImportError:  # pragma: no cover
    pass

# NATS extra
try:
    import nats  # noqa: F401

    from .nats import ConfigNatsAntenna, NatsAntenna

    __all__ += ["ConfigNatsAntenna", "NatsAntenna"]
except ImportError:  # pragma: no cover
    pass
