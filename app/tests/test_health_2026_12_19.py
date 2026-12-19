"""Fixes from the 2026-12-19 health check: idle rigs at a full rock, the `ferry` tag on idle controllers (tested in
test_logistics), relocation churn."""
import json
from datetime import datetime, timedelta, timezone

from rsweb import pathing as pa
from rsweb import rockmining as rm
from test_ops import client  # noqa: F401  (fixture)
from test_rockmining import CFG, rig, rock


def test_idle_rigs_at_a_full_rock_are_not_restarted():
    """Chaser_2: 5 rigs at a medium rock (2 slots) and the 3 idle ones refused every pass."""
    objs = {"A-OBJ-1": rock()}
    devs = [rig("R1", "A-OBJ-1", "mining (volatiles)"), rig("R2", "A-OBJ-1", "mining (volatiles)"),
            rig("R3", "A-OBJ-1"), rig("R4", "A-OBJ-1")]
    state = {c: {"rock": "A-OBJ-1", "resource": "volatiles"} for c in ("R1", "R2")}
    assert rm.plan(objs, devs, CFG, set(), state)["start"] == []                    # both slots ours
    devs = [rig("R3", "A-OBJ-1"), rig("R4", "A-OBJ-1"), rig("R5", "A-OBJ-1")]
    assert [x["code"] for x in rm.plan(objs, devs, CFG, set(), {})["start"]] == ["R3", "R4"]   # no more than its slots
    assert rm.plan(objs, devs, CFG, set(), {}, full={"A-OBJ-1"})["start"] == []    # the game said full (others' rigs)


def test_a_dry_home_is_left_only_for_a_clearly_better_one():
    rows = [{"star": "H", "score": 25, "status": "scanned"}, {"star": "B", "score": 28, "status": "scanned"}]
    reach = {"H", "B"}
    star, note = pa.choose({"home": "H"}, [], rows, {}, [], None, 60, reach, gain=1.2)
    assert star is None and "under 1.2× H's 25" in note[0]
    rows[1]["score"] = 30
    assert pa.choose({"home": "H"}, [], rows, {}, [], None, 60, reach, gain=1.2)[0] == "B"
    rows[1]["score"] = 28
    assert pa.choose({"home": "H"}, [], rows, {}, [], None, 60, reach)[0] == "B"   # no gain asked (a ward, out of radius)


def test_a_fleet_stays_12_hours_after_arriving(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pa, "STAY_HOURS", 12.0)
    eng, db = client.app.state.worker.automations, client.app.state.db

    async def commandable(devices, stars=None, without=None, **kw):
        return {"HOMEA", "AHEADB"}
    eng.commandable = commandable
    stars = {"HOMEA": (0, 0, 0), "AHEADB": (5, 0, 0)}
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": k, "position": dict(zip("xyz", v))} for k, v in stars.items()]})
    belt = {"asteroid_belt": {"belts": [{"designation": "X", "density": "dense", "resources": {"structural": "rich"}}]}}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("AHEADB", json.dumps(belt), "2026-10-08T00:00:00+00:00"))
    ctrl = {"device_code": "C1", "device_type": "ami_mining_controller", "location": "HOMEA-6-L4", "status": "coordinating",
            "tags": ["fleet:m1"], "ami_directive": {"name": "gather_salvage", "_eval_state": "depleted:recalling"}}
    rigs = [{"device_code": f"R{i}", "device_type": "mining_rig", "location": "HOMEA-6-L4", "status": "idle", "tags": ["fleet:m1"]}
            for i in range(2)]
    relays = [{"device_code": f"REL{s}", "device_type": "ftl_relay", "location": f"{s}-5-L4", "status": "relaying", "tags": []}
              for s in ("HOMEA", "AHEADB")]
    client.portal.call(db.kv_set, "devices", [ctrl, *rigs, *relays])
    old = "2026-10-01T00:00:00+00:00"
    client.portal.call(eng.save_fleets, [{"id": "m1", "name": "Miner 1", "role": "mining", "home": "HOMEA", "station": True,
                                          "wants": {}, "auto_relocate": True, "idle_since": old}])
    assert client.portal.call(eng.pathing_pass, True) == []        # arrival noted now: no judging for 12 h
    f = client.portal.call(eng.fleets)[0]
    assert f["arrived_home"] == "HOMEA" and f["arrived_at"]
    items = client.portal.call(eng.fleets)
    items[0]["arrived_at"] = (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat(timespec="seconds")
    client.portal.call(eng.save_fleets, items)
    assert client.portal.call(eng.pathing_pass, True) == ["Miner 1: next home AHEADB"]
