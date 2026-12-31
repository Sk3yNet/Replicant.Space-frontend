"""2.3.0 process split: the page process (RS_ROLE=web) sees what the core writes, and never writes itself."""
import asyncio

import pytest

from rsweb import db as dbm
from rsweb.db import DB


def _pair(tmp_path, monkeypatch):
    path = str(tmp_path / "s.sqlite")
    monkeypatch.setattr(dbm, "ROLE", "core")
    core = DB(path)
    monkeypatch.setattr(dbm, "ROLE", "web")
    web = DB(path)
    return core, web


def test_page_process_sees_core_writes_and_cannot_write(tmp_path, monkeypatch):
    async def run():
        core, web = _pair(tmp_path, monkeypatch)
        await core.open()
        await web.open()
        try:
            await core.kv_set("bookmarks", {"items": [1]})
            web._sync["at"] = 0.0
            assert (await web.kv_get("bookmarks")) == {"items": [1]}
            await core.kv_set("bookmarks", {"items": [1, 2]})
            web._sync["at"] = 0.0
            assert (await web.kv_get("bookmarks")) == {"items": [1, 2]}
            with pytest.raises(dbm.NeedsCore):
                await web.kv_set("bookmarks", {"items": []})
            assert (await core.kv_get("bookmarks")) == {"items": [1, 2]}
        finally:
            await web.close()
            await core.close()
    asyncio.run(run())


def test_core_prunes_old_change_rows(tmp_path, monkeypatch):
    async def run():
        core, web = _pair(tmp_path, monkeypatch)
        monkeypatch.setattr(dbm, "CHANGES_KEEP", 5)
        await core.open()
        try:
            for i in range(30):
                await core.kv_set(f"k{i}", i)
            web_rows = await core.fetchall("SELECT id FROM kv_changes WHERE src = 'web'")
            assert not web_rows
            core._sync["at"] = 0.0
            await core.sync_others(True)
            n = (await core.fetchone("SELECT COUNT(*) AS n FROM kv_changes"))["n"]
            assert n <= 30   # rows past the keep window go once the core has read past them
            core._sync["id"] = 30
            core._sync["at"] = 0.0
            await core.sync_others(True)
            assert (await core.fetchone("SELECT COUNT(*) AS n FROM kv_changes"))["n"] < 10
        finally:
            await core.close()
    asyncio.run(run())


def test_pruning_the_change_log_keeps_the_kept_memos(tmp_path, monkeypatch):
    async def run():
        core, _web = _pair(tmp_path, monkeypatch)
        monkeypatch.setattr(dbm, "CHANGES_KEEP", 5)
        await core.open()
        try:
            for i in range(30):
                await core.kv_set(f"k{i}", i)
            kept, every = core.gen["kept"], core.gen["all"]
            core._sync["id"] = 30
            core._sync["at"] = 0.0
            await core.sync_others(True)
            assert (await core.fetchone("SELECT COUNT(*) AS n FROM kv_changes"))["n"] < 10
            assert (core.gen["kept"], core.gen["all"]) == (kept, every)
        finally:
            await core.close()
    asyncio.run(run())


def test_page_view_in_the_page_process_goes_to_the_core(tmp_path, monkeypatch):
    """2.13.1: touch_visit wrote in the page process, so every full page load was drawn twice (once in the core)."""
    from rsweb import corefwd, notify

    sent = []

    class Client:
        async def post(self, path, json=None, timeout=None):
            sent.append((path, json))

    monkeypatch.setattr(corefwd, "client", lambda: Client())

    async def run():
        core, web = _pair(tmp_path, monkeypatch)
        await core.open()
        await web.open()
        try:
            v = await notify.touch_visit(web, "a@b.c", 30)   # no NeedsCore
            assert v["new_visit"]
            await asyncio.sleep(0.05)
            assert sent and sent[0][0] == "/_core/visit" and sent[0][1]["new"] is True
            await notify.save_visit(core, {k: sent[0][1].get(k) for k in notify.VISIT_FIELDS}, True)
            web._sync["at"] = 0.0
            v2 = await notify.touch_visit(web, "a@b.c", 30)
            assert not v2["new_visit"]
            await corefwd.kv_save(web, "loadout_audit", {"open": []})   # no NeedsCore either
            await asyncio.sleep(0.05)
            assert sent[-1] == ("/_core/kv", {"key": "loadout_audit", "value": {"open": []}})
        finally:
            await web.close()
            await core.close()
    asyncio.run(run())


def test_a_path_that_needed_the_core_goes_there_at_once(monkeypatch):
    from rsweb import corefwd
    monkeypatch.setattr(corefwd, "learned", set())
    scope = {"type": "http", "method": "GET", "path": "/messages"}
    assert not corefwd.forwarded_now(scope)
    corefwd.learned.add("/messages")
    assert corefwd.forwarded_now(scope)


def test_a_survey_the_core_stores_starts_over_only_that_systems_memos(tmp_path, monkeypatch):
    """2.13.2: any survey write started every per-system memo over in the page process (Mining prospects 133 s)."""
    async def run():
        core, web = _pair(tmp_path, monkeypatch)
        await core.open()
        await web.open()
        try:
            web._sync["at"] = 0.0
            await web.sync_others(True)
            all0, a0, b0 = web.gen["all"], web.star_gen.get("AAA", 0), web.star_gen.get("BBB", 0)
            await core.execute("INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)", ("AAA", "{}", "x"))
            await core.execute("UPDATE systems SET data=? WHERE star=?", ("{}", "AAA"))
            web._sync["at"] = 0.0
            await web.sync_others(True)
            assert web.gen["all"] == all0
            assert web.star_gen.get("AAA", 0) > a0 and web.star_gen.get("BBB", 0) == b0
        finally:
            await web.close()
            await core.close()
    asyncio.run(run())
