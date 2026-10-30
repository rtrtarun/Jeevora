from starlette.types import ASGIApp, Message, Receive, Scope, Send

API_PREFIX = "/api/v1"
LEGACY_PREFIX = "/api"


class LegacyApiDeprecationMiddleware:
    """Marks responses from the unversioned `/api/...` alias as deprecated and points to `/api/v1/...`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        legacy = (
            scope["type"] == "http" and path.startswith(LEGACY_PREFIX + "/") and not path.startswith(API_PREFIX + "/")
        )
        if not legacy:
            await self.app(scope, receive, send)
            return
        successor = API_PREFIX + path.removeprefix(LEGACY_PREFIX)

        async def send_deprecated(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    *message.get("headers", []),
                    (b"deprecation", b"true"),
                    (b"link", f'<{successor}>; rel="successor-version"'.encode()),
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_deprecated)
