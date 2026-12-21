"""1.618.0: bodies with life and contracts are kept as events arrive, so no reader re-reads every stored event after
a restart or the daily clean-up (the 2026-12-21 contract_supply_pass stall)."""
import asyncio
from datetime import datetime, timezone

from rsweb import gameevents as gev
from rsweb import traffic
from rsweb.db import DB


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _scan(i, des, stage, **kw):
    return {"id": f"s{i}", "event": "scan.completed", "device_code": "D1", "location": des, "created_at": _now(),
            "payload": {"report": {"planet": {"designation": des, "life_stage": stage, **kw}}}}


def test_life_bodies_kept_across_restart_and_cleanup(tmp_path):
    async def run():
        db = DB(str(tmp_path / "t.sqlite")); await db.open()
        await db.insert_event(_scan(1, "AAA-1", "intelligent", species="Drafel"))
        await db.insert_event(_scan(2, "VIRTX-1", "spacefaring"))        # a simulation's body: never counts
        await db.insert_event(_scan(3, "BBB-2", "spacefaring"))
        await db.insert_event(_scan(4, "BBB-2", "none"))                 # the latest word wins
        _, bodies = await traffic.life_sources(db)
        life = traffic.inhabited({}, bodies)
        assert set(life) == {"AAA-1"} and life["AAA-1"]["species"] == "Drafel"
        # a restart: the memo is gone, the table answers without reading the old scans again
        traffic._life_memo.clear()
        reads = []
        real = db.fetchall

        async def spy(sql, params=()):
            if "scan.completed" in sql:
                reads.append(params)
            return await real(sql, params)
        db.fetchall = spy
        _, bodies = await traffic.life_sources(db)
        assert {b["designation"] for b in bodies} == {"AAA-1", "BBB-2"}
        assert all(p[0] >= 4 for p in reads), reads   # only scans after the last one taken
        # the daily clean-up only deletes events with a lifetime: kept-kind memos stay
        kept = db.gen["kept"]
        await db.execute("DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE life = 0 LIMIT 5)", expiring=True)
        assert db.gen["kept"] == kept
        await db.execute("DELETE FROM events WHERE event='nothing'")
        assert db.gen["kept"] == kept + 1
        await db.close()
    asyncio.run(run())


def test_contract_records_fold_new_events_only(tmp_path):
    async def run():
        db = DB(str(tmp_path / "t.sqlite")); await db.open()
        gev._LOAD_MEMO.clear()
        await db.insert_event({"id": "e1", "event": "event.discovered", "created_at": _now(),
                               "payload": {"designation": "C-1", "location": "AAA-1", "title": "Help"}})
        a = await gev.load(db)
        assert a["C-1"]["status"] == "open"
        a["C-1"]["status"] = "scribbled"   # a caller's change never reaches the kept records
        await db.insert_event({"id": "e2", "event": "event.completed", "created_at": _now(),
                               "payload": {"designation": "C-1", "rewards": {"credits": 5}}})
        b = await gev.load(db)
        assert b["C-1"]["status"] == "completed" and b["C-1"]["rewards"] == {"credits": 5} and b["C-1"]["title"] == "Help"
        gev._LOAD_MEMO.clear()   # from scratch gives the same answer
        assert await gev.load(db) == b
        await db.close()
    asyncio.run(run())
