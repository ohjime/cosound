import asyncio


class ManifestQueue:
    """Admit one manifest request at a time on the ASGI worker serving the rooms."""

    def __init__(self, application):
        self.application = application
        self.turn = asyncio.Lock()

    async def __call__(self, scope, receive, send):
        if scope["method"] == "GET" and scope["path"] in ("/api/manifest", "/manifest"):
            # Wait before Django allocates a request thread or opens a DB connection.
            async with self.turn:
                await self.application(scope, receive, send)
        else:
            await self.application(scope, receive, send)
