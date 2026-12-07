import asyncio
from unittest import IsolatedAsyncioTestCase

from config.manifest_queue import ManifestQueue


class ManifestQueueTests(IsolatedAsyncioTestCase):
    async def test_fifo_across_rooms_and_paths_with_other_requests_free_to_run(self):
        entered = []
        release = asyncio.Event()

        async def app(scope, receive, send):
            entered.append(scope["id"])
            if scope["id"] == 0:
                await release.wait()
                raise ValueError("failed request")

        queue = ManifestQueue(app)

        def start(i, path):
            return asyncio.create_task(queue({"id": i, "path": path, "method": "GET"}, None, None))

        tasks = [start(i, path) for i, path in enumerate(
            ["/api/manifest", "/manifest", "/api/manifest", "/manifest", "/api/player"]
        )]
        await tasks[4]
        self.assertEqual(entered, [0, 4])
        tasks[1].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await tasks[1]
        release.set()
        with self.assertRaises(ValueError):
            await tasks[0]
        await asyncio.gather(*tasks[2:4])
        self.assertEqual(entered, [0, 4, 2, 3])
