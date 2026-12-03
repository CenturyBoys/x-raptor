import asyncio
import contextlib
import logging
import re
import signal
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from http import HTTPStatus
from typing import ClassVar, Self
from uuid import uuid4

import orjson
import websockets
import witch_doctor
from websockets import serve
from websockets.frames import CloseCode

from xraptor.connection import Connection
from xraptor.core.codec import available_subprotocols
from xraptor.core.interfaces import Antenna
from xraptor.domain.methods import MethodType
from xraptor.domain.response import Response
from xraptor.domain.route import Route
from xraptor.logging_ctx import request_logger
from xraptor.observability import Metrics

from .domain.request import Request

logger = logging.getLogger("xraptor")

#: A tracing hook receives ``(request, connection)`` and returns an async context
#: manager wrapping the request dispatch (e.g. an OpenTelemetry span).
TraceHook = Callable[["Request", "Connection"], AbstractAsyncContextManager]


@contextlib.asynccontextmanager
async def _null_span():
    """No-op async context manager used when no trace hook is set."""
    yield


@dataclass
class MiddlewareConfig:
    priority: int
    pattern: re.Pattern | None
    func: Callable[["Request", "Connection"], Awaitable["Response | None"]]


class XRaptor:
    _routes: ClassVar[list[Route]] = []
    _map: ClassVar[dict] = {}
    _antenna_cls: ClassVar[type[Antenna] | None] = None
    _middlewares: ClassVar[list[MiddlewareConfig]] = []
    _metrics: ClassVar[Metrics] = Metrics()
    _trace_hook: ClassVar[TraceHook | None] = None

    def __init__(
        self,
        ip_address: str,
        port: int,
        *,
        max_size: int | None = 2**20,
        max_queue: int | None = 32,
        ping_interval: float | None = 20,
        ping_timeout: float | None = 20,
        origins: Sequence[str | None] | None = None,
        health_path: str | None = "/health",
        metrics_path: str | None = "/metrics",
    ):
        """
        :param max_size: max inbound message size in bytes (DoS guard; None disables)
        :param max_queue: max buffered inbound messages per connection (backpressure)
        :param ping_interval: keepalive ping interval in seconds (None disables)
        :param ping_timeout: keepalive ping timeout in seconds
        :param origins: allowlist of acceptable ``Origin`` header values; a
            connection whose Origin is not listed is rejected during the handshake
            (HTTP 403). ``None`` (default) accepts any origin — insecure for
            browser-facing servers. Include ``None`` in the list to also accept
            clients that send no Origin header (e.g. non-browser clients).
        :param health_path: HTTP path serving a JSON health check (None disables)
        :param metrics_path: HTTP path serving Prometheus metrics (None disables)
        """
        self._ip = ip_address
        self._port = port
        self._server = None
        self._stop_event: asyncio.Event | None = None
        self._health_path = health_path
        self._metrics_path = metrics_path
        self._serve_options: dict = {
            "max_size": max_size,
            "max_queue": max_queue,
            "ping_interval": ping_interval,
            "ping_timeout": ping_timeout,
            "origins": origins,
        }

    @classmethod
    def set_antenna(cls, antenna: type[Antenna]):
        """
        set new antenna implementation
        :param antenna: class that implements all Antenna methods
        :return:
        """
        cls._antenna_cls = antenna
        cls._load_oic()

    @classmethod
    def _load_oic(cls):
        """
        load oic container with the registered antenna implementation
        :return:
        """
        if cls._antenna_cls is None or not issubclass(cls._antenna_cls, Antenna):
            raise TypeError(f"antenna is not subtype of {Antenna}")
        _container_name = str(uuid4())
        container = witch_doctor.WitchDoctor.container(_container_name)
        container(
            Antenna,
            cls._antenna_cls,
            witch_doctor.InjectionType.FACTORY,
        )
        witch_doctor.WitchDoctor.load_container(_container_name)

    @classmethod
    def get_antenna(cls) -> Antenna:
        """
        return the current antenna implementation
        :return: Antenna object instance
        """
        # witch_doctor não tem stubs; a injeção retorna Any em tempo de type-check
        return cls._get_antenna()  # type: ignore[no-any-return]  # pylint: disable=E1120

    @classmethod
    @witch_doctor.WitchDoctor.injection
    def _get_antenna(cls, antenna: Antenna) -> Antenna:
        return antenna

    def load_routes(self) -> Self:
        """
        load all registered routes on server
        :return:
        """
        _ = [self._map.update(r.get_match_map()) for r in self._routes]
        self._load_oic()
        return self

    async def serve(self):
        """
        start serve until stop() is called (or SIGTERM/SIGINT is received),
        then shut down gracefully closing the server and its connections.
        :return:
        """
        self._stop_event = asyncio.Event()
        XRaptor._metrics = Metrics()  # reset counters/uptime for this run
        async with serve(
            self._watch,
            self._ip,
            self._port,
            process_request=self._process_request,
            # Advertise one subprotocol per registered codec (JSON always, plus
            # msgpack when the extra is installed). websockets' default
            # negotiation picks a common one or none (-> JSON for legacy clients).
            subprotocols=available_subprotocols(),
            **self._serve_options,
        ) as server:
            self._server = server
            self._install_signal_handlers()
            await self._stop_event.wait()

    async def _process_request(self, path: str, request_headers):
        """Serve the health/metrics HTTP endpoints before the WebSocket handshake.

        Returning a response tuple short-circuits the upgrade; returning None lets
        the connection proceed as a normal WebSocket.
        """
        route = path.split("?", 1)[0]
        if self._health_path is not None and route == self._health_path:
            body = orjson.dumps(XRaptor._metrics.health())
            return HTTPStatus.OK, [("Content-Type", "application/json")], body
        if self._metrics_path is not None and route == self._metrics_path:
            body = XRaptor._metrics.prometheus().encode()
            headers = [("Content-Type", "text/plain; version=0.0.4; charset=utf-8")]
            return HTTPStatus.OK, headers, body
        return None

    @classmethod
    def get_metrics(cls) -> Metrics:
        """Return the live server metrics (connections, requests, errors, uptime)."""
        return cls._metrics

    @classmethod
    def set_trace_hook(cls, hook: TraceHook | None) -> None:
        """Install a tracing hook wrapping each request dispatch.

        ``hook(request, connection)`` must return an async context manager (e.g.
        one that starts/ends an OpenTelemetry span). Pass ``None`` to disable.
        Tracing is off by default and has no hard dependency.
        """
        cls._trace_hook = hook

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.stop)
            except (NotImplementedError, RuntimeError):
                # signal handlers may be unavailable (e.g. Windows, non-main thread)
                logger.debug("could not install signal handler for %s", sig)

    def stop(self) -> None:
        """Signal the serve() loop to shut down gracefully."""
        if self._stop_event is not None:
            self._stop_event.set()

    def run(self) -> None:
        """
        Convenience entrypoint: run serve() on uvloop when it is installed
        (the `uvloop` extra), otherwise fall back to the stdlib asyncio loop.
        Call this instead of asyncio.run(server.serve()).
        """
        try:
            import uvloop
        except ImportError:
            asyncio.run(self.serve())
        else:
            uvloop.run(self.serve())

    @classmethod
    def register(cls, name: str) -> Route:
        """
        register a route by name and return a Route instance that allow you to register
        as one of possible route types
        :param name: route name
        :return:
        """
        # Route is a singleton per name (meeseeks.OnlyOne), so re-registering the
        # same path returns the same object — avoid appending duplicates.
        _route = Route(name)
        if _route not in cls._routes:
            cls._routes.append(_route)
        return _route

    @classmethod
    def route_matcher(
        cls, method: MethodType, name: str
    ) -> Callable[..., Awaitable[Response | None]] | None:
        """
        will return the registered async callback for the giving method and route name if registered
        :param method: on of the allowed MethodType
        :param name: route name
        :return:
        """
        key = f"{name}:{method.value}"
        return cls._map.get(key)

    @classmethod
    def middleware(cls, priority: int, pattern: str | None = None):
        """
        Decorator to register a middleware function.
        :param priority: execution order (lower runs first), must be unique
        :param pattern: optional regex pattern to match routes (None = all routes)
        :return: decorator
        """

        def decorator(
            func: Callable[[Request, Connection], Awaitable[Response | None]],
        ):
            for mw in cls._middlewares:
                if mw.priority == priority:
                    raise ValueError(
                        f"Middleware priority {priority} already registered"
                    )

            try:
                compiled_pattern = re.compile(pattern) if pattern else None
            except re.error as error:
                raise ValueError(
                    f"invalid middleware pattern {pattern!r}: {error}"
                ) from error
            cls._middlewares.append(
                MiddlewareConfig(
                    priority=priority,
                    pattern=compiled_pattern,
                    func=func,
                )
            )
            cls._middlewares.sort(key=lambda m: m.priority)
            return func

        return decorator

    @classmethod
    async def _run_middlewares(
        cls, request: Request, connection: Connection
    ) -> Response | None:
        """
        Execute all matching middlewares sequentially by priority.
        :return: Response if short-circuited, None to continue to handler
        """
        for mw in cls._middlewares:
            if mw.pattern is not None and not mw.pattern.match(request.route):
                continue
            result = await mw.func(request, connection)
            if result is not None:
                if not isinstance(result, Response):
                    raise TypeError(
                        f"Middleware must return Response or None, "
                        f"got {type(result)}"
                    )
                return result
        return None

    @staticmethod
    async def _watch(websocket: websockets.WebSocketServerProtocol):
        connection = Connection.from_ws(websocket)
        XRaptor._metrics.connections_total += 1
        XRaptor._metrics.connections_active += 1
        close_code: CloseCode = CloseCode.NORMAL_CLOSURE
        clog = request_logger(connection)
        try:
            async for message in connection.ws_server:
                await XRaptor._handle_request(message, connection)
        except websockets.exceptions.ConnectionClosed:
            # expected when a client disconnects — not an error, no traceback
            clog.debug("connection closed by peer")
            close_code = CloseCode.GOING_AWAY
        except websockets.exceptions.InvalidHandshake as error:
            clog.exception(error)
            close_code = CloseCode.TLS_HANDSHAKE
        except websockets.exceptions.WebSocketException as error:
            clog.exception(error)
            close_code = CloseCode.PROTOCOL_ERROR
        except Exception as error:  # pylint: disable=W0718
            clog.exception(error)
            close_code = CloseCode.ABNORMAL_CLOSURE
        finally:
            XRaptor._metrics.connections_active -= 1
            await connection.close(close_code=close_code)
            del connection

    @staticmethod
    async def _handle_request(message: str | bytes, connection: Connection):
        try:
            request = Request.from_wire(message, connection.codec)
        except ValueError as error:
            # client-side malformed input — drop it without a server-side traceback
            XRaptor._metrics.request_errors_total += 1
            request_logger(connection).warning("dropping malformed request: %s", error)
            return

        XRaptor._metrics.requests_total += 1
        rlog = request_logger(connection, request)
        hook = XRaptor._trace_hook
        span = hook(request, connection) if hook is not None else _null_span()
        try:
            async with span:
                middleware_result = await XRaptor._run_middlewares(request, connection)
                if middleware_result is not None:
                    await connection.ws_server.send(
                        middleware_result.encode(connection.codec)
                    )
                    return

                result = None
                if func := XRaptor.route_matcher(request.method, request.route):
                    if request.method in (
                        MethodType.GET,
                        MethodType.POST,
                        MethodType.PUT,
                    ):
                        result = await func(request)
                    if request.method == MethodType.SUB:
                        result = await XRaptor._subscribe(request, connection, func)
                    if request.method == MethodType.UNSUB:
                        result = await func(request)
                        await connection.unregister_response_receiver(request)
                    if result is not None:
                        await connection.ws_server.send(result.encode(connection.codec))
                    return
                await connection.ws_server.send(
                    Response.create(
                        request_id=request.request_id,
                        header={},
                        payload='{"message": "Not registered"}',
                        method=request.method,
                    ).encode(connection.codec)
                )
        except Exception as error:  # pylint: disable=W0718
            XRaptor._metrics.request_errors_total += 1
            rlog.exception(error)
            _response = Response.create(
                request_id=request.request_id,
                header={},
                payload='{"message": "fail"}',
                method=request.method,
            )
            await connection.ws_server.send(_response.encode(connection.codec))

    @staticmethod
    async def _subscribe(
        request: Request,
        connection: Connection,
        func: Callable[[Request], Awaitable[Response | None]],
    ) -> Response | None:
        try:
            connection.register_response_receiver(request)
            return await func(request)
        except Exception as error:  # pylint: disable=W0718
            request_logger(connection, request).exception(error)
            await connection.unregister_response_receiver(request)
            return None
