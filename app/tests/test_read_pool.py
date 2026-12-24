import asyncio

from rsweb import perf
from rsweb.db import DB


def test_page_reads_spread_over_the_read_pool(tmp_path):
    """To-do 2 (Joe 2026-11-24): tabs loading at once read on different connections instead of one."""
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        await db.kv_set("k", {"a": 1})
        assert len(db.rpool) >= 2 and db.rconn is db.rpool[0]
        assert db._reader() in db.rpool                     # the engine reads on the pool too (1.616.0), never on conn
        used = []
        real = [c.execute for c in db.rpool]

        def wrap(c, ex):
            def execute(*a, **kw):
                used.append(id(c))
                return ex(*a, **kw)
            return execute
        for c, ex in zip(db.rpool, real):
            c.execute = wrap(c, ex)

        async def page():
            perf.start()
            return await db.fetchall("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 200000) "
                                     "SELECT count(*) AS c FROM n")
        out = await asyncio.gather(*(page() for _ in range(len(db.rpool))))
        assert all(r[0]["c"] == 200000 for r in out)
        assert len(set(used)) == len(db.rpool)              # each concurrent page got a free connection
        assert all(v == 0 for v in db._busy.values())
        perf.start()
        assert (await db.fetchone("SELECT value FROM kv WHERE key='k'")) is not None
        await db.close()
        assert db.rpool == [] and db.rconn is None
    asyncio.run(go())


def test_a_slow_engine_read_never_holds_up_writes(tmp_path):
    """Live 2026-12-21: a slow events scan on the write connection froze every write (stream, syncs, tick) for 20+ min.
    Engine reads now run on a read connection: a write goes through while one is still running, and reads see it."""
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        slow = asyncio.create_task(db.fetchall(
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 3000000) SELECT count(*) AS c FROM n"))
        await asyncio.sleep(0.05)
        assert not slow.done()
        await asyncio.wait_for(db.kv_set("k", {"a": 2}), 1.0)   # not queued behind the read
        assert not slow.done()
        assert await db.kv_get("k") == {"a": 2}
        db._cache.pop("k", None)
        assert (await db.fetchone("SELECT value FROM kv WHERE key='k'"))["value"] == '{"a": 2}'
        assert (await slow)[0]["c"] == 3000000
        await db.close()
    asyncio.run(go())


def test_a_read_passes_over_a_connection_stuck_in_a_long_scan(tmp_path):
    """Live 2026-12-23: all three readers had one read each; the tie went to the first, 630 s into an events scan, and
    every page of the full device read queued behind it (the list froze 74 min). Ties now go to a reader that isn't
    stuck, and among equally loaded ones to the one whose oldest read began last."""
    import time
    from rsweb import db as dbmod

    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        a, b, c = db.rpool[:3]
        now = time.monotonic()
        for conn, began in ((a, now - 630), (b, now - 1), (c, now - 0.5)):
            db._busy[id(conn)] = 1
            db._began[id(conn)] = [began]
        assert db._reader() is c                      # equal load: the newest read, never the stuck one
        db._busy[id(b)], db._busy[id(c)] = 3, 3
        db._began[id(b)] = [now - 1] * 3
        db._began[id(c)] = [now - 0.5] * 3
        assert db._reader() in (b, c)                 # busier but moving beats one stuck past STUCK_READ_S
        db._began[id(b)] = [now - dbmod.STUCK_READ_S - 1] * 3
        db._began[id(c)] = [now - dbmod.STUCK_READ_S - 2] * 3
        assert db._reader() is a                      # all stuck: the least busy
        for conn in (a, b, c):
            db._busy[id(conn)], db._began[id(conn)] = 0, []
        await db.fetchall("SELECT 1")
        assert all(v == 0 for v in db._busy.values()) and not any(db._began.values())
        await db.close()
    asyncio.run(go())
