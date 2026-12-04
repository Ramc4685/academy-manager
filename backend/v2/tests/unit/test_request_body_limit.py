"""The body cap runs before any route, so it holds for anonymous callers too."""

from __future__ import annotations

from fastapi import FastAPI, Request
from starlette.testclient import TestClient

from backend.v2.shared.http.body_limit import RequestBodyLimitMiddleware


def _client(max_body_bytes: int = 100) -> TestClient:
    app = FastAPI()
    app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=max_body_bytes)

    @app.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.get("/ping")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


def test_a_body_within_the_limit_passes() -> None:
    response = _client().post("/echo", content=b"x" * 100)

    assert response.status_code == 200
    assert response.json() == {"size": 100}


def test_a_declared_oversized_body_is_refused_before_the_route_runs() -> None:
    response = _client().post("/echo", content=b"x" * 101)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_a_chunked_body_with_no_content_length_is_counted_as_it_arrives() -> None:
    def chunks():
        for _ in range(30):
            yield b"x" * 10

    response = _client().post("/echo", content=chunks())

    assert response.status_code == 413


def test_requests_without_a_body_are_untouched() -> None:
    assert _client().get("/ping").json() == {"ok": True}
