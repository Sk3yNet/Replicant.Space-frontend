"""Fixes from the 2026-12-21 health check: a mined-out (depleted) rock still flying keeps its pile shipped and holds the
next launch, rigs get off at a rock only as far as it has slots, devices without a hold are never told to load."""
from datetime import datetime, timedelta, timezone

from rsweb import rockchase as rc
from rsweb import rockmining as rm
from rsweb.chase_engine import ChaseMixin


def _eta(h: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=h)).isoformat(timespec="seconds")


def _rock(status="active", h=5.0, mass="medium", left=None):
    return {"designation": "R-OBJ-1", "status": status, "impact_eta": _eta(h), "mass_class": mass,
            "resource_sites": [{"resources_remaining_pct": left or {"volatiles": 0, "carbon": 0}}]}


def test_a_depleted_rock_is_open_but_never_minable():
    objs = {"R-OBJ-1": _rock("depleted")}
    assert "R-OBJ-1" in rm.open_rocks(objs)
    objs["R-OBJ-1"]["resource_sites"][0]["resources_remaining_pct"] = {"volatiles": 40}   # stale numbers
    assert rm.minable(objs, {"priority": "volatiles"}) == {}
    assert "R-OBJ-1" not in rm.open_rocks({"R-OBJ-1": _rock("impacted")})


class _Eng(ChaseMixin):
    pass


def test_a_depleted_rock_with_a_pile_holds_the_launch_and_keeps_the_shuttle():
    eng = _Eng()
    ctx = {"objs": {"R-OBJ-1": _rock("depleted"), "R-OBJ-2": _rock()},
           "inv": {"R-OBJ-1": {"volatiles": 4874.0, "carbon": 2127.0}}}
    run = {"left": ["R-OBJ-1"], "arrived": "R-OBJ-2", "target": "R-OBJ-2", "phase": "mining"}
    assert eng._chase_cleared(run, ctx, "R-OBJ-1") is False   # live: RENGRELOR-OBJ-39 launched over OBJ-38's pile
    assert eng._chase_leftover(run, ctx, "R-OBJ-2") == "R-OBJ-1"   # the freighters finish the old pile first
    ctx["inv"]["R-OBJ-1"] = {}
    assert eng._chase_cleared(run, ctx, "R-OBJ-1") is True
    ctx["inv"]["R-OBJ-1"] = {"volatiles": 10.0}
    ctx["objs"]["R-OBJ-1"]["impact_eta"] = _eta(0.5)   # its evacuation hour has come
    assert eng._chase_cleared(run, ctx, "R-OBJ-1") is True


def _rig(code, cap=90.0, loc="R-KUIPER", status="idle"):
    return {"device_code": code, "device_type": "mining_rig", "features": ["fracture"], "location": loc,
            "status": status, "operational_capacity": cap}


def test_only_as_many_rigs_get_off_as_the_rock_has_slots():
    eng = _Eng()
    rigs = [_rig("A", 50), _rig("B", 99), _rig("C", 80), _rig("D", 95), _rig("E", 70)]
    k = {"rigs": rigs}
    ctx = {"objs": {"R-OBJ-1": _rock()}, "full": {}}
    aboard = [(d["device_code"], "stow") for d in rigs]
    room = eng._rock_room(ctx, k, "R-OBJ-1", {c for c, _ in aboard})
    assert room == 2
    steps = eng._arrive_steps(k, aboard, "CAR", "R-OBJ-1", "volatiles", room=room)
    started = [s["path"].split("/")[-1] for s in steps if (s.get("body") or {}).get("command") == "start_mining"]
    deployed = [s["path"].split("/")[-1] for s in steps if (s.get("body") or {}).get("command") == "deploy"]
    assert started == ["B", "D"] and deployed == ["B", "D"]   # the two most operational; the rest stay aboard
    rigs[0].update(location="R-OBJ-1", status="mining (volatiles)")   # one of ours mines there already
    assert eng._rock_room(ctx, k, "R-OBJ-1", {"B", "C"}) == 1
    ctx["full"]["R-OBJ-1"] = "now"
    assert eng._rock_room(ctx, k, "R-OBJ-1", {"B"}) == 0
    ctx["objs"]["R-OBJ-1"].pop("mass_class")
    assert eng._rock_room({"objs": ctx["objs"], "full": {}}, k, "R-OBJ-1") is None
    # no carrier: only the rigs that flew there start
    steps = eng._arrive_steps(k, [], None, "R-OBJ-1", "volatiles", flown={"C"})
    assert [s["path"].split("/")[-1] for s in steps] == ["C"]


def test_devices_without_a_hold_load_nothing():
    pile = {"volatiles": 4874.0, "silicates": 1789.0}
    assert rc.ship_take(pile, _rig("A")) == {}
    assert rc.ship_take(pile, {"device_code": "F", "features": ["transport"]}) == {"volatiles": 4874, "silicates": 1789}
    assert rc.ship_take(pile, {"device_code": "F", "cargo_capacity": 500, "cargo_used": 0}, ["silicates"]) == {"silicates": 500}


def test_hub_reserve_tops_up_a_hub_below_its_two_days():
    from rsweb import hubreserve as hr
    hist = {"SOLARES": {"volatiles": [("t0", 23000.0), ("t1", 15000.0), ("t2", 16000.0), ("t3", 11900.0)],
                        "carbon": [("t0", 200000.0), ("t1", 199000.0)]}}
    assert hr.daily_use(hist["SOLARES"]) == {"volatiles": 6050.0, "carbon": 500.0}   # deliveries in don't offset use
    spots = {"SOLARES": ["SOLARES-BELT-1", "SOLARES-4-L4"], "FALQUORYX": ["FALQUORYX-BELT-1"]}
    inv = {"SOLARES-BELT-1": {"volatiles": 7900.0, "carbon": 199000.0}, "SOLARES-4-L4": {"volatiles": 1000.0},
           "FALQUORYX-BELT-1": {"volatiles": 328000.0}}
    rows = hr.rows(spots, hist, inv)
    assert len(rows) == 1
    r = rows[0]
    assert r["code"] == "reserve:SOLARES" and r["location"] == "SOLARES-BELT-1"
    assert r["target"] == {"volatiles": 2 * 6050 - 1000}   # the other spot's 1,000 counts toward the two days
    assert not r["urgent"] and "1.5 days" in r["label"]
    inv["SOLARES-BELT-1"]["volatiles"] = 1000.0
    assert hr.rows(spots, hist, inv)[0]["urgent"]
    inv["SOLARES-BELT-1"]["volatiles"] = 9000.0   # 10,000 = 1.65 days: not low yet
    assert hr.rows(spots, hist, inv) == []


def test_hub_reserve_rows_become_logistics_requests():
    from rsweb import logistics as lg
    up = [{"code": "reserve:SOLARES", "location": "SOLARES-BELT-1", "target": {"volatiles": 11100}, "urgent": False,
           "label": "2-day reserve at SOLARES"}]
    reqs, spare, _ = lg.requests(devices=[], bps={}, inventory={"SOLARES-BELT-1": {"volatiles": 7900.0},
                                                                 "FALQUORYX-BELT-1": {"volatiles": 328000.0}},
                                 pos={}, contracts=[], trades=[], incoming={}, fleets=[], gather={}, busy_stars=set(),
                                 upkeep=up)
    r = next(x for x in reqs if x["id"] == "upkeep:reserve:SOLARES")
    assert r["need"] == {"volatiles": 3200.0} and r["tier"] == 2
    # 2.10.2 (Joe 2026-12-28): a reserve holds back nothing an existing need wants, so the hub's pile is spare to
    # them (another hub's reserve never takes it: logistics.plan sources_ok)
    assert spare["SOLARES-BELT-1"]["volatiles"] == 7900.0
    # and it asks only for what is left over after the existing needs
    c = {"designation": "EV1", "location": "SOLARES-4", "title": "Big", "price": {"volatiles": 340000}}
    reqs, _, _ = lg.requests(devices=[], bps={}, inventory={"SOLARES-BELT-1": {"volatiles": 7900.0},
                                                             "FALQUORYX-BELT-1": {"volatiles": 328000.0}},
                             pos={}, contracts=[c], trades=[], incoming={}, fleets=[], gather={}, busy_stars=set(),
                             upkeep=up)
    assert not any(x["id"] == "upkeep:reserve:SOLARES" for x in reqs)
