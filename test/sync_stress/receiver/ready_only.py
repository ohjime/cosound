"""Measure one native ready-triggered state recovery, without an explicit notification."""
import asyncio
import json

from receiver_recovery import Fixture, RealApp, local_fixture, null_player, synthetic_wav, wait_for


async def main():
    fixture = Fixture(30)
    with synthetic_wav() as path:
        async with local_fixture(fixture):
            player = null_player()
            app = RealApp("loopback-fixture", {"1": str(path)}, player)
            async with app.run_test(size=(115, 35)):
                await wait_for(lambda: player.clock.ready and app.applied and not app._refresh_worker_running)
                issued = fixture.set("ready_without_notify")
                await fixture.socket.close(1011, "forced disconnect")
                applied = await wait_for(
                    lambda: next((at for at, revision in app.applied if revision == "ready_without_notify"), None), 5
                )
                assert len(fixture.ws_events) == 2
                accepted = fixture.ws_events[-1][0]
                print(json.dumps({
                    "ready_without_notify_apply_s": round(applied - issued, 4),
                    "disconnect_to_ws_accept_s": round(accepted - issued, 4),
                    "ws_accept_to_apply_s": round(applied - accepted, 4),
                    "fallback_interval_s": 30,
                    "explicit_change_notifications": 0,
                }, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
