"""Run one account's server as two processes (2.3.0, engine redesign step 4): `python -m rsweb.split PORT`.

  core  RS_ROLE=core on 127.0.0.1:PORT+CORE_OFFSET — the engine, the event stream, the polls, every command and write
  web   RS_ROLE=web  on 0.0.0.0:PORT               — the pages, read-only, passing the rest to the core (corefwd.py)

Each has its own CPU core and event loop, so an engine pass no longer holds up a page, and drawing a page no longer
slows a pass. Both print to this process's output (tenants.py reads it). If either one stops, the other is stopped
too and this process exits, so whoever started it (the account manager) starts both again.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys

CORE_OFFSET = int(os.environ.get("RS_CORE_PORT_OFFSET", "1000") or 1000)


def _uvicorn(host: str, port: int) -> list[str]:
    return [sys.executable, "-m", "uvicorn", "rsweb.main:app", "--host", host, "--port", str(port),
            "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "4"]


async def _pipe(name: str, proc: asyncio.subprocess.Process) -> None:
    assert proc.stdout is not None
    buf = b""
    while chunk := await proc.stdout.read(65536):
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for raw in lines:
            sys.stdout.write(f"{name}: {raw.decode(errors='replace')}\n")
        sys.stdout.flush()


async def main(port: int) -> int:
    core_port = port + CORE_OFFSET
    base = dict(os.environ)
    core = await asyncio.create_subprocess_exec(
        *_uvicorn("127.0.0.1", core_port), env={**base, "RS_ROLE": "core"},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    web = await asyncio.create_subprocess_exec(
        *_uvicorn("0.0.0.0", port), env={**base, "RS_ROLE": "web", "RS_CORE_URL": f"http://127.0.0.1:{core_port}"},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    pipes = [asyncio.create_task(_pipe("core", core)), asyncio.create_task(_pipe("web", web))]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    waits = {asyncio.create_task(core.wait()): "core", asyncio.create_task(web.wait()): "web",
             asyncio.create_task(stop.wait()): "stop"}
    done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    first = waits[next(iter(done))]
    if first != "stop":
        print(f"split: the {first} process exited; stopping the other", flush=True)
    async def _end(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is None:
            proc.send_signal(signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), 8)   # within the manager's 10 s, so no process is left behind
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
    await asyncio.gather(_end(web), _end(core))
    for t in pipes:
        try:
            await asyncio.wait_for(t, 2)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
    return 0 if first == "stop" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 8000)))
