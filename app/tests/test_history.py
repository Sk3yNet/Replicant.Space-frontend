import asyncio
from datetime import datetime, timedelta, timezone

from rsweb import history
from rsweb.db import DB

NOW = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)


def _iso(days, h=0):
    return (NOW - timedelta(days=days, hours=h)).isoformat(timespec="seconds")


async def _ev(db, i, event, days, device="AAAA0001"):
    await db.insert_event({"id": f"e{i}", "event": event, "device_code": device, "created_at": _iso(days)})
    await db.execute("UPDATE events SET received_at=? WHERE id=?", (_iso(days), f"e{i}"))


def test_old_events_go_but_kept_kinds_and_each_devices_newest_stay(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        await _ev(db, 1, "travel.arrived", 40)
        await _ev(db, 2, "travel.arrived", 35)             # this device's newest arrival: stays
        await _ev(db, 3, "scan.completed", 40)             # read back for ever
        await _ev(db, 4, "ami.survey.digest", 40, "BBBB0002")
        await _ev(db, 10, "ami.survey.digest", 9, "BBBB0002")   # digests keep a week
        await _ev(db, 11, "ami.survey.digest", 3, "BBBB0002")
        await _ev(db, 5, "ami.survey.digest", 1, "BBBB0002")
        await _ev(db, 6, "ami.device_adopted", 40, "BBBB0002")
        await _ev(db, 7, "event.completed", 40)
        await _ev(db, 9, "print.completed", 45)
        await _ev(db, 8, "print.completed", 10)            # inside the month
        assert await history.prune_events(db, NOW) == (4, True)
        left = {r["id"] for r in await db.fetchall("SELECT id FROM events")}
        assert left == {"e2", "e3", "e5", "e6", "e7", "e8", "e11"}
        assert await history.prune_events(db, NOW) == (0, True)
        await db.close()
    asyncio.run(go())


def test_history_older_than_a_week_becomes_one_value_a_day(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        for days in (10, 2):
            for h, qty in ((1, 5.0), (2, 7.0), (3, 9.0)):
                await db.execute("INSERT INTO inventory_history(ts, resource, qty) VALUES(?,?,?)", (_iso(days, -h), "iron", qty))
                await db.execute("INSERT INTO metric_history(ts, metric, value) VALUES(?,?,?)", (_iso(days, -h), "req_open", qty))
        for _ in range(2):   # a second run changes nothing
            await history.thin_history(db, NOW)
            inv = await db.fetchall("SELECT ts, qty FROM inventory_history ORDER BY ts")
            assert [r["qty"] for r in inv] == [9.0, 5.0, 7.0, 9.0]          # the old day's last reading, the recent day whole
            met = await db.fetchall("SELECT ts, value FROM metric_history ORDER BY ts")
            assert [r["value"] for r in met] == [7.0, 5.0, 7.0, 9.0]        # the old day's average
            assert met[0]["ts"] == "2026-11-02T12:00:00+00:00"
        await db.close()
    asyncio.run(go())


def test_daily_runs_once_a_day(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        await _ev(db, 1, "travel.arrived", 40)
        await _ev(db, 2, "travel.arrived", 39)
        assert await history.daily(db, NOW) == 1
        assert await history.daily(db, NOW + timedelta(hours=3)) is None
        assert await history.daily(db, NOW + timedelta(hours=25)) == 0
        await db.close()
    asyncio.run(go())


def test_records_a_season_reset_wiped_go_at_once(tmp_path):
    async def go():
        from rsweb import season
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        await db.kv_set(season.RESET_KV, {"at": _iso(3), "number": 4})
        await _ev(db, 1, "scan.completed", 5)              # before the reset: wiped
        await _ev(db, 2, "event.discovered", 4)
        await _ev(db, 3, "system.object_detected", 4)
        await _ev(db, 4, "scan.completed", 1)              # after it: stays
        await _ev(db, 5, "bobnet.new", 5)                  # not wiped by a season
        await _ev(db, 6, "eventful.other", 5)              # only the event. prefix
        assert await history.prune_wiped(db) == (3, True)
        assert {r["id"] for r in await db.fetchall("SELECT id FROM events")} == {"e4", "e5", "e6"}
        await db.close()
    asyncio.run(go())


def test_compaction_runs_once_and_shrinks_the_file(tmp_path):
    async def go():
        import os
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        for i in range(400):
            await db.kv_set(f"big{i}", "x" * 20000)
        await db.execute("DELETE FROM kv WHERE key LIKE 'big%'")
        await db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = os.path.getsize(db.path)
        rec = await history.compact_once(db)
        assert rec["state"] == "done" and os.path.getsize(db.path) < before / 4
        assert await history.compact_once(db) is None
        await db.kv_set("after", 1)
        assert await db.kv_get("after") == 1
        await db.close()
    asyncio.run(go())


def test_compaction_tries_again_after_a_locked_database(tmp_path):
    async def go():
        from datetime import datetime, timedelta, timezone
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        for i in range(400):
            await db.kv_set(f"big{i}", "x" * 20000)
        await db.execute("DELETE FROM kv WHERE key LIKE 'big%'")
        old = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()
        await db.kv_set(history.COMPACT_KV, {"at": old, "state": "failed", "error": "database table is locked"})
        rec = await history.compact_once(db)
        assert rec["state"] == "done" and rec["tries"] == 2 and "error" not in rec
        await db.kv_set(history.COMPACT_KV, {"at": old, "state": "failed", "tries": history.COMPACT_TRIES})
        assert await history.compact_once(db) is None        # given up
        await db.kv_set(history.COMPACT_KV, {"at": datetime.now(timezone.utc).isoformat(), "state": "failed"})
        assert await history.compact_once(db) is None        # not within half an hour
        await db.close()
    asyncio.run(go())


def test_command_log_and_bell_are_pruned(tmp_path):
    """Joe 2026-11-22: hand commands and read notifications keep a month, automation commands a week (uploads kept),
    quiet unread notifications a month; unread errors stay until read."""
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        rows = [(40, "you", "/devices/A"), (40, "automation", "/devices/E/upload"), (20, "you", "/devices/B"),
                (20, "automation", "/devices/C"), (20, "automation", "/devices/D/upload"), (2, "automation", "/devices/F")]
        for days, user, path in rows:
            await db.execute("INSERT INTO actions(at, user, method, path, status) VALUES(?,?,?,?,200)", (_iso(days), user, "POST", path))
        for days, level, read in ((40, "info", 1), (40, "info", 0), (40, "error", 0), (40, "done", 0), (5, "info", 1)):
            await db.execute("INSERT INTO notifications(level, title, created_at, read) VALUES(?,?,?,?)", (level, "t", _iso(days), read))
        assert await history.prune_logs(db, NOW) == (6, True)
        assert [r["path"] for r in await db.fetchall("SELECT path FROM actions ORDER BY id")] == \
            ["/devices/B", "/devices/D/upload", "/devices/F"]
        assert [(r["level"], r["read"]) for r in await db.fetchall("SELECT level, read FROM notifications ORDER BY id")] == \
            [("error", 0), ("info", 1)]
        assert await history.prune_logs(db, NOW) == (0, True)
        await db.close()
    asyncio.run(go())


def test_old_rows_are_stamped_in_steps_then_dropped_by_range(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        old = history.STAMP_ROWS, history.STAMP_STEPS, history.DEL_CHUNK, history.BATCH
        history.STAMP_ROWS, history.STAMP_STEPS, history.DEL_CHUNK, history.BATCH = 3, 1, 2, 2
        try:
            for i in range(5):
                await _ev(db, 100 + i, "travel.arrived", 41, f"D{i:07d}")
                await _ev(db, i, "travel.arrived", 40, f"D{i:07d}")      # each device's newest: kept
            await _ev(db, 999, "scan.completed", 40)                      # kept with no time limit
            await _ev(db, 998, "ami.mining.digest", 9)                    # a week: goes (newest of its own, though)
            await _ev(db, 997, "ami.mining.digest", 8)
            # as stored before 1.612.0: no lifetimes, no newest list
            await db.execute("UPDATE events SET life=NULL")
            await db.execute("DELETE FROM event_latest")
            calls, total, done = 0, 0, False
            while not done:
                n, done = await history.prune_events(db, NOW, max_batches=1)
                total, calls = total + n, calls + 1
                assert calls < 40
            assert calls > 3                                              # stamped and deleted a few rows at a time
            left = {r["id"] for r in await db.fetchall("SELECT id FROM events")}
            assert left == {f"e{i}" for i in range(5)} | {"e999", "e997"}
            assert total == 6
            # a new arrival takes over as the newest; the one before it drops back to a month
            await _ev(db, 50, "travel.arrived", 1, "D0000000")
            lives = {r["id"]: r["life"] for r in await db.fetchall("SELECT id, life FROM events WHERE device_code='D0000000'")}
            assert lives == {"e0": history.MONTH, "e50": history.FOREVER}
            idx = await db.fetchall("SELECT name FROM sqlite_master WHERE name='ix_events_life'")
            assert idx
        finally:
            history.STAMP_ROWS, history.STAMP_STEPS, history.DEL_CHUNK, history.BATCH = old
        await db.close()
    asyncio.run(go())


def test_old_salvage_messages_dropped_and_raw_copies_cleared(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        rows = [("1", "Salvage discovered: Mineral Deposit", "2026-10-01T09:00:00-05:00"),   # old salvage: dropped
                ("2", "Salvage discovered: Habitat", "2026-11-10T09:00:00-05:00"),          # recent salvage: kept
                ("3", "Message from Ledger: Project Assignment", "2026-10-01T09:00:00-05:00")]   # old story: kept
        for i, title, at in rows:
            await db.execute("INSERT INTO game_messages(id, title, body, created_at, payload) VALUES(?,?,?,?,?)",
                             (i, title, "x", at, '{"raw": 1}'))
        await history.thin_history(db, NOW)
        left = await db.fetchall("SELECT id, payload FROM game_messages ORDER BY id")
        assert left == [{"id": "2", "payload": None}, {"id": "3", "payload": None}]
        await db.close()
    asyncio.run(go())


def test_latest_event_reads_through_event_latest_and_systems_ver_moves(tmp_path):
    """2.0.0: "newest event of these kinds for a device" is one event_latest row and one primary-key read, and the
    stored-survey memo key is a counter kept by triggers (no COUNT(*) / MAX(updated_at) over every survey)."""
    import asyncio
    from rsweb.db import DB
    from rsweb.lost import gone_rows

    async def go():
        db = DB(str(tmp_path / "l.sqlite"))
        await db.open()
        n = iter(range(100))

        async def ev(event, dev, **p):
            await db.insert_event({"id": f"e{next(n)}", "event": event, "device_code": dev, "payload": p})
        await ev("directive.set", "C1", directive="mine")
        await ev("directive.cleared", "C1")
        await ev("directive.set", "C2", directive="haul")
        await ev("travel.departed", "C1", origin="A-1")
        row = await db.latest_event("C1", prefix="directive.", cols="event, payload")
        assert row["event"] == "directive.cleared"
        assert (await db.latest_event("C2", ("directive.set", "directive.cleared")))["event"] == "directive.set"
        assert await db.latest_event("C3", prefix="directive.") is None
        seqs = await db.latest_seqs(prefix="directive.")
        assert set(seqs) == {"C1", "C2"}
        assert [r["device_code"] for r in await db.events_by_seq(seqs.values(), cols="device_code")] == ["C1", "C2"]
        # gone for good: destroyed counts, a changed_owner that was received does not
        await ev("device.destroyed", "D1")
        await ev("device.changed_owner", "D2", received=True)
        await ev("device.changed_owner", "D3", to_replicant="R9")
        assert {r["device_code"] for r in await gone_rows(db, ["D1", "D2", "D3", "D4"])} == {"D1", "D3"}
        # incremental prefix folds read only the new rows
        top = (await db.fetchone("SELECT MAX(seq) AS s FROM events"))["s"]
        await ev("directive.completed", "C2")
        assert [r["event"] for r in await db.new_events("seq, event", top, "directive.")] == ["directive.completed"]
        assert await db.events_after(top) == "events NOT INDEXED"
        assert await db.events_after(0) == "events"
        v0 = await db.systems_ver()
        await db.execute("INSERT INTO systems(star, data, updated_at) VALUES('S', '{}', 'x')")
        v1 = await db.systems_ver()
        await db.execute("DELETE FROM systems WHERE star='S'")
        assert v0 < v1 < await db.systems_ver()
        await db.close()
    asyncio.run(go())



def test_tick_takes_the_engine_lock_per_stage():
    """2.1.0: a task waiting for the engine lock gets it between two stages of a tick, not after the whole tick."""
    import asyncio
    import re
    import rsweb.automations as au
    from rsweb.engine_base import EngineLock

    order: list[str] = []

    async def go():
        eng = au.AutomationEngine.__new__(au.AutomationEngine)
        eng.lock = EngineLock()
        eng.stage, eng.tick_n, eng.stage_errors, eng.stage_failing = None, 0, {}, {}
        gate = asyncio.Event()

        async def nothing(*a, **k):
            return None

        async def first():
            order.append("stage 1")
            gate.set()
            await asyncio.sleep(0.05)

        async def second():
            order.append("stage 2")

        async def held():
            return False
        src = open(au.__file__).read()
        loop = src[src.index("for stage in ("):]
        for n in set(re.findall(r'"(\w+)"', loop[:loop.index("):")])):
            setattr(eng, n, nothing)
        for n in ("note_tick", "outage_pass", "wedge_pass", "broken_pass", "ghost_pass", "job_pass", "log"):
            setattr(eng, n, nothing)
        eng.held, eng.focused = held, (lambda: False)
        eng.season_snapshot_pass, eng.evacuate_pass = first, second

        async def other():
            await gate.wait()
            async with eng.lock:
                order.append("other")
        t = asyncio.create_task(other())
        await eng.tick()
        await t
    asyncio.run(go())
    assert order == ["stage 1", "other", "stage 2"]


def test_frozen_views_refuse_changes_and_copy_plain():
    """2.2.0: the shared device view refuses changes; copies (dict(), copy, deepcopy, thaw) are plain and changeable."""
    import copy
    import json
    import marshal
    import pytest
    from rsweb.frozen import FrozenError, freeze, plain, thaw
    v = freeze([{"device_code": "A", "tags": ["x"]}])
    with pytest.raises(FrozenError):
        v[0]["tags"] = []
    with pytest.raises(FrozenError):
        v[0]["tags"].append("y")
    with pytest.raises(FrozenError):
        v.append({})
    d = dict(v[0])
    d["tags"] = ["z"]
    deep = copy.deepcopy(v)
    deep[0]["tags"].append("y")
    assert thaw(v)[0]["tags"] == ["x"] and type(thaw(v)[0]) is dict
    assert json.loads(json.dumps(v)) == [{"device_code": "A", "tags": ["x"]}]
    marshal.dumps(plain(v))   # what kv_set stores for rows
    assert plain(d) is d
    from rsweb import frozen
    frozen.RAISED.clear()   # this test's own refusals


def test_a_stage_caught_changing_the_view_runs_on_copies_after(monkeypatch):
    """Live, a stage that changes the shared view isn't left failing: it's logged once and gets copies from then on."""
    import asyncio
    import rsweb.automations as au
    from rsweb.engine_base import EngineLock
    from rsweb.frozen import VIEWS, freeze
    monkeypatch.delenv("RS_STRICT_VIEWS", raising=False)
    logged = []

    async def go():
        eng = au.AutomationEngine.__new__(au.AutomationEngine)
        eng.lock, eng.no_views = EngineLock(), set()

        async def log(rule, text, level="info", **k):
            logged.append(text)
        eng.log = log
        seen = []

        async def fn():
            seen.append(VIEWS.get())
            if VIEWS.get():
                freeze({"a": 1})["a"] = 2
        await eng._guarded("demo", fn)
        await eng._guarded("demo", fn)
        return seen
    assert asyncio.run(go()) == [True, False]
    assert logged and "demo changed the shared device list" in logged[0]
    from rsweb import frozen
    frozen.RAISED.clear()


def test_derived_index_is_kept_per_view_and_rebuilt_for_plain_lists():
    from rsweb import frozen, logistics
    calls = []

    def build(v):
        calls.append(1)
        return len(v)
    view = frozen.freeze([{"device_code": "A"}])
    assert frozen.derived(view, "t", build) == 1 and frozen.derived(view, "t", build) == 1 and len(calls) == 1
    plain = [{"device_code": "A"}]
    frozen.derived(plain, "t", build)
    frozen.derived(plain, "t", build)
    assert len(calls) == 3
    devs = frozen.freeze([{"device_code": "C1"}, {"device_code": "M1", "device_type": "replicant_matrix",
                                                  "stowed_in_device_code": "C1"}, {"device_code": "C2"}])
    assert logistics.holds_replicant(devs[0], devs) and not logistics.holds_replicant(devs[2], devs)


def test_system_resources_fold_matches_each_systems_own_history_and_follows_new_events(tmp_path):
    from rsweb import targets

    async def go():
        db = DB(str(tmp_path / "f.sqlite"))
        await db.open()
        n = 0

        async def ev(event, loc, payload):
            nonlocal n
            n += 1
            await db.insert_event({"id": f"r{n}", "event": event, "star": loc.split("-")[0], "location": loc,
                                   "payload": payload, "created_at": _iso(0)})
        await ev("mining.started", "ABC-BELT-1", {"site": "ABC-BELT-1-SITE-1", "resource_type": "iron"})
        await ev("salvage.discovered", "ABC-3", {"designation": "ABC-3-SAL-1", "name": "wreck", "resources": {"iron": 50}})
        await ev("mining.started", "XYZ-BELT-2", {"site": "XYZ-BELT-2-SITE-4", "resource_type": "ice"})
        targets._fold["db"] = None
        a = await targets.system_resources(db, "ABC")
        assert targets._fold.get("ready") and set(targets._fold["by"]) == {"ABC", "XYZ"}
        assert {s["code"] for s in a["sites"]} == {"ABC-BELT-1-SITE-1"}
        await ev("site.depleted", "ABC-BELT-1", {"site": "ABC-BELT-1-SITE-1"})
        b = await targets.system_resources(db, "ABC")
        hist = await targets._res_history(db, "ABC", None)
        assert targets._fold["by"]["ABC"]["depleted"] == hist[0] == {"ABC-BELT-1-SITE-1"}
        assert targets._fold["by"]["ABC"]["salvage"].keys() == hist[2].keys()
        assert b is not a
        targets._fold["db"] = None   # a restart: the saved fold is read back, no history read
        await targets.system_resources(db, "XYZ")
        assert targets._fold["by"]["ABC"]["depleted"] == {"ABC-BELT-1-SITE-1"} and "XYZ" in targets._fold["by"]
        await db.close()
    asyncio.run(go())


def test_frozen_device_view_refreezes_only_changed_rows(tmp_path):
    async def go():
        db = DB(str(tmp_path / "v.sqlite"))
        await db.open()
        await db.kv_set("devices", [{"device_code": "A", "tags": ["x"]}, {"device_code": "B", "tags": []}])
        v1 = await db.kv_frozen("devices")
        assert await db.kv_frozen("devices") is v1
        await db.kv_set("devices", [{"device_code": "A", "tags": ["x"]}, {"device_code": "B", "tags": ["y"]},
                                    {"device_code": "C"}])
        v2 = await db.kv_frozen("devices")
        assert v2 is not v1 and v2[0] is v1[0] and v2[1] is not v1[1]
        assert [d["device_code"] for d in v2] == ["A", "B", "C"] and v2[1]["tags"] == ["y"]
        await db.close()
    asyncio.run(go())
