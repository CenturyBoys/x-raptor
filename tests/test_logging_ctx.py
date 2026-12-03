import contextlib
import logging
from types import SimpleNamespace

import pytest

from tests.stub import StubWS
from xraptor import Request
from xraptor.connection import Connection
from xraptor.domain.methods import MethodType
from xraptor.logging_ctx import request_logger
from xraptor.server import XRaptor


def test_request_logger_stamps_connection_and_request_context():
    conn = SimpleNamespace(connection_id="c1", remote_ip="1.2.3.4")
    req = SimpleNamespace(request_id="r1", route="/x")
    adapter = request_logger(conn, req)
    assert adapter.extra["connection_id"] == "c1"
    assert adapter.extra["remote_ip"] == "1.2.3.4"
    assert adapter.extra["request_id"] == "r1"
    assert adapter.extra["route"] == "/x"


def test_request_logger_keys_present_without_request():
    adapter = request_logger(None)
    assert adapter.extra["connection_id"] is None
    assert adapter.extra["request_id"] is None  # key present (never KeyErrors)


@pytest.mark.asyncio
async def test_malformed_request_logs_with_connection_context(caplog):
    conn = Connection.from_ws(StubWS())
    with caplog.at_level(logging.WARNING, logger="xraptor"):
        await XRaptor._handle_request("{ not json", conn)
    record = next(r for r in caplog.records if "malformed" in r.getMessage())
    assert record.connection_id == conn.connection_id
    assert record.request_id is None  # no request could be parsed


@pytest.mark.asyncio
async def test_trace_hook_wraps_request_dispatch():
    events = []

    @contextlib.asynccontextmanager
    async def hook(request, connection):
        events.append(("enter", request.route))
        try:
            yield
        finally:
            events.append(("exit", request.route))

    XRaptor.set_trace_hook(hook)
    try:
        conn = Connection.from_ws(StubWS())
        req = Request(
            request_id="r1",
            payload="",
            header={},
            route="/nope",
            method=MethodType.GET,
        )
        await XRaptor._handle_request(req.json(), conn)
    finally:
        XRaptor.set_trace_hook(None)

    assert events == [("enter", "/nope"), ("exit", "/nope")]
