import asyncio
import logging
from dataclasses import dataclass, field
from uuid import uuid4

import witch_doctor
from websockets import WebSocketServerProtocol
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from xraptor.core.codec import DEFAULT_CODEC, Codec, codec_for_subprotocol
from xraptor.core.interfaces import Antenna, ResumableAntenna
from xraptor.domain.request import Request
from xraptor.domain.response import Response
from xraptor.logging_ctx import request_logger

logger = logging.getLogger("xraptor")


@dataclass(slots=True, frozen=True)
class Connection:
    path: str
    connection_hash: int
    remote_ip: str
    ws_server: WebSocketServerProtocol
    connection_id: str
    codec: Codec = DEFAULT_CODEC
    response_receiver: dict = field(default_factory=dict)

    @classmethod
    def from_ws(cls, ws_server: WebSocketServerProtocol):
        # The negotiated subprotocol (set after the handshake) picks the codec;
        # a legacy client negotiates nothing and falls back to JSON.
        subprotocol = getattr(ws_server, "subprotocol", None)
        return cls(
            path=ws_server.path,
            connection_hash=ws_server.__hash__(),  # pylint: disable=C2801
            remote_ip=ws_server.remote_address[0],
            ws_server=ws_server,
            connection_id=str(uuid4()),
            codec=codec_for_subprotocol(subprotocol),
        )

    def register_response_receiver(self, request: Request):
        self.response_receiver.update(
            {
                request.request_id: self.antenna(request=request),
            }
        )

    async def unregister_response_receiver(self, request: Request):
        if request.request_id in self.response_receiver:
            _antenna, _task = self.response_receiver[request.request_id]
            await _antenna.stop_listening()
            _task.cancel()
            del self.response_receiver[request.request_id]

    async def _unregister_all(self):
        _r = [*self.response_receiver]
        for request_id in _r:
            if request_id in self.response_receiver:
                _antenna, _task = self.response_receiver[request_id]
                await _antenna.stop_listening()
                _task.cancel()
                del self.response_receiver[request_id]

    @witch_doctor.WitchDoctor.injection
    def antenna(
        self, request: Request, antenna: Antenna
    ) -> tuple[Antenna, asyncio.Task]:
        async def deliver(data, cursor: str | None):
            """Send one antenna message; raise ConnectionClosed to stop the loop."""
            try:
                if isinstance(data, bytes):
                    data = data.decode()
                # Carry the message id so the client can resume from it later.
                header = {"cursor": cursor} if cursor is not None else {}
                _response = Response.create(
                    request_id=request.request_id,
                    header=header,
                    payload=data,
                    method=request.method,
                )
                await self.ws_server.send(_response.encode(self.codec))
            except ConnectionClosed:
                raise  # client gone; stop delivering instead of spinning forever
            except Exception as error:  # pylint: disable=W0718
                request_logger(self, request).exception(error)

        async def listener():
            try:
                if isinstance(antenna, ResumableAntenna):
                    since = (
                        request.header.get("since")
                        if isinstance(request.header, dict)
                        else None
                    )
                    async for msg_id, data in antenna.subscribe_resumable(
                        request.request_id, since
                    ):
                        await deliver(data, msg_id)
                else:
                    async for data in antenna.subscribe(request.request_id):
                        await deliver(data, None)
            except ConnectionClosed:
                return

        task = asyncio.create_task(listener())
        task.add_done_callback(self._on_listener_done)
        return antenna, task

    @staticmethod
    def _on_listener_done(task: asyncio.Task) -> None:
        # Surface unexpected listener deaths instead of failing silently.
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("antenna listener task failed: %r", error)

    async def close(self, close_code: CloseCode = CloseCode.NORMAL_CLOSURE):
        await self._unregister_all()
        await self.ws_server.close(close_code)
