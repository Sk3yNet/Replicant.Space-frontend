"""Fixes from the 2026-12-20 health check: a home isn't dry while half the rigs mine or before a search ran there,
a stationed fleet's survey controller with no directive searches its home belt again, barren systems never picked."""
import json
from datetime import datetime, timedelta, timezone

from rsweb import pathing as pa
from rsweb import prospects as pr
from corelib import _enable
from test_ops import client  # noqa: F401  (fixture)


def _iso(h: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=h)).isoformat(timespec="seconds")


def test_barren_systems_are_never_a_next_home():
    rows = [{"star": "E", "score": 23, "status": "scanned", "barren": True},
            {"star": "B", "score": 20, "status": "scanned"}]
    star, _ = pa.choose({"home": "H"}, [], rows, {}, [], None, 60, {"E", "B"})
    assert star == "B"
    assert pa.choose({"home": "H"}, [], rows[:1], {}, [], None, 60, {"E"}) == (None, ["1 no belt or salvage"])


def test_still_mining_and_searched_since():
    devs = [{"device_code": f"R{i}", "device_type": "mining_rig", "location": "H-BELT-1", "tags": ["fleet:m"],
             "status": "mining (carbon)" if i < 2 else "idle"} for i in range(4)]
    assert pa.still_mining("fleet:m", "H", devs) == "2 of 4 miners are mining"
    devs[1]["status"] = "idle"
    assert pa.still_mining("fleet:m", "H", devs) is None
    state = {"belts": {"H-BELT-1": {"searches": [{"start": _iso(20), "minutes": 300}]}}}
    since = datetime.now(timezone.utc).timestamp() - 13 * 3600
    assert pa.searched_since(state, "H", None) and not pa.searched_since(state, "H", since)
    state["belts"]["H-BELT-1"]["searches"].append({"start": _iso(1), "minutes": 300})
    assert pa.searched_since(state, "H", since) and not pa.searched_since(state, "X", since)


def test_a_home_is_not_called_dry_on_old_history_or_while_half_mine(client):  # noqa: F811
    eng, db = client.app.state.worker.automations, client.app.state.db

    async def commandable(devices, stars=None, without=None, **kw):
        return {"HOMEA", "AHEADB"}
    eng.commandable = commandable
    stars = {"HOMEA": (0, 0, 0), "AHEADB": (5, 0, 0)}
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": k, "position": dict(zip("xyz", v))} for k, v in stars.items()]})
    for s in stars:
        belt = {"asteroid_belt": {"belts": [{"designation": f"{s}-BELT-1", "density": "dense", "resources": {"structural": "rich"}}]}}
        client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                           (s, json.dumps(belt), "2026-10-08T00:00:00+00:00"))
    rigs = [{"device_code": f"R{i}", "device_type": "mining_rig", "location": "HOMEA-BELT-1", "status": "idle",
             "tags": ["fleet:m1"]} for i in range(4)]
    relays = [{"device_code": f"REL{s}", "device_type": "ftl_relay", "location": f"{s}-5-L4", "status": "relaying", "tags": []}
              for s in stars]
    client.portal.call(db.kv_set, "devices", [*rigs, *relays])
    # an old visit's history: searches went from 1 h to 5 h → 'consider moving'
    sites = {f"S{i}": {"index": i, "first": _iso(30 + i), "closed": _iso(29 + i)} for i in range(3)}
    via = {"belts": {"HOMEA-BELT-1": {"searches": [{"drone": "D", "start": _iso(50), "end": _iso(49), "minutes": 60},
                                                   {"drone": "D", "start": _iso(40), "end": _iso(35), "minutes": 300}],
                                      "base_min": 60, "sites": sites}}}
    client.portal.call(db.kv_set, "viability", via)
    client.portal.call(eng.save_fleets, [{"id": "m1", "name": "Miner 1", "role": "mining", "home": "HOMEA", "station": True,
                                          "wants": {}, "auto_relocate": True, "arrived_home": "HOMEA", "arrived_at": _iso(13)}])
    assert client.portal.call(eng.pathing_pass, True) == []
    f = client.portal.call(eng.fleets)[0]
    assert "no belt search has run there" in f["path_note"] and not f.get("depleted_since")
    via["belts"]["HOMEA-BELT-1"]["searches"].append({"drone": "D", "start": _iso(2), "end": _iso(-3), "minutes": 300})
    client.portal.call(db.kv_set, "viability", via)
    client.portal.call(eng.pathing_pass, True)
    f = client.portal.call(eng.fleets)[0]
    assert f.get("depleted_since") and "looks dry: every belt" in f["path_note"]
    for r in rigs[:2]:
        r["status"] = "mining (structural)"
    client.portal.call(db.kv_set, "devices", [*rigs, *relays])
    client.portal.call(eng.pathing_pass, True)
    f = client.portal.call(eng.fleets)[0]
    assert not f.get("depleted_since") and f["path_note"] == "at HOMEA: not judged dry (2 of 4 miners are mining)"


def test_a_stationed_fleets_survey_controller_without_a_directive_searches_again(client):  # noqa: F811
    """Miner_7 at NERZOREA: A8E7CCA7 lost belt_search in the move, its 5 surveyors sat idle."""
    eng = _enable(client, "reopen_sites")
    db = client.app.state.db
    ctrl = {"device_code": "A8E7CCA7", "device_type": "ami_survey_controller", "location": "NERZ-BELT-1", "status": "idle",
            "ami_directive": None, "tags": ["fleet:miner-7"]}
    s1 = {"device_code": "BS1", "device_type": "belt_surveyor", "location": "NERZ-1-L4", "status": "idle", "tags": ["fleet:miner-7"]}
    s2 = {"device_code": "BS2", "device_type": "belt_surveyor", "location": "NERZ-1-L4", "status": "idle", "tags": ["fleet:miner-7"],
          "controller_device_code": "A8E7CCA7"}
    client.portal.call(db.kv_set, "devices", [ctrl, s1, s2])
    client.portal.call(db.kv_set, "managed_by", {"BS2": "A8E7CCA7"})
    client.portal.call(eng.save_fleets, [{"id": "miner-7", "name": "Miner_7", "role": "mining", "home": "NERZ", "station": True,
                                          "wants": {}}])
    out = client.portal.call(eng.rule_reopen_sites)
    assert "A8E7CCA7 → belt_search NERZ-BELT-1 (Miner_7)" in out
    job = [j for j in client.portal.call(eng.jobs) if j["rule"] == "reopen_sites"][-1]
    bodies = [s["body"] for s in job["steps"]]
    assert bodies[-2] == {"command": "set_directive", "directive": "belt_search", "configuration": {}}
    assert not any("(Miner_7)" in x for x in client.portal.call(eng.rule_reopen_sites))   # one job at a time


def test_prospect_score_marks_barren_systems():
    assert pr.score("E", {"star": "E"}, {}, [], 3.0, True).get("barren") is True
    assert not pr.score("E", {"star": "E"}, {"salvageable": 9000}, [], 3.0, True).get("barren")
    belt = {"asteroid_belt": {"belts": [{"designation": "E-BELT-1", "resources": {"carbon": "high"}}]}}
    assert not pr.score("E", belt, {}, [], 3.0, True).get("barren")


def test_a_stage_failing_every_tick_is_raised_as_an_error(client):  # noqa: F811
    """1.613.0: rock_chase_pass failed on every tick for a day; its one warning was lost among the unread."""
    eng, db = client.app.state.worker.automations, client.app.state.db

    async def broken():
        raise AttributeError("'float' object has no attribute 'total_seconds'")
    eng.rock_chase_pass = broken
    client.portal.call(eng.tick)
    assert "rock_chase_pass" in eng.engine_status()["failing_stages"]
    errors = lambda: [r["title"] for r in client.portal.call(db.fetchall, "SELECT title FROM notifications WHERE level='error'")]
    assert not any("rock_chase_pass" in t for t in errors())
    eng.stage_failing["rock_chase_pass"] = _iso(0.6)
    client.portal.call(eng.tick)
    client.portal.call(eng.tick)
    assert sum("rock_chase_pass has failed on every tick" in t for t in errors()) == 1   # once
    async def fine():
        return []
    eng.rock_chase_pass = fine
    client.portal.call(eng.tick)
    assert "rock_chase_pass" not in eng.engine_status()["failing_stages"]
