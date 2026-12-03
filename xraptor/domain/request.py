from dataclasses import dataclass
from typing import Any

from xraptor.core.codec import DEFAULT_CODEC, Codec
from xraptor.domain.methods import MethodType


@dataclass(slots=True, frozen=True)
class Request:
    request_id: str
    payload: Any
    header: dict
    route: str
    method: MethodType

    def __post_init__(self):
        # Explicit raises (not asserts): asserts are stripped under `python -O`,
        # which would silently disable input validation in production.
        if not isinstance(self.request_id, str):
            raise TypeError(f"request_id is not of type {str}")
        # `payload` is intentionally untyped (Any): it may be a plain string or
        # any codec-serializable structure (dict/list/...). Structured payloads
        # are encoded once by the codec instead of being double-encoded as an
        # escaped JSON string inside the envelope.
        if not isinstance(self.header, dict):
            raise TypeError(f"header is not of type {dict}")
        if not isinstance(self.route, str):
            raise TypeError(f"route is not of type {str}")
        if not isinstance(self.method, MethodType):
            raise TypeError(f"method is not of type {MethodType}")

    def _envelope(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "payload": self.payload,
            "header": self.header,
            "route": self.route,
            "method": self.method.value,
        }

    def encode(self, codec: Codec = DEFAULT_CODEC) -> str | bytes:
        """Serialize to the wire using ``codec`` (text or binary frame)."""
        return codec.encode(self._envelope())

    def json(self) -> str:
        """Return a JSON string representation (back-compat shortcut)."""
        return DEFAULT_CODEC.encode(self._envelope())  # type: ignore[return-value]

    @classmethod
    def from_wire(cls, data: str | bytes, codec: Codec = DEFAULT_CODEC):
        """Decode a wire message with ``codec`` into a valid Request.

        :raises ValueError: if the message is not a well-formed request.
        """
        try:
            message_data = codec.decode(data)
        except Exception as error:  # any codec decode failure -> uniform ValueError
            raise ValueError(f"malformed request: {error}") from error
        return cls._from_mapping(message_data)

    @classmethod
    def from_message(cls, message: str | bytes):
        """Decode a JSON wire message into a valid Request (back-compat)."""
        return cls.from_wire(message, DEFAULT_CODEC)

    @classmethod
    def _from_mapping(cls, message_data: Any):
        if not isinstance(message_data, dict):
            raise ValueError("request must be a JSON object")

        for field in ("request_id", "payload", "header", "route", "method"):
            if field not in message_data:
                raise ValueError(f"missing request field: {field!r}")

        try:
            method = MethodType[str(message_data["method"]).upper()]
        except KeyError as error:
            raise ValueError(f"unknown method: {message_data['method']!r}") from error

        try:
            return cls(
                request_id=message_data["request_id"],
                payload=message_data["payload"],
                header=message_data["header"],
                route=message_data["route"],
                method=method,
            )
        except TypeError as error:
            # wrong field types (e.g. numeric request_id) -> uniform ValueError so
            # the server drops the message instead of leaking TypeError upward.
            raise ValueError(f"invalid request field type: {error}") from error
