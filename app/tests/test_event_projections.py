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


def test_kept_and_recent_rows_read_only_new_events(tmp_path):
    async def run():
        db = DB(str(tmp_path / "t.sqlite")); await db.open()
        await db.insert_event({"id": "m1", "event": "megastructure.contributed", "location": "AAA-OBJ-1", "created_at": _now(), "payload": {}})
        a = await db.kept_rows("t", "event='megastructure.contributed'")
        await db.insert_event({"id": "m2", "event": "megastructure.contributed", "location": "BBB-OBJ-1", "created_at": _now(), "payload": {}})
        b = await db.kept_rows("t", "event='megastructure.contributed'")
        assert len(a) == 1 and [r["location"] for r in b] == ["AAA-OBJ-1", "BBB-OBJ-1"]
        await db.execute("DELETE FROM events WHERE id='m1'")   # a kept event gone: read again from the start
        assert [r["location"] for r in await db.kept_rows("t", "event='megastructure.contributed'")] == ["BBB-OBJ-1"]
        since = "2000-01-01T00:00:00+00:00"
        await db.insert_event({"id": "d1", "event": "trade.completed", "created_at": _now(), "payload": {"x": 1}})
        r1 = await db.recent_rows("deals", "event IN ('trade.completed')", (), since)
        await db.insert_event({"id": "d2", "event": "trade.completed", "created_at": _now(), "payload": {"x": 2}})
        r2 = await db.recent_rows("deals", "event IN ('trade.completed')", (), since)
        assert len(r1) == 1 and len(r2) == 2
        await db.close()
    asyncio.run(run())


def test_life_ready_lets_passes_sit_out_a_slow_first_read(monkeypatch):
    """1.622.0: after a restart the life tables load in the background; passes that need them skip until they're in."""
    from rsweb import ops_rules
    gate = asyncio.Event()

    async def slow(db):
        await gate.wait()
        return {}, []

    monkeypatch.setattr(traffic, "life_sources", slow)
    monkeypatch.setattr(ops_rules, "LIFE_WAIT", 0.01)

    class Eng:
        db, _bg_tasks, lines = None, set(), []
        life_ready = ops_rules.OpsRules.life_ready

        def log(self, *a):
            self.lines.append(a)

    async def run():
        e = Eng()
        assert await e.life_ready() is False and await e.life_ready() is False
        assert len(e.lines) == 1   # said once
        gate.set()
        await asyncio.sleep(0)
        assert await e.life_ready() is True and e._life_ok
    asyncio.run(run())
