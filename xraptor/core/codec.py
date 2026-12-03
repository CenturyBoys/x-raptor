"""Pluggable wire codecs for the request/response envelope.

The envelope (`request_id`, `payload`, `header`, `route`, `method`) is encoded
to the wire by a :class:`Codec`. The default is JSON (orjson) so legacy clients
keep working unchanged; a binary codec (e.g. MessagePack) can be negotiated per
connection via the ``Sec-WebSocket-Protocol`` subprotocol.

Subprotocol tokens look like ``xraptor.v1+<name>`` (e.g. ``xraptor.v1+json``),
mirroring HTTP ``Accept``/``Content-Type`` content negotiation.
"""

from abc import ABC, abstractmethod
from typing import Any, ClassVar

import orjson

#: Prefix for every negotiable subprotocol token (``xraptor.v1+<codec name>``).
SUBPROTOCOL_PREFIX = "xraptor.v1+"


class Codec(ABC):
    """Serializes the message envelope to/from the wire.

    Implementations are stateless and cheap to instantiate. ``binary`` controls
    whether :meth:`encode` returns ``bytes`` (sent as a WebSocket binary frame)
    or ``str`` (text frame).
    """

    #: Short name used in the subprotocol token (``xraptor.v1+<name>``).
    name: ClassVar[str]
    #: Whether this codec produces binary frames.
    binary: ClassVar[bool]

    @abstractmethod
    def encode(self, obj: dict[str, Any]) -> str | bytes:
        """Serialize an envelope dict to the wire representation."""

    @abstractmethod
    def decode(self, data: str | bytes) -> Any:
        """Deserialize a wire message back into a Python object."""

    @property
    def subprotocol(self) -> str:
        """The ``Sec-WebSocket-Protocol`` token that selects this codec."""
        return f"{SUBPROTOCOL_PREFIX}{self.name}"


class JSONCodec(Codec):
    """Default text codec backed by orjson. Wire format is UTF-8 JSON."""

    name = "json"
    binary = False

    def encode(self, obj: dict[str, Any]) -> str:
        # .decode() keeps json() returning str (back-compat with the text frame
        # path and existing clients); orjson already emits UTF-8 bytes.
        return orjson.dumps(obj).decode()

    def decode(self, data: str | bytes) -> Any:
        return orjson.loads(data)


class MsgpackCodec(Codec):
    """Optional binary codec backed by MessagePack (the ``msgpack`` extra).

    ~20-50% smaller than JSON and schema-less. Instantiating it imports
    ``msgpack`` lazily, so importing this module never hard-requires the extra.
    """

    name = "msgpack"
    binary = True

    def __init__(self) -> None:
        # Imported lazily so this module never hard-requires the extra.
        import msgpack

        self._packb = msgpack.packb
        self._unpackb = msgpack.unpackb

    def encode(self, obj: dict[str, Any]) -> bytes:
        packed: bytes = self._packb(obj, use_bin_type=True)
        return packed

    def decode(self, data: str | bytes) -> Any:
        # A binary codec expects binary frames; a text frame will raise, which
        # the server surfaces as a malformed-request drop.
        return self._unpackb(data, raw=False)


#: The codec used when no subprotocol is negotiated (legacy clients).
DEFAULT_CODEC: Codec = JSONCodec()

_REGISTRY: dict[str, Codec] = {}


def register_codec(codec: Codec) -> None:
    """Register a codec so it can be negotiated via its subprotocol."""
    _REGISTRY[codec.name] = codec


def get_codec(name: str) -> Codec | None:
    """Return the registered codec with this ``name`` (or ``None``)."""
    return _REGISTRY.get(name)


def available_subprotocols() -> list[str]:
    """Subprotocol tokens for every registered codec, JSON first.

    Used to populate ``subprotocols=`` on the server; only codecs that are
    actually registered (e.g. msgpack only when the extra is installed) are
    advertised.
    """
    names = sorted(_REGISTRY, key=lambda n: (n != JSONCodec.name, n))
    return [f"{SUBPROTOCOL_PREFIX}{n}" for n in names]


def codec_for_subprotocol(subprotocol: str | None) -> Codec:
    """Resolve a negotiated subprotocol to a codec, falling back to JSON.

    Accepts ``None`` (no negotiation) or an unknown token and returns
    :data:`DEFAULT_CODEC`, so legacy clients always get a working codec.
    """
    if not subprotocol or not subprotocol.startswith(SUBPROTOCOL_PREFIX):
        return DEFAULT_CODEC
    return _REGISTRY.get(subprotocol[len(SUBPROTOCOL_PREFIX) :], DEFAULT_CODEC)


# JSON is always available. Register MessagePack only when the extra is present.
register_codec(DEFAULT_CODEC)
try:  # pragma: no cover - trivial import guard
    import msgpack  # noqa: F401
except ImportError:
    pass
else:
    register_codec(MsgpackCodec())
