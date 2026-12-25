import asyncio, pytest
from rsweb import perf
from rsweb.db import DB

async def inner(ev):
    await ev.wait()

async def middle(ev):
    await inner(ev)

def test_wait_dump_walks_awaits_and_names_sql(tmp_path):
    async def run():
        db = DB(str(tmp_path / "t.sqlite")); await db.open()
        await db.fetchall("SELECT 42 AS answer")
        ev = asyncio.Event()
        t = asyncio.create_task(middle(ev), name="probe")
        await asyncio.sleep(0)
        d = perf.wait_dump()
        ev.set(); await t; await db.close()
        return d
    d = asyncio.run(run())
    line = [l for l in d.splitlines() if l.startswith("task probe")][0]
    assert "inner" in line and "middle" in line, line
    assert "SELECT 42 AS answer" in d and "read 2 connection" in d, d   # reader 1 is the engine's (1.637.0)
