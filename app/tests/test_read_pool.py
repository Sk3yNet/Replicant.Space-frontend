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
