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
