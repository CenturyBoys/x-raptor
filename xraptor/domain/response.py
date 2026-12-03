from dataclasses import dataclass
from typing import Any

from xraptor.core.codec import DEFAULT_CODEC, Codec
from xraptor.domain.methods import MethodType


@dataclass(slots=True, frozen=True)
class Response:
    request_id: str
    payload: Any
    header: dict
    method: MethodType

    def __post_init__(self):
        # Explicit raises (not asserts): asserts are stripped under `python -O`,
        # which would silently disable validation in production.
        if not isinstance(self.request_id, str):
            raise TypeError(f"request_id is not of type {str}")
        if not isinstance(self.header, dict):
            raise TypeError(f"header is not of type {dict}")
        # `payload` is intentionally untyped (Any): a plain string or any
        # codec-serializable structure (see Request for the rationale).
        if not isinstance(self.method, MethodType):
            raise TypeError(f"method is not of type {MethodType}")

    @classmethod
    def create(
        cls, request_id: str, header: dict, payload: Any, method: MethodType
    ) -> "Response":
        """
        create a new valid Response object instance
        :param method: the request method type that generated this response
        :param request_id: the origin request id
        :param header: string key value map
        :param payload: the response body (string or codec-serializable structure)
        :return: Response instance
        """
        return cls(request_id=request_id, payload=payload, header=header, method=method)

    def _envelope(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "payload": self.payload,
            "header": self.header,
            "method": self.method.name,
        }

    def encode(self, codec: Codec = DEFAULT_CODEC) -> str | bytes:
        """Serialize to the wire using ``codec`` (text or binary frame)."""
        return codec.encode(self._envelope())

    def json(self) -> str:
        """Return a JSON string representation (back-compat shortcut)."""
        return DEFAULT_CODEC.encode(self._envelope())  # type: ignore[return-value]
