"""1.640.0: fleet edits and engine passes that cross both keep their changes; locked edits finish after the browser leaves."""
from corelib import *  # noqa: F401,F403

from rsweb import fleetmerge as fm
from rsweb import web_fleets


def test_merge_keeps_both_sides():
    base = [{"id": "a", "x": 1, "m": {"phase": "go", "flag": False}, "gone": 1}, {"id": "b"}, {"id": "c"}]
    mine = [{"id": "a", "x": 2, "m": {"phase": "go", "flag": True}}, {"id": "b"}, {"id": "new"}]   # c removed by me
    cur = [{"id": "a", "x": 1, "m": {"phase": "home", "flag": False}, "gone": 1, "y": 5}, {"id": "c"}, {"id": "other"}]   # b removed
    assert fm.merge_fleets(base, mine, cur) == [
        {"id": "a", "x": 2, "m": {"phase": "home", "flag": True}, "y": 5}, {"id": "new"}, {"id": "other"}]


def test_page_edit_survives_a_crossing_pass(client):
    eng = client.app.state.worker.automations
    client.portal.call(eng.save_fleets, [{"id": "f1", "name": "F1", "role": "explore", "home": "SOL", "wants": {}}])
    tick = client.portal.call(eng.fleets)             # a pass reads the list ...
    r = client.post("/fleets/f1/auto-scout", data={"auto_scout": "on", "scout_count": "4"}, headers=HX)
    assert r.status_code == 200                        # ... the page saves meanwhile ...
    tick[0]["tour"] = {"note": "pass"}
    client.portal.call(eng.save_fleets, tick)          # ... and the pass saves its own change
    f = client.portal.call(eng.fleets)[0]
    assert f["auto_scout"] is True and f["scout_count"] == 4 and f["tour"] == {"note": "pass"}


def test_pure_edit_needs_no_engine_lock(client):
    eng = client.app.state.worker.automations
    client.portal.call(eng.save_fleets, [{"id": "f1", "name": "F1", "role": "mining", "home": "SOL", "wants": {}}])
    client.portal.call(eng.lock.acquire)
    try:
        client.post("/fleets/f1/station", data={"station": "on"}, headers=HX)
    finally:
        client.portal.call(eng.lock.release)
    assert client.portal.call(eng.fleets)[0]["station"] is True


def test_locked_edit_answers_and_finishes_later(client, monkeypatch):
    eng = client.app.state.worker.automations
    client.portal.call(eng.save_fleets, [{"id": "f1", "name": "F1", "role": "mining", "home": "SOL", "wants": {}}])
    monkeypatch.setattr(web_fleets, "FLEET_REPLY_S", 0.2)
    client.portal.call(eng.lock.acquire)               # a long pass
    try:
        r = client.post("/fleets/f1/want", data={"type": "mining_drone", "qty": "3"}, headers=HX)
        assert "Saving" in r.text
        assert "mining_drone" not in client.portal.call(eng.fleets)[0]["wants"]
    finally:
        client.portal.call(eng.lock.release)

    async def settle():
        import asyncio
        while web_fleets._RUNNING:
            await asyncio.sleep(0.01)
    client.portal.call(settle)
    assert client.portal.call(eng.fleets)[0]["wants"]["mining_drone"] == 3
