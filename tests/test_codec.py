import orjson
import pytest

from xraptor.core import codec as codec_mod
from xraptor.core.codec import (
    DEFAULT_CODEC,
    SUBPROTOCOL_PREFIX,
    JSONCodec,
    MsgpackCodec,
    available_subprotocols,
    codec_for_subprotocol,
    get_codec,
)

ENVELOPE = {
    "request_id": "r1",
    "payload": {"chat_id": "abc", "n": [1, 2, 3]},
    "header": {"token": "t"},
    "route": "/r",
    "method": "POST",
}


def test_json_codec_round_trip_and_text_frame():
    c = JSONCodec()
    wire = c.encode(ENVELOPE)
    assert isinstance(wire, str)  # text frame
    assert c.binary is False
    assert orjson.loads(wire) == ENVELOPE
    assert c.decode(wire) == ENVELOPE


def test_default_codec_is_json():
    assert isinstance(DEFAULT_CODEC, JSONCodec)
    assert DEFAULT_CODEC.subprotocol == f"{SUBPROTOCOL_PREFIX}json"


def test_subprotocol_resolution_falls_back_to_json():
    assert codec_for_subprotocol(None) is DEFAULT_CODEC
    assert codec_for_subprotocol("") is DEFAULT_CODEC
    assert codec_for_subprotocol("totally-unknown") is DEFAULT_CODEC
    assert codec_for_subprotocol(f"{SUBPROTOCOL_PREFIX}nope") is DEFAULT_CODEC
    assert codec_for_subprotocol(f"{SUBPROTOCOL_PREFIX}json") is DEFAULT_CODEC


def test_available_subprotocols_lists_json_first():
    subs = available_subprotocols()
    assert subs[0] == f"{SUBPROTOCOL_PREFIX}json"
    assert all(s.startswith(SUBPROTOCOL_PREFIX) for s in subs)


def test_msgpack_codec_binary_round_trip():
    c = MsgpackCodec()
    wire = c.encode(ENVELOPE)
    assert isinstance(wire, bytes)  # binary frame
    assert c.binary is True
    assert c.decode(wire) == ENVELOPE
    # msgpack is strictly smaller than JSON for this structured envelope
    assert len(wire) < len(JSONCodec().encode(ENVELOPE).encode())


def test_msgpack_registered_and_negotiable():
    # msgpack is installed in the dev/CI env (the `msgpack` extra).
    assert get_codec("msgpack") is not None
    assert f"{SUBPROTOCOL_PREFIX}msgpack" in available_subprotocols()
    resolved = codec_for_subprotocol(f"{SUBPROTOCOL_PREFIX}msgpack")
    assert isinstance(resolved, MsgpackCodec)


def test_register_custom_codec():
    class UpperJSON(JSONCodec):
        name = "test_upper"

    c = UpperJSON()
    codec_mod.register_codec(c)
    try:
        assert get_codec("test_upper") is c
        assert codec_for_subprotocol(c.subprotocol) is c
    finally:
        codec_mod._REGISTRY.pop("test_upper", None)


@pytest.mark.parametrize("payload", ["plain string", 42, ["a", "b"], None, {"k": "v"}])
def test_codecs_preserve_payload_shapes(payload):
    env = {**ENVELOPE, "payload": payload}
    for c in (JSONCodec(), MsgpackCodec()):
        assert c.decode(c.encode(env))["payload"] == payload
