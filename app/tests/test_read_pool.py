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
        assert db._reader() is db.conn                      # the engine (no request open) reads on its own connection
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
