import asyncio
import json
import os
import signal
from contextlib import suppress
from pathlib import Path

from .door import Door


async def main():
    # Close properly on a restart, so connected phones reconnect at once.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    lane = os.environ["BOB_CHANNEL_LANE"]
    control = json.loads((Path("/etc/bob/channels") / lane / "app.json").read_text())
    relays = [
        r.strip() for r in os.getenv("BOB_PHONE_RELAYS", control.get("relays", "")).split(",") if r.strip()
    ]
    folder = Path("/var/lib/bob-channels") / lane / "app"
    async with Door(folder, f"http://127.0.0.1:{control['gateway_port']}", relays) as door:
        done, _ = await asyncio.wait((door.listener, door.poller), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        raise SystemExit("The phone link stopped unexpectedly.")


if __name__ == "__main__":
    with suppress(asyncio.CancelledError):
        asyncio.run(main())
