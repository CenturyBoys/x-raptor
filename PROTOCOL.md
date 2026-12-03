# X-raptor wire protocol — `xraptor.v1`

This document specifies the on-the-wire protocol so clients can be written in any
language and interoperate with the Python server. The reference implementations
are the Python server (`xraptor`) and clients (`xraptor.XRaptorClient`, and the
Dart `xraptor_client`).

## 1. Transport

- A single **WebSocket** connection (RFC 6455) carries all messages.
- Every inbound message is a **Request**; every outbound message is a **Response**.
- A message is one WebSocket frame holding one encoded envelope: a **text** frame
  for text codecs (JSON) or a **binary** frame for binary codecs (MessagePack).

## 2. Content negotiation (subprotocol)

The codec is negotiated once, per connection, via the standard
`Sec-WebSocket-Protocol` header — the moral equivalent of HTTP
`Accept`/`Content-Type`.

- The server advertises one token per registered codec, of the form
  `xraptor.v1+<codec>`, e.g. `xraptor.v1+json`, `xraptor.v1+msgpack`.
- The client offers the tokens it supports; the negotiated value
  (`Sec-WebSocket-Protocol` in the handshake response) selects the codec for the
  whole connection.
- A client that offers **no** subprotocol, or only unknown ones, falls back to
  **JSON**. So a minimal client may ignore negotiation entirely and speak JSON.

`v1` is the protocol version. A breaking change to the envelope or semantics will
bump it (`xraptor.v2+...`).

### Codecs

| Codec     | Token                | Frame  | Notes                               |
|-----------|----------------------|--------|-------------------------------------|
| JSON      | `xraptor.v1+json`    | text   | Default. UTF-8 JSON.                |
| MessagePack | `xraptor.v1+msgpack` | binary | Optional. ~20-50% smaller than JSON.|

A codec serializes/deserializes the **whole envelope** (not just the payload).

## 3. Envelope

### Request (client → server)

| Field        | Type                 | Notes                                             |
|--------------|----------------------|---------------------------------------------------|
| `request_id` | string               | Client-generated id; correlates responses.        |
| `payload`    | any                  | String or any codec-serializable value (see §5).  |
| `header`     | object (string→any)  | Free-form metadata (auth tokens, `since`, …).     |
| `route`      | string               | The route to dispatch, e.g. `/chat`.              |
| `method`     | string               | One of §4 (case-insensitive on the wire).         |

### Response (server → client)

| Field        | Type                 | Notes                                             |
|--------------|----------------------|---------------------------------------------------|
| `request_id` | string               | Echoes the originating request's id.              |
| `payload`    | any                  | String or any codec-serializable value.           |
| `header`     | object (string→any)  | May carry `cursor` (see §6) and other metadata.   |
| `method`     | string               | The method that produced this response.           |

A Response has **no `route`** field.

Example (JSON):

```json
// Request
{"request_id": "01H…", "payload": {"text": "hi"}, "header": {}, "route": "/chat", "method": "POST"}
// Response
{"request_id": "01H…", "payload": {"ok": true}, "header": {}, "method": "POST"}
```

## 4. Methods

| Method  | Semantics                                                                        |
|---------|----------------------------------------------------------------------------------|
| `GET`   | One request → one response.                                                      |
| `POST`  | One request → one response.                                                      |
| `PUT`   | One request → one response.                                                      |
| `SUB`   | Opens a subscription on `request_id`; yields **zero or more** responses over time until `UNSUB` / disconnect. |
| `UNSUB` | Closes the subscription identified by `request_id`.                              |

`method` is matched case-insensitively (`post` ≡ `POST`). An unknown method makes
the server drop the message.

A client correlates responses to requests by `request_id` (and typically keeps the
`request_id` of a `SUB` to receive its stream and to `UNSUB` it).

## 5. Payload

`payload` is **any codec-serializable value** — an object/array/number/boolean/
null, or a plain string.

- Prefer a **structured** payload (object/array): it is encoded **once** by the
  codec.
- A **string** payload is sent verbatim. Do **not** pre-`JSON.stringify` a
  structure into a string unless it is meant to be opaque — that double-encodes it
  (escaped JSON-in-JSON) and wastes bytes.

## 6. Subscriptions & resume

WebSocket does not resume on its own. A client that briefly disconnects can recover
messages produced during the gap **if** the server's backend is resumable
(e.g. the Redis Streams antenna).

Protocol:

1. The subscription's `request_id` is the **stable key** — reuse the same
   `request_id` across reconnects for a given logical subscription (do **not**
   generate a new one on reconnect).
2. Each delivered Response carries the message id in **`header.cursor`**.
3. The client stores the last `cursor` seen per `request_id`.
4. On (re)subscribe, the client sets **`header.since = <last cursor>`**. The server
   replays the messages produced after that id, then continues live.

If the backend is not resumable, `cursor`/`since` are simply absent/ignored — the
client still reconnects and re-subscribes, it just can't recover the gap.

## 7. Errors

Errors are ordinary Responses echoing the `request_id` and `method`:

| Condition          | Payload                              | Notes                                   |
|--------------------|--------------------------------------|-----------------------------------------|
| Unknown route      | `{"message": "Not registered"}`      |                                         |
| Handler failure    | `{"message": "fail"}`                |                                         |
| Rate limited       | `{"error": "rate limited"}`          | `header.retry_after` = seconds (number) |

A **malformed** request (undecodable envelope, missing fields, unknown method) is
**dropped silently** — the server sends nothing. Clients must not wait forever on a
single reply without a timeout.

## 8. Connection management

- **Keepalive.** The server sends WebSocket pings (`ping_interval`, default 20s) and
  expects pongs within `ping_timeout`. Clients should respond to pings (most
  WebSocket libraries do automatically).
- **Limits.** Inbound messages larger than `max_size` (default 1 MiB) and excess
  buffered messages (`max_queue`) are rejected/backpressured; keep messages small.
- **Origin.** Browser clients may be restricted by a server-side `Origin` allowlist
  (HTTP 403 on the handshake if disallowed).
- **Shutdown.** On shutdown the server closes connections (code 1001, "going away");
  clients should reconnect with backoff.

## 9. Conformance checklist (for a client)

- [ ] Connect over `ws`/`wss`; optionally offer `xraptor.v1+<codec>` subprotocols.
- [ ] Encode the envelope with the negotiated codec (JSON by default).
- [ ] Generate a unique `request_id` per request; keep it stable for a subscription.
- [ ] Support `get`/`post`/`put` (one reply) and `sub`/`unsub` (stream).
- [ ] Deliver structured payloads without double-encoding.
- [ ] Track `header.cursor` and resend it as `header.since` on reconnect.
- [ ] Reconnect with backoff; re-send active subscriptions.
- [ ] Apply a timeout to one-shot requests (malformed inputs get no reply).
