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
        too_large = False
        responded = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max:
                    too_large = True
                    raise _BodyTooLarge
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal responded
            if too_large:
                # Whatever sits between here and the route may have turned the
                # abort into its own error response (FastAPI answers a failed
                # body read with 400, a BaseHTTPMiddleware with 500). The
                # caller gets the one true answer instead.
                if not responded:
                    responded = True
                    await _send_too_large(send)
                return
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        try:
            await self._app(scope, limited_receive, guarded_send)
        except Exception:
            # anyio wraps the abort in an ExceptionGroup under
            # BaseHTTPMiddleware, so match on the flag, not the type.
            if not too_large:
                raise
            if not responded:
                responded = True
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
