"""Handle an already-aborted HTTP transport before Engine.IO translation.

This boundary does not authenticate a client, create a session or acknowledge a
business action. A disconnected caller cannot begin the Socket.IO handshake.
Normal first events are replayed without copying or changing their payloads.
"""


SOCKETIO_HTTP_PATHS = frozenset({"/_nicegui_ws/socket.io", "/_nicegui_ws/socket.io/"})


class SocketIOAbortMiddleware:
    """Protect only the application's current HTTP Socket.IO mount.

    The empty response closes the ASGI exchange for outer HTTP middleware. It
    carries no sign-in, command or session result. WebSocket/lifespan scopes and
    other routes keep their original receive callable and downstream behavior.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") not in SOCKETIO_HTTP_PATHS:
            return await self.app(scope, receive, send)

        first = await receive()
        if isinstance(first, dict) and first.get("type") == "http.disconnect":
            await send({"type": "http.response.start", "status": 204,
                        "headers": [(b"cache-control", b"no-store")]})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return

        replayed = False

        async def replay_first():
            nonlocal replayed
            if not replayed:
                replayed = True
                return first
            return await receive()

        return await self.app(scope, replay_first, send)
