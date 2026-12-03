# X-raptor

[![CI](https://github.com/CenturyBoys/x-raptor/actions/workflows/ci.yml/badge.svg)](https://github.com/CenturyBoys/x-raptor/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/CenturyBoys/x-raptor/branch/main/graph/badge.svg)](https://codecov.io/gh/CenturyBoys/x-raptor)
[![PyPI](https://img.shields.io/pypi/v/xraptor)](https://pypi.org/project/xraptor/)
[![Python](https://img.shields.io/pypi/pyversions/xraptor)](https://pypi.org/project/xraptor/)
[![License](https://img.shields.io/github/license/CenturyBoys/x-raptor)](https://github.com/CenturyBoys/x-raptor/blob/main/LICENSE)

![banner](https://raw.githubusercontent.com/CenturyBoys/x-raptor/main/docs/banner.jpeg)

```
By: CenturyBoys
```

Fast as a WebSocket, easy as HTTP. X-raptor is an abstraction over the
[websockets](https://pypi.org/project/websockets/) package that lets you register
`get`, `post`, `put`, `sub` and `unsub` asynchronous handlers with HTTP-like route
registration. Every message on the wire is a **request** or a **response** object.

To allow multiple asynchronous responses per route, X-raptor uses each
`request_id` as an **antenna** — a pubsub channel that `yield`s string messages
back to the client.

> ⚠️ **Pre-1.0:** the public API may still change between minor versions. Pin a
> version if you depend on it.

## Why X-raptor

- **HTTP-like ergonomics over one socket** — register `get`/`post`/`put`/`sub`/`unsub`
  handlers with decorators; no manual frame or message routing.
- **Multiple async responses per request** — each `request_id` is a pubsub *antenna*,
  so a single `sub` can stream many messages back.
- **Pluggable pubsub backends** — in-memory (dev), Redis or NATS via extras, behind
  one small `Antenna` interface you can implement yourself.
- **Pluggable wire codec** — JSON by default (orjson), optional binary MessagePack,
  negotiated per connection via the WebSocket subprotocol. No double-encoding of
  structured payloads.
- **Production knobs built in** — keepalive ping/timeout, inbound size cap and
  per-connection backpressure, graceful shutdown, `/health` and Prometheus `/metrics`.
- **Typed and tested** — ships `py.typed` (PEP 561), mypy-clean, CI-gated at ≥85%
  coverage across Python 3.11–3.14, plus a load/soak harness.

## Contents

[Install](#-installation) ·
[Quick start](#-quick-start) ·
[Message format](#-message-format) ·
[Server](#️-start-server) ·
[Middleware](#-middleware) ·
[Antenna](#-antenna) ·
[Broadcast](#-broadcast) ·
[Presence](#-presence) ·
[Resume](#-resume--reconnection) ·
[Observability](#-observability) ·
[Serialization](#-serialization--content-negotiation) ·
[Performance](#-performance) ·
[When to use this](#-when-to-use-this) ·
[Deployment](#-deployment--scaling) ·
[Extras](#-extras) ·
[Versioning](#️-versioning--support) ·
[Development](#️-development)

## 📦 Installation

```shell
pip install xraptor
# or with uv
uv add xraptor
```

Optional [extras](#-extras): `redis_version` (Redis antenna) and `uvloop` (faster
event loop).

## 🚀 Quick start

Register a route with the `as_<method>` decorators, then load the routes and serve:

```python
import asyncio

import xraptor


@xraptor.XRaptor.register("/send_message_to_chat_room").as_post
async def send_message(request: xraptor.Request) -> xraptor.Response:
    return xraptor.Response.create(
        request_id=request.request_id,
        header={},
        payload='{"ok": true}',
        method=request.method,
    )


_xraptor = xraptor.XRaptor("localhost", 8765)
_xraptor.set_antenna(xraptor.antennas.MemoryAntenna)

asyncio.run(_xraptor.load_routes().serve())
```

Routes are registered at import time with the decorators
(`as_get`, `as_post`, `as_put`, `as_sub`, `as_unsub`), then loaded into the server
with `load_routes()`.

## 📨 Message format

Every inbound message is a **request** and every outbound message is a **response**.
`payload` can be a **string** or any **codec-serializable value** (dict, list, number,
…). A structured payload is encoded **once** by the wire codec — no escaped
JSON-in-JSON.

**Request**

```json
{
  "request_id": "01H...",
  "payload": {"text": "hello"},
  "header": {"token": "..."},
  "route": "/send_message_to_chat_room",
  "method": "POST"
}
```

**Response**

```json
{
  "request_id": "01H...",
  "payload": {"ok": true},
  "header": {},
  "method": "POST"
}
```

`method` is case-insensitive on the way in. Unmatched routes get a
`{"message": "Not registered"}` response; malformed messages are dropped.

> Passing a pre-serialized **string** payload (e.g. `'{"ok": true}'`) still works and
> stays on the wire verbatim — handy when a payload is opaque to the server. See
> [Serialization](#-serialization--content-negotiation).

## 🖥️ Start server

```python
import asyncio

import xraptor

_xraptor = xraptor.XRaptor("localhost", 8765)

xraptor.antennas.RedisAntenna.set_config({"url": "redis://:@localhost:6379/0"})
_xraptor.set_antenna(xraptor.antennas.RedisAntenna)

asyncio.run(_xraptor.load_routes().serve())
```

`serve()` runs until `stop()` is called or a `SIGTERM`/`SIGINT` is received, then
shuts down gracefully (closing the server and its connections). Connection limits
can be tuned on the constructor:

```python
_xraptor = xraptor.XRaptor(
    "localhost",
    8765,
    max_size=2**20,      # max inbound payload in bytes (DoS guard)
    max_queue=32,        # per-connection backpressure
    ping_interval=20,    # keepalive; detects half-open connections
    ping_timeout=20,
    origins=["https://app.example.com"],  # reject other Origins (403); None = any
)
```

## 🔗 Middleware

Middleware functions run before route handlers. They can inspect/modify requests,
short-circuit responses, or handle cross-cutting concerns like **authentication**
and **rate limiting**. Authentication is yours to implement (the chain is the hook);
a batteries-included [rate limiter](#rate-limiting) ships built in.

```python
import xraptor


@xraptor.XRaptor.middleware(priority=1)
async def auth_middleware(request: xraptor.Request, connection) -> xraptor.Response | None:
    if not request.header.get("token"):
        return xraptor.Response.create(
            request_id=request.request_id,
            header={},
            payload='{"error": "unauthorized"}',
            method=request.method,
        )
    return None  # continue to the next middleware/handler
```

- **Priority**: lower numbers run first; each priority must be unique.
- **Pattern matching**: restrict a middleware to routes with an optional regex.
- **Short-circuiting**: return a `Response` to stop the chain and skip the handler;
  return `None` to continue.

```python
@xraptor.XRaptor.middleware(priority=2, pattern=r"^/api/.*")
async def api_only_middleware(request, connection):
    # only runs for routes starting with /api/
    return None
```

### Rate limiting

`RateLimiter` is a token-bucket limiter keyed **per connection**, registered as a
middleware. Each connection gets `max_messages` tokens that refill over
`window_seconds`; when the bucket is empty the message is throttled (a
`{"error": "rate limited"}` response with a `retry_after` header) and the
`xraptor_rate_limited_total` metric is incremented. It is **off by default**.

```python
import xraptor

# 100 messages/minute per connection; register it first so it runs before handlers
xraptor.RateLimiter(max_messages=100, window_seconds=60).register(priority=0)
```

Pass a `pattern` to limit only some routes: `.register(priority=0, pattern=r"^/api/")`.

## 📡 Antenna

An antenna is the pubsub backend. There is a default in-memory antenna (not
recommended for production); you can implement your own against the
[interface](./xraptor/core/interfaces.py) or use one of the extras.

```python
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator


class Antenna(ABC):
    @abstractmethod
    def subscribe(self, antenna_id: str) -> AsyncIterator[str]:
        """async generator that yields messages from the channel"""

    @abstractmethod
    async def stop_listening(self) -> None:
        """stop listening for messages on this subscription"""

    @abstractmethod
    async def post(self, antenna_id: str, message: str) -> None:
        """publish a message to a channel"""

    @abstractmethod
    async def is_alive(self, antenna_id: str) -> bool:
        """whether the channel still has an active subscriber"""

    @classmethod
    @abstractmethod
    def set_config(cls, config: dict) -> None:
        """set the config map for this antenna"""
```

Built-in implementations:

- `xraptor.antennas.MemoryAntenna` — in-memory, single process (default).
- `xraptor.antennas.RedisAntenna` — Redis pubsub (via the `redis_version` extra).
- `xraptor.antennas.RedisStreamAntenna` — Redis **Streams** with bounded history and
  [resume](#-resume--reconnection) (via the `redis_version` extra).
- `xraptor.antennas.NatsAntenna` — NATS core pubsub (via the `nats` extra).

> `is_alive` (used by `Broadcast` to prune dead members) needs a per-channel
> subscriber count, which only Redis **pubsub** exposes natively. On NATS and the
> Redis **Streams** antenna it always returns `True`, so member cleanup relies on the
> connection layer (websocket keepalive + disconnect) instead.

## 📤 Broadcast

A broadcast room lets multiple members join a shared space and automatically
receive every message posted to it — like a chat room, without polling. It is
built on the registered antenna and auto-cleans disconnected members.

```python
class Broadcast:
    @classmethod
    def get(cls, broadcast_id: str) -> "Broadcast":
        """get (or create) a broadcast instance by id"""

    def add_member(self, member: str):
        """add a member (antenna id); opens the room on the first member"""

    def remove_member(self, member: str):
        """remove a member; closes the room when the last one leaves"""
```

## 👥 Presence

Presence tracks **who is currently in a channel/room** (plus optional per-member
metadata) — for online lists, member counts, typing indicators. Call it from your
`sub`/`unsub` handlers, the way you use `Broadcast`.

```python
import xraptor

presence = xraptor.MemoryPresence()  # dev; see RedisPresence for production


@xraptor.XRaptor.register("/room").as_sub
async def join_room(request: xraptor.Request) -> None:
    await presence.join("room-42", request.request_id, meta={"name": "Alice"})


@xraptor.XRaptor.register("/room").as_unsub
async def leave_room(request: xraptor.Request) -> None:
    await presence.leave("room-42", request.request_id)


# anywhere: who's here right now?
members = await presence.members("room-42")   # {request_id: {"name": "Alice"}, ...}
```

Backends:

- `xraptor.MemoryPresence` — in-process, single process, **no expiry** (dev only).
- `xraptor.RedisPresence` — cross-instance, with a per-member **TTL** refreshed by
  `heartbeat()`, so a client that drops without an explicit `leave` is pruned once its
  TTL lapses (`redis_version` extra). Configure with
  `RedisPresence.set_config({"url": "redis://...", "ttl": 30})`.

`Broadcast.members()` returns the in-process members of a room if you only need a
single-process snapshot. Join/leave **events** aren't a built-in bus — publish them by
`post`-ing to an antenna channel from your handlers when presence changes.

## 🔁 Resume & reconnection

A WebSocket does not resume on its own: a client that briefly drops misses whatever
was published during the gap. x-raptor supports **resume** with two pieces.

**Server — a resumable antenna.** `RedisStreamAntenna` appends each message to a
per-channel Redis Stream (bounded by `maxlen`) and delivers it with its stream id.
Every delivered response carries that id in `header["cursor"]`. A re-subscribe that
includes `header["since"] = <last cursor>` replays everything produced after it, then
tails live. Use a **stable `request_id`** per logical subscription so its stream key
survives reconnects.

```python
import xraptor

xraptor.antennas.RedisStreamAntenna.set_config(
    {"url": "redis://:@localhost:6379/0", "maxlen": 1000}  # history per channel
)
_xraptor.set_antenna(xraptor.antennas.RedisStreamAntenna)
```

Implement your own resumable backend against `xraptor.ResumableAntenna`
(`subscribe_resumable(antenna_id, since) -> AsyncIterator[(message_id, message)]`).

**Client — `XRaptorClient`.** A thin async client that reconnects with backoff,
re-sends active subscriptions, and replays the last cursor it saw as `since`:

```python
import xraptor

async with xraptor.XRaptorClient("ws://localhost:8765") as client:
    # one-shot request/response
    reply = await client.request("/echo", "GET", payload={"hi": "there"})

    # a resumable subscription (stable id so it resumes across reconnects)
    await client.subscribe("/chat", request_id="room-42", payload={"room": "42"})
    async for message in client.messages():
        print(message["payload"])   # survives reconnects; gap is replayed
```

Reconnection and cursor tracking work with any backend; **replaying the gap** needs a
resumable antenna (e.g. `RedisStreamAntenna`). Without one, the client still reconnects
and re-subscribes — it just can't recover messages sent while it was away.

**Clients.** The Python client above ships in this package. A Dart/Flutter client
(same protocol, with resume) lives at
[CenturyBoys/xraptor_dart](https://github.com/CenturyBoys/xraptor_dart). Any
[PROTOCOL.md](./PROTOCOL.md)-conformant client interoperates.

## 📊 Observability

The server exposes two HTTP endpoints on the same port (intercepted before the
WebSocket handshake), enabled by default:

- **`GET /health`** — JSON liveness for load balancers:
  `{"status": "ok", "uptime_seconds": ..., "active_connections": ...}`.
- **`GET /metrics`** — Prometheus text format: `xraptor_connections_total`,
  `xraptor_connections_active`, `xraptor_requests_total`,
  `xraptor_request_errors_total`, `xraptor_rate_limited_total`,
  `xraptor_uptime_seconds`.

Paths are configurable (or set to `None` to disable); counters are also readable
in-process via `XRaptor.get_metrics()`.

```python
_xraptor = xraptor.XRaptor(
    "localhost", 8765,
    health_path="/health",   # None to disable
    metrics_path="/metrics",  # None to disable
)
```

### Structured logging & tracing

xraptor logs through a dedicated `logging.getLogger("xraptor")` logger, and per-request
records carry structured context — `connection_id`, `remote_ip`, `request_id`, `route`
— so you can correlate a log line with a connection/request. Surface them with a
formatter that references the fields:

```python
import logging

handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter(
    "%(levelname)s %(connection_id)s %(request_id)s %(route)s %(message)s"
))
logging.getLogger("xraptor").addHandler(handler)
```

Tracing is opt-in via a hook wrapping each request dispatch (no hard dependency on any
tracing library). The hook returns an async context manager — e.g. an OpenTelemetry
span:

```python
import contextlib
from opentelemetry import trace

tracer = trace.get_tracer("xraptor")


@contextlib.asynccontextmanager
async def otel_span(request, connection):
    with tracer.start_as_current_span(f"{request.method.name} {request.route}") as span:
        span.set_attribute("xraptor.request_id", request.request_id)
        span.set_attribute("xraptor.connection_id", connection.connection_id)
        yield


xraptor.XRaptor.set_trace_hook(otel_span)   # pass None to disable
```

## 🧬 Serialization & content negotiation

The request/response **envelope** is serialized by a pluggable `Codec`. The default
is JSON (orjson), sent as a text frame — so existing clients work unchanged. An
optional binary **MessagePack** codec (~20–50% smaller than JSON, schema-less) is
available via the [`msgpack` extra](#messagepack).

The full wire protocol (envelope, methods, negotiation, resume) is specified in
[PROTOCOL.md](./PROTOCOL.md) — write a conformant client in any language.

The codec is chosen **per connection** using the standard WebSocket subprotocol
mechanism (`Sec-WebSocket-Protocol`), the moral equivalent of HTTP
`Accept`/`Content-Type`:

- The server advertises one token per registered codec: `xraptor.v1+json`,
  `xraptor.v1+msgpack`, …
- The client offers the ones it supports; the negotiated token selects the codec.
- A client that offers **no** subprotocol (or an unknown one) falls back to JSON.

```python
import msgpack  # requires the `msgpack` extra
from websockets.asyncio.client import connect

async with connect("ws://localhost:8765", subprotocols=["xraptor.v1+msgpack"]) as ws:
    await ws.send(msgpack.packb({
        "request_id": "1", "payload": {"text": "hi"},
        "header": {}, "route": "/echo", "method": "GET",
    }))
    reply = msgpack.unpackb(await ws.recv(), raw=False)
```

### Custom codec

Implement the `Codec` interface and register it; it becomes negotiable automatically:

```python
import xraptor


class CBORCodec(xraptor.Codec):
    name = "cbor"      # advertised as the `xraptor.v1+cbor` subprotocol
    binary = True

    def encode(self, obj: dict) -> bytes:
        import cbor2
        return cbor2.dumps(obj)

    def decode(self, data):
        import cbor2
        return cbor2.loads(data)


xraptor.register_codec(CBORCodec())
```

## ⚡ Performance

- Request/response (de)serialization uses [orjson](https://github.com/ijl/orjson).
- Install the `uvloop` extra and start the server with `XRaptor.run()` to use
  [uvloop](https://github.com/MagicStack/uvloop) when available (falling back to
  asyncio otherwise):

```python
_xraptor.load_routes().run()   # uvloop if installed, else asyncio.run
```

## 🧩 Extras

### Redis

Adds the [redis](https://pypi.org/project/redis/) package for the Redis antenna.

```shell
pip install 'xraptor[redis_version]'
# or
uv add 'xraptor[redis_version]'
```

Configure the connection string on the antenna via `set_config`:

```python
import xraptor

xraptor.antennas.RedisAntenna.set_config({"url": "redis://:@localhost:6379/0"})
```

### NATS

Adds [nats-py](https://pypi.org/project/nats-py/) for the NATS antenna.

```shell
pip install 'xraptor[nats]'
# or
uv add 'xraptor[nats]'
```

```python
import xraptor

xraptor.antennas.NatsAntenna.set_config({"servers": "nats://localhost:4222"})
```

### MessagePack

Adds [msgpack](https://pypi.org/project/msgpack/) and registers the binary
`xraptor.v1+msgpack` codec (see [Serialization](#-serialization--content-negotiation)).

```shell
pip install 'xraptor[msgpack]'
# or
uv add 'xraptor[msgpack]'
```

### uvloop

Optional faster event loop (excluded on Windows).

```shell
pip install 'xraptor[uvloop]'
```

## 🧮 Full example

A minimal chat implementation exercising the `sub`, `post` and `unsub` routes
(uses the `redis_version` extra):

- Server: [example/server.py](./example/server.py)
- Client: [example/client.py](./example/client.py)

## 🧭 When to use this

**Good fit:** you want HTTP-style routing and request/response semantics over a
single WebSocket, with server-pushed streams (`sub`) and a simple pubsub backend you
control. Small surface area, typed, few dependencies.

**Consider an alternative when you need:**

- **Presence, built-in auth, or richer channel semantics** — look at
  [Centrifugo](https://centrifugal.dev/) (full-featured realtime server) or
  [python-socketio](https://python-socketio.readthedocs.io/) (rooms, managers). These
  are on the x-raptor roadmap (see the issue tracker) but not here yet. (Message
  [resume/replay and client reconnection](#-resume--reconnection) *are* supported.)
- **A browser-first client with automatic reconnection and transport fallbacks** —
  Socket.IO.
- **Tight Django/ASGI integration** — [Django Channels](https://channels.readthedocs.io/)
  or [Starlette/FastAPI WebSockets](https://fastapi.tiangolo.com/advanced/websockets/).

> **Scaling note:** WebSocket connections are stateful. To run more than one instance
> behind a load balancer you need **sticky sessions** *and* a cross-instance backplane
> (the Redis antenna). Redis Pub/Sub is at-most-once; for delivery across reconnects
> use the [Redis Streams antenna](#-resume--reconnection) (bounded history + resume).

## 🚢 Deployment & scaling

WebSocket connections are **stateful and long-lived**, which shapes how you run
x-raptor in production.

**TLS.** Terminate `wss://` at a reverse proxy (NGINX, Traefik, a cloud LB) or pass
an `ssl` context to the server. Never ship plaintext `ws://` to browsers.

**One process.** Put a reverse proxy in front for TLS, timeouts and
`Origin`/`Host` hygiene. Set `origins=[...]` for browser clients, and keep
`max_size`/`max_queue`/`ping_interval` tuned for your payloads.

**More than one process/host.** Two things are required:

1. **Sticky sessions at the load balancer.** A connection can't be re-routed
   mid-stream, so the LB must pin each client to one instance (e.g. NGINX
   `ip_hash`, or an LB with WebSocket affinity). Also raise the proxy's idle/read
   timeout above `ping_interval` so keepalives aren't cut.
2. **A shared backplane** so a message published on instance A reaches a subscriber
   on instance B: use the Redis antenna. Pub/Sub (`RedisAntenna`) is at-most-once;
   for delivery across reconnects use the Redis
   [Streams antenna](#-resume--reconnection).

```nginx
upstream xraptor { ip_hash; server app1:8765; server app2:8765; }
server {
    listen 443 ssl;
    location / {
        proxy_pass http://xraptor;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 75s;          # > ping_interval (default 20s)
    }
}
```

**Health & metrics.** Point the LB liveness probe at `GET /health` and scrape
`GET /metrics` with Prometheus (see [Observability](#-observability)).

**Graceful shutdown & draining.** `serve()` stops on `SIGTERM`/`SIGINT` and closes
open connections (code 1001). Give the orchestrator a termination grace period, and
let clients reconnect to a healthy instance — [`XRaptorClient`](#-resume--reconnection)
does this with backoff and resumes subscriptions.

## 🗓️ Versioning & support

- **SemVer.** While on `0.x`, the public API may change between minor versions —
  pin a version if you depend on it. See the [CHANGELOG](./CHANGELOG.md).
- **Python support** follows a [SPEC 0](https://scientific-python.org/specs/spec-0000/)-style
  policy: a Python version is supported until roughly 3 years after its release.
  Currently tested on **3.11, 3.12, 3.13 and 3.14**.
- **Type-checked and typed:** the package ships a `py.typed` marker (PEP 561), so
  downstream type checkers see its annotations.
- **Path to 1.0** — the API will be frozen once these are in place: a stable
  `Antenna` interface, built-in observability (metrics/health), and validation
  under real-world load.

## 🛠️ Development

The project uses [uv](https://docs.astral.sh/uv/) and `ruff` + `mypy` + `pytest`.

```shell
uv sync --all-extras --dev   # install
uv run pytest                # tests (with coverage)
uv run ruff check .          # lint
uv run ruff format .         # format
uv run mypy xraptor/         # type check
```

Load/soak testing lives in [`loadtest/`](./loadtest/) (run manually):

```shell
uv run python loadtest/run.py smoke      # quick sanity
uv run python loadtest/run.py all        # full load-ramp + broadcast + soak
```
