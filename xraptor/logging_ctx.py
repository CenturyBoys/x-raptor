"""Structured logging context for connections and requests.

:func:`request_logger` returns a ``LoggerAdapter`` that stamps every record with
``connection_id``, ``remote_ip`` and (when a request is in scope) ``request_id``
and ``route``, so operators can correlate a log line with a connection/request.
The keys are always present (``None`` when unknown), so a formatter that
references them never raises.
"""

import logging
from typing import TYPE_CHECKING, Any

logger = logging.getLogger("xraptor")

if TYPE_CHECKING:
    from xraptor.connection import Connection
    from xraptor.domain.request import Request


def request_logger(
    connection: "Connection | None" = None, request: "Request | None" = None
) -> logging.LoggerAdapter:
    """Return a logger whose records carry connection/request context."""
    extra: dict[str, Any] = {
        "connection_id": getattr(connection, "connection_id", None),
        "remote_ip": getattr(connection, "remote_ip", None),
        "request_id": request.request_id if request is not None else None,
        "route": request.route if request is not None else None,
    }
    return logging.LoggerAdapter(logger, extra)
