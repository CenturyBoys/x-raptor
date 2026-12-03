# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `PROTOCOL.md`: a language-agnostic specification of the `xraptor.v1` wire protocol
  (transport, subprotocol negotiation, envelope, methods, payload, resume, errors) so
  conformant clients can be written in any language. Linked from the README, which now
  also points to the Dart client (`CenturyBoys/xraptor_dart`).

## [0.5.0] - 2026-12-03

### Added
- **Pluggable wire codec** (`xraptor.Codec`): the request/response envelope is now
  serialized by a swappable codec with a small registry (`register_codec`,
  `available_subprotocols`). The default stays JSON (orjson). (#2)
- **Content negotiation via `Sec-WebSocket-Protocol`**: the server advertises one
  subprotocol per registered codec (`xraptor.v1+json`, `xraptor.v1+msgpack`, …) and
  the negotiated value selects the codec per connection. Clients that negotiate no
  subprotocol fall back to JSON, so existing clients are unaffected. (#3)
- **Optional MessagePack codec** behind the new `msgpack` extra
  (`pip install 'xraptor[msgpack]'`): a binary codec (~20–50% smaller than JSON,
  schema-less), registered only when the extra is installed and sent as binary
  frames. (#4)
- Docs: "Why X-raptor", a "Serialization & content negotiation" section, a
  "When to use this (and alternatives)" section, and a table of contents.
- **Origin allowlist**: `XRaptor(..., origins=[...])` rejects WebSocket handshakes
  whose `Origin` is not listed (HTTP 403), forwarded to `websockets.serve`. Default
  `None` keeps the current accept-any behavior; include `None` in the list to also
  accept clients without an Origin header. (#5)
- **Built-in rate limiting** (`xraptor.RateLimiter`): a token-bucket limiter keyed
  per connection, registered as middleware (`.register(priority=...)`). Throttled
  messages get a `{"error": "rate limited"}` response with a `retry_after` header and
  increment the new `xraptor_rate_limited_total` metric. Off by default. (#6)
- **Message resume/replay** via `xraptor.antennas.RedisStreamAntenna` (Redis Streams,
  `redis_version` extra): each message is appended to a per-channel stream bounded by
  `maxlen` and delivered with its id in `header["cursor"]`; a re-subscribe carrying
  `header["since"]` replays what was produced after it, then tails live. New optional
  `xraptor.ResumableAntenna` interface (`subscribe_resumable`) for custom resumable
  backends. (#7)
- **Client with reconnection + resume** (`xraptor.XRaptorClient`): async client that
  reconnects with exponential backoff, re-sends active subscriptions, tracks the last
  `cursor` per subscription and replays it as `since`, and offers `request()` for
  one-shot GET/POST/PUT. (#9)
- **Structured logging context**: per-request log records now carry `connection_id`,
  `remote_ip`, `request_id` and `route` (via `logging.LoggerAdapter`), so logs can be
  correlated to a connection/request. (#10)
- **Optional tracing hook**: `XRaptor.set_trace_hook(hook)` wraps each request dispatch
  in a caller-provided async context manager (e.g. an OpenTelemetry span). Off by
  default, no hard dependency. (#10)
- Docs: a "Deployment & scaling" guide (TLS, sticky sessions, Redis backplane, health/
  metrics, graceful shutdown) and a structured-logging/tracing section. (#11)
- **Presence** (`xraptor.Presence`): track who is in a channel/room plus optional
  per-member metadata. `MemoryPresence` (in-process, dev) and `RedisPresence`
  (cross-instance, per-member TTL refreshed by `heartbeat()`, `redis_version` extra).
  `Broadcast.members()` exposes a single-process room snapshot. (#8)

### Changed
- `Request.payload` / `Response.payload` are now **any codec-serializable value**
  (previously required to be a `str`). A structured payload (dict/list/…) is encoded
  **once** by the codec instead of being double-encoded as an escaped JSON string
  inside the envelope. Passing a `str` payload still works and is sent verbatim, so
  this is backward compatible on the wire for JSON clients. (#2)
- Added `Request.encode(codec)` / `Response.encode(codec)` and `Request.from_wire(
  data, codec)`; `json()` / `from_message()` are retained as JSON shortcuts.

## [0.4.1] - 2026-07-29

### Changed
- Logging now goes through a dedicated `logging.getLogger("xraptor")` logger instead of the
  root logger (module-level `logging.error/warning/exception/debug`). This lets consumers
  configure xraptor's log level and handlers independently, and prevents xraptor diagnostics
  from being silently dropped when another library pins the root logger's level.

## [0.4.0] - 2026-07-12

### Changed
- Use **orjson** for request/response (de)serialization on the hot path
  (~7.6x faster dumps, ~3.8x faster loads in a local micro-benchmark). The wire
  format stays text JSON (`json()` still returns `str`).
- Migrated packaging from Poetry to **uv** (PEP 621 `[project]` metadata, `hatchling`
  build backend, `uv.lock`).
- CI reworked to use `uv`: lint job (ruff + ruff-format + mypy) and a test matrix on
  Python 3.11/3.12/3.13 with coverage uploaded to Codecov via OIDC.
- Publishing now triggers on `v*` tags and uses PyPI **Trusted Publishing (OIDC)**
  instead of an API token.
- Expanded Ruff ruleset (`E,W,F,I,UP,B,SIM,C4,ASYNC,RUF`) and added a static
  type-checking gate (`mypy`).

### Added
- Load/soak test harness (`loadtest/`): a self-contained Python harness that spawns
  a real server and drives load-ramp, broadcast fan-out and soak/leak scenarios,
  reporting throughput, latency percentiles, delivery ratio and RSS/connection
  trends. A tiny `smoke` mode runs as a non-blocking CI sanity check.
- Observability: built-in `GET /health` (JSON liveness) and `GET /metrics`
  (Prometheus text format) HTTP endpoints served on the same port before the
  WebSocket handshake (paths configurable / disablable). Tracks connections
  (total/active), requests, request errors and uptime; also exposed in-process via
  `XRaptor.get_metrics()`.
- Graceful shutdown: `serve()` now runs until `stop()` is called or SIGTERM/SIGINT
  is received, then closes the server and its connections cleanly (replaces the
  busy `while True: sleep` loop).
- Configurable connection limits on `XRaptor(...)`: `max_size` (inbound payload cap,
  DoS guard), `max_queue` (per-connection backpressure), `ping_interval`/`ping_timeout`
  (keepalive), forwarded to the websockets server with safe defaults.
- End-to-end integration tests (real server + real websockets client): GET round-trip,
  SUB streaming, concurrent connections, unsubscribe isolation and graceful shutdown.
  CI enforces a coverage gate (`--cov-fail-under=85`).
- Optional `uvloop` extra plus `XRaptor.run()` convenience entrypoint that uses uvloop
  when installed and falls back to the stdlib asyncio loop otherwise.
- `NatsAntenna` (via the `nats` extra): NATS core pubsub backend sharing a single
  connection across DI instances. Note: `is_alive` always returns `True` (NATS core
  has no per-subject subscriber count), so `Broadcast` pruning relies on the
  connection layer for this backend.

### Fixed
- `Request.from_message` now raises a clear `ValueError` on malformed input
  (bad JSON, non-object, missing fields, unknown method) instead of leaking
  `KeyError`/`JSONDecodeError`; the server drops such messages at warning level.
- Middleware regex patterns are validated at registration (clear `ValueError`),
  and the middleware return-type check raises `TypeError` instead of an assert.
- Connection listener tasks no longer spin forever when the peer is gone (break on
  `ConnectionClosed`) and are wired to a done-callback so unexpected failures are
  logged instead of swallowed.
- Expected client disconnects (`ConnectionClosed`) are logged at debug level without
  a traceback instead of as errors.
- **MemoryAntenna**: removed the singleton so one subscriber's `stop_listening()`
  no longer kills every other subscriber; replaced the 50ms busy-poll with an
  event-driven queue; fixed `is_alive` to reflect active subscribers; and removed
  the unbounded orphan-queue leak (posts to channels with no subscriber are dropped).
- **RedisAntenna**: no longer swallows connection errors in `__init__`; shares a
  single lazily-created client (connection pool) across DI-created instances instead
  of opening a new connection per `post`/`is_alive`/`subscribe`; validates config
  with a clear error; cleans up the pubsub on exit.
- **Broadcast**: fan-out now snapshots members and uses `gather(return_exceptions=True)`
  so one failing member no longer aborts the whole room; `_open` guards against
  double-start orphaning tasks.
- Replaced `assert`-based validation in `Request`/`Response`/`set_antenna` with explicit
  `TypeError` raises (asserts are stripped under `python -O`).
- Deduplicated routes in `XRaptor.register`.
- Corrected `Antenna` interface type signatures (`subscribe` is an async-generator
  factory, `post`/`is_alive` return `None`/`bool`), fixing Liskov violations flagged
  by mypy in the memory and Redis implementations.
- `_subscribe` and `Broadcast.get` return annotations aligned with runtime behavior.
- Annotated shared class state with `typing.ClassVar`.

### Known limitations (deferred)
- `Broadcast.remove_member`/`_close` cancel tasks fire-and-forget (kept sync to avoid
  breaking the public API); awaiting cancellation would require an async API.
- No built-in rate limiting: implement it as a middleware (the middleware chain is the
  intended hook for auth and rate limiting).
- No load/soak testing yet (the remaining step toward "operational" maturity).

### Maturity
- Ship a `py.typed` marker (PEP 561) so consumers get the (already mypy-clean) types.
- Test matrix extended to Python 3.14; document a SPEC 0-style version-support policy
  and the criteria for a 1.0 API freeze.
- Add property-based tests (Hypothesis) for the request parser. This surfaced and
  fixed a robustness gap: `Request.from_message` now raises `ValueError` (not a
  leaked `TypeError`) when field types are wrong, so the server drops the message
  instead of dropping the connection.

### Security
- Publishing no longer references `PYPI_API_TOKEN` (uses OIDC Trusted Publishing).
  The token is an **organization-level** secret shared by other repos, so it is
  left in place — this repo simply stops using it.
- Bumped vulnerable dev/tooling dependencies flagged by Dependabot (all dev-only,
  not shipped to library users): `pytest` (>=9.0.3), `pytest-asyncio` (1.x),
  `filelock` (>=3.20.3), `virtualenv` (>=20.36.1). The pytest-asyncio bump also
  removes the deprecated event-loop-policy warnings.

### Notes
- Manual one-time setup still required on the hosting side: create the GitHub
  `pypi` environment, configure the PyPI Trusted Publisher, and enable Codecov
  for the repo.
