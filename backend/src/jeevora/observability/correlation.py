import json
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEADER = "X-Correlation-Id"
_SAFE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
log = logging.getLogger("jeevora.request")


def current_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def use_correlation_id(cid: str | None) -> Iterator[None]:
    """Runs a block under an existing correlation ID, e.g. a worker handling an event queued by a request."""
    token = _correlation_id.set(cid)
    try:
        yield
    finally:
        _correlation_id.reset(token)


class CorrelationIdMiddleware:
    """Propagates or generates a correlation ID used by logs, events and audit records.

    Also converts unexpected exceptions into the stable error body so the response carries the ID.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = next((v.decode("latin-1") for k, v in scope["headers"] if k == HEADER.lower().encode()), None)
        cid = incoming if incoming and _SAFE.match(incoming) else str(uuid.uuid4())
        token = _correlation_id.set(cid)
        started = False

        async def send_with_header(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != HEADER.lower().encode()]
                headers.append((HEADER.lower().encode(), cid.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        except Exception:
            log.exception("Unhandled error")
            if started:
                raise
            body = json.dumps({"code": "INTERNAL_ERROR", "message": "Unexpected error", "correlationId": cid}).encode()
            await send_with_header(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                }
            )
            await send_with_header({"type": "http.response.body", "body": body})
        finally:
            _correlation_id.reset(token)


def error_payload(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message, "correlationId": current_correlation_id()}
    if details:
        payload["details"] = details
    return payload
