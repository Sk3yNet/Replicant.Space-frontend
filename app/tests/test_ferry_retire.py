"""2.15.0 (Joe 2027-01-02): with a logistics fleet no fleet runs a materials ferry; logistics returns the piles."""
from rsweb import fleets as fl
from rsweb import loadouts as lo
from rsweb import logistics as lg

STARS = {"MEN": {"position": {"x": 0, "y": 0, "z": 0}}, "NIO": {"position": {"x": 1, "y": 0, "z": 0}}}
FLEETS = [{"id": "miner-10", "name": "Miner_10", "role": "mining", "home": "MEN", "station": True,
           "materials": "hub", "wants": {"cargo_freighter": 2, "mining_rig": 8}},
          {"id": "hub", "name": "Hub", "role": "hub", "home": "NIO", "station": True, "materials": "self"},
          {"id": "logistics", "name": "Logistics", "role": "logistics"}]
CUR = {"CTRL": {"directive": "ferry", "configuration": {"collect": "MEN-BELT-1", "deliver": "NIO-3-L4"},
                "finished": False}}


def _devices(cargo=0):
    return [{"device_code": "CTRL", "device_type": "ami_transport_controller", "location": "MEN-7-L4",
             "status": "coordinating", "tags": ["ferry", "fleet:miner-10"], "available_commands": ["set_directive"]},
            {"device_code": "FR1", "device_type": "cargo_freighter", "location": "NIO-3-L4", "status": "surging",
             "tags": ["fleet:miner-10"], "controller_device_code": "CTRL", "cargo_used": cargo,
             "features": ["transport", "surge"], "available_commands": ["travel"]},
            {"device_code": "FR2", "device_type": "cargo_freighter", "location": "MEN-7-L4", "status": "idle",
             "tags": ["fleet:miner-10", "home:men"], "cargo_used": 0, "features": ["transport", "surge"],
             "available_commands": ["travel"]}]


def test_a_ferry_stops_and_its_empty_freighters_join_logistics():
    cfg = {"fleets": FLEETS, "fleets_migrated": True}
    mg = {"FR1": "CTRL"}
    # freighters still run: nothing without a logistics fleet changes (the old ferry planning runs)
    assert not any(r.get("retire") for r in lo.material_routes(cfg, _devices(), {}, STARS, set(), CUR, mg)[0])
    # cargo aboard: the ferry delivers it first, only the idle unmanaged freighter moves over
    routes, _ = lo.material_routes(cfg, _devices(cargo=300), {}, STARS, set(), CUR, mg, logistics="logistics")
    r = routes[0]
    assert r["retire"] and r["stop"] == [] and [c for c, _ in r["hand"]] == ["FR2"]
    # empty: the directive is cleared, the ferry tag dropped, FR1 released, both get the logistics tag
    routes, _ = lo.material_routes(cfg, _devices(), {}, STARS, set(), CUR, mg, logistics="logistics")
    r = routes[0]
    assert r["stop"] == [("CTRL", True, True)] and r["release"] == {"CTRL": ["FR1"]}
    assert dict(r["hand"]) == {"FR1": ["fleet:miner-10"], "FR2": ["fleet:miner-10", "home:men"]}
    cmds = [(s.get("body") or {}).get("command") for s in lo.ferry_steps(r)]
    assert cmds[0] == "clear_directive" and "release" in cmds
    assert "launch" not in cmds and "set_directive" not in cmds


def test_a_rock_chaser_keeps_its_shuttle_freighters_and_ferry_tag():
    fleets = [{**FLEETS[0], "role": "rock_chaser", "id": "chaser-1", "name": "Chaser_1"}] + FLEETS[1:]
    devs = _devices()
    for d in devs:
        d["tags"] = [t.replace("miner-10", "chaser-1") for t in d["tags"]]
    r = lo.material_routes({"fleets": fleets, "fleets_migrated": True}, devs, {}, STARS, set(), CUR, {"FR1": "CTRL"},
                           logistics="logistics")[0][0]
    assert r["stop"] == [("CTRL", True, False)] and r["hand"] == [] and r["release"] == {}


def test_hauled_mining_fleet_wants_no_freighters():
    fleets = [dict(f) for f in FLEETS]
    fl.mark_hauled(fleets)
    assert fleets[0]["hauled_by_logistics"] and "hauled_by_logistics" not in fleets[1]
    assert fl.station_wants(fleets[0])["cargo_freighter"] == 0 and fl.station_wants(fleets[0])["mining_rig"] == 8
    fl.mark_hauled(fleets[:2])   # no logistics fleet: the ferry stays
    assert "hauled_by_logistics" not in fleets[0]


def test_logistics_returns_a_hauled_home_s_piles_to_its_hub():
    def reqs(devices):
        return lg.requests(devices=devices, bps={}, inventory={"MEN-BELT-1": {"conductive": 500.0}}, pos=STARS,
                           contracts=[], trades=[], incoming={}, fleets=FLEETS, gather={"NIO": "NIO-3-L4"},
                           busy_stars=set())[0]
    r = next(x for x in reqs([]) if x["from"] == "MEN-BELT-1")
    assert r["id"] == "return:MEN-BELT-1" and r["to"] == "NIO-3-L4" and r["need"] == {"conductive": 500.0}
    # while the ferry still runs, logistics leaves the system to it
    ctrl = {**_devices()[0], "ami_directive": {"name": "ferry", "config": {"collect": "MEN-BELT-1"}},
            "ami_directive_status": "active"}
    assert not any(x.get("from") == "MEN-BELT-1" for x in reqs([ctrl]))
