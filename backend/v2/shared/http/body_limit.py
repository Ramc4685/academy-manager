"""Refuse oversized request bodies before any route or auth code reads them.

FastAPI buffers and parses a JSON body before it resolves dependencies, so
without a cap an anonymous caller could make the single API machine hold
arbitrarily large bodies in memory ahead of the 401. This middleware bounds
every request: by ``Content-Length`` when declared, and by the bytes actually
received when it is absent or understated (chunked uploads).

The ceiling is deliberately above the largest legitimate upload (academy photos
and the family CSV import, both a few megabytes); the routes that take those
keep their own tighter checks.
"""

from __future__ import annotations

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: Bytes. Comfortably above the largest legitimate body (multipart photo upload).
DEFAULT_MAX_BODY_BYTES = 8 * 1024 * 1024

_TOO_LARGE_BODY = json.dumps(
    {
        "error": {
            "code": "request_too_large",
            "message": "The request is too large.",
        }
    }
).encode()


class _BodyTooLarge(Exception):
    pass


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        self._app = app
        self._max = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        declared = _declared_length(scope)
        if declared is not None and declared > self._max:
            await _send_too_large(send)
            return

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
            await _send_too_large(send)


def _declared_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _send_too_large(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_TOO_LARGE_BODY)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _TOO_LARGE_BODY})
