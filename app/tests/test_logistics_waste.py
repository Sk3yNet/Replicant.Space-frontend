"""Logistics waste found live on 2026-12-18 (1.611.0)."""
from datetime import datetime, timedelta, timezone

from rsweb import logistics as lg
from test_logistics import BPS, FLEETS, MAINT, PATROL, POS, SURGE, _repair_plan, _rescue_plan, cargo, dev

HAUL = {"cargo_capacity": 80, "available_commands": ["travel", "collect_resources"]}


def _factory(loc, n=1):
    return dev("AF", "autofactory", loc, tags=[], status="waiting_for_resources",
               print_queue=[{"device_type": "mining_drone", "quantity": n}])


def test_haulers_waiting_together_elsewhere_are_fetched_in_one_stop():
    """Live 2026-12-18: four haulers at ISOLITHOR were to be carried to URURUS one round trip each."""
    devs = [dev("H1", "transport_hauler", "B-1", **HAUL), dev("H2", "transport_hauler", "B-1", **HAUL),
            dev("PL", "surge_plate", "A-1", attach_capacity=2, **SURGE), _factory("Z-2", 4)]
    p = lg.plan(fleets=FLEETS, devices=devs, bps=BPS, inventory={"A-1": {"carbon": 300}}, pos=POS,
                commandable={"A", "B", "Z"}, hosts={}, busy=set(), reach=100, contracts=[], trades=[], incoming={},
                replicants={}, drop=lambda s: f"{s}-1")
    run = next(r for r in p["runs"] if r["req"] == "print:Z-2")
    assert sorted(cargo(run)) == ["H1", "H2"] and run["ride"] == "PL"
    steps = [s for s in lg.run_steps(run, {d["device_code"]: d for d in devs}) if s["body"]]
    trips = [s["body"]["destination"] for s in steps if s["body"].get("command") == "travel"]
    assert trips == ["B-1", "A-1", "Z-2"]                        # one fetch, not one round trip per hauler
    cmds = [s["body"]["command"] for s in steps]
    assert cmds[:4] == ["travel", "attach", "attach", "travel"]


def test_a_hauler_far_off_is_not_fetched_for_a_short_delivery():
    pos = {**POS, "W": {"x": -500, "y": 0, "z": 0}}
    devs = [dev("HL", "transport_hauler", "W-1", **HAUL), dev("PL", "surge_plate", "A-1", **SURGE), _factory("B-2")]
    p = lg.plan(fleets=FLEETS, devices=devs, bps=BPS, inventory={"A-1": {"carbon": 300}}, pos=pos,
                commandable={"A", "B", "W"}, hosts={}, busy=set(), reach=1000, contracts=[], trades=[], incoming={},
                replicants={}, drop=lambda s: f"{s}-1")
    assert not any("HL" in cargo(r) for r in p["runs"] if r.get("cargos"))


def test_a_device_just_out_of_range_waits_before_a_rescue(monkeypatch):
    """Live 2026-12-18: freighter 7679496E unloaded at NIO and was 'rescued' home 80 s later on a stale comms flag."""
    monkeypatch.setattr(lg, "RESCUE_GRACE_MIN", 15)
    devs = [dev("HV", "heaven_vessel", "A-1", **SURGE),
            dev("SV", "surge_platform", "Z-5", tags=["fleet:home"], in_control_range=False, **SURGE)]
    p = _rescue_plan(devs, dark=[{"Z"}])
    assert not any(r["req"] == "rescue:SV" for r in p["runs"])
    assert any(u["req"] == "rescue:SV" and "under 15 min" in u["why"] for u in p["unmet"])
    since = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    p = lg.plan(fleets=FLEETS, devices=devs, bps=BPS, inventory={}, pos=POS, commandable={"A", "B"}, hosts={"HV": "R1"},
                busy=set(), reach=100, contracts=[], trades=[], incoming={}, replicants={}, drop=lambda s: f"{s}-1",
                dark_nets=[{"Z"}], rescue_since={"rescue:SV": since})
    assert any(r["req"] == "rescue:SV" for r in p["runs"])


def test_no_rescue_trip_to_where_the_device_already_is():
    """Live 2026-12-18: a heaven vessel flew 2 h to bring vector charge 63EE2F00 to XANDUNYR-3-L4, where it was."""
    devs = [dev("HV", "heaven_vessel", "B-1", **SURGE), dev("PL", "surge_platform", "B-1", **SURGE),
            dev("VC", "vector_charge", "A-1", tags=["fleet:home"], in_control_range=False, available_commands=["stow"])]
    p = _rescue_plan(devs)
    assert not any(r["req"] == "rescue:VC" for r in p["runs"])
    assert any(u["req"] == "rescue:VC" and "already at A-1" in u["why"] for u in p["unmet"])


def test_a_home_systems_piles_are_consolidated_on_one_trip():
    """Live 2026-12-18: five ARAVALA piles of 32-430 units got five freighters."""
    devs = [dev("F1", "cargo_freighter", "A-1", cargo_capacity=500, **SURGE),
            dev("F2", "cargo_freighter", "A-1", cargo_capacity=500, **SURGE), dev("HV", "heaven_vessel", "A-1", **SURGE)]
    inv = {"A-BELT": {"carbon": 60}, "A-3": {"carbon": 40}, "A-4": {"silicates": 30}}
    p = lg.plan(fleets=FLEETS, devices=devs, bps=BPS, inventory=inv, pos=POS, commandable={"A", "B"},
                hosts={"HV": "R1"}, busy=set(), reach=100, contracts=[], trades=[], incoming={}, replicants={},
                drop=lambda s: f"{s}-1")
    runs = [r for r in p["runs"] if (r.get("req") or "").startswith("consolidate:")]
    assert len(runs) == 1 and len(runs[0]["cargos"]) == 1
    assert runs[0]["carry"] == {"carbon": 100, "silicates": 30} and runs[0]["label"].startswith("consolidate 3 A stockpiles at A-1")
    assert sum("loaded together with" in u["why"] for u in p["unmet"]) == 2


def test_a_worn_freighter_passing_through_draws_no_repair_patrol():
    """Live 2026-12-18: FBB0473B, shuttling ANLOREN ↔ ISOLITHOR, drew a patrol to each system."""
    worn = dict(operational_capacity=40, cargo_capacity=100, **SURGE)
    devs = [dev("HV", "heaven_vessel", "A-1", **SURGE),
            dev("MD", "maintenance_drone", "A-1", operational_capacity=100, **MAINT, **PATROL),
            dev("WF", "cargo_freighter", "Z-2", tags=["fleet:home"], **worn)]   # its fleet's home is A
    assert not any(r["kind"] == "repair" for r in _repair_plan(devs)["runs"])
    devs[2] = dev("WF", "cargo_freighter", "Z-2", tags=[], **worn)          # fleetless, parked there: it counts
    assert any(r["kind"] == "repair" and r["req"] == "repair:Z" for r in _repair_plan(devs)["runs"])
    devs[2] = dev("WF", "cargo_freighter", "Z-2", tags=[], status="travelling", **worn)
    assert not any(r["kind"] == "repair" for r in _repair_plan(devs)["runs"])


def test_a_small_shuttle_doesnt_keep_a_big_freighter_off_a_big_pile():
    """Live 2026-12-18: 80-unit hauler tows kept 500-unit freighters off MAINOONEE and OWMEE."""
    pos = {**POS, "Y": {"x": 70, "y": 0, "z": 0}}
    devs = [dev("FZ", "cargo_freighter", "Z-1", cargo_capacity=80, **SURGE),
            dev("FA", "cargo_freighter", "A-1", cargo_capacity=500, **SURGE), _factory("Y-2", 20)]
    args = dict(fleets=FLEETS, devices=devs, bps=BPS, inventory={"Z-1": {"carbon": 800}}, pos=pos,
                commandable={"A", "B", "Y", "Z"}, hosts={}, busy={"FZ"}, reach=100, contracts=[], trades=[],
                incoming={"Y-2": {"carbon": 80}}, replicants={}, drop=lambda s: f"{s}-1",
                serving={"print:Y-2": {"FZ"}})
    p = lg.plan(**args)   # FZ is back for the rest, 80 at a time: FA comes too
    assert sorted(c for r in p["runs"] if r["req"] == "print:Y-2" for c in cargo(r)) == ["FA"]
    devs[0]["cargo_capacity"] = 500   # a shuttle as big as FA: FA stays put
    p = lg.plan(**args)
    assert not [r for r in p["runs"] if r["req"] == "print:Y-2"]


def test_a_pile_an_ami_ferry_collects_is_not_a_source():
    """Live 2026-12-25/26: Miner_9's ferry hauled NIONOOO-BELT-1 to NIO-3-L4 while logistics runs for the NIO prints flew
    to that belt and found it empty ("Insufficient conductive at location ... have 0")."""
    ferry = dev("FC", "ami_transport_controller", "B-6-L4", status="coordinating", ami_directive_status="active",
                ami_directive={"name": "ferry", "config": {"collect": "B-1", "deliver": "Z-2"}},
                controlled_devices=[{"device_code": "CF", "device_type": "cargo_freighter"}])
    devs = [dev("H1", "transport_hauler", "B-1", **HAUL), dev("PL", "surge_plate", "A-1", attach_capacity=2, **SURGE),
            _factory("Z-2", 1), ferry]
    args = dict(fleets=FLEETS, bps=BPS, inventory={"B-1": {"carbon": 300}}, pos=POS, commandable={"A", "B", "Z"},
                hosts={}, busy=set(), reach=100, contracts=[], trades=[], incoming={}, replicants={}, drop=lambda s: f"{s}-1")
    p = lg.plan(devices=devs, **args)
    assert not [g for r in p["runs"] for c in r.get("cargos") or [] for g in c["legs"] if g["pile"] == "B-1"]
    idle = dict(ferry, ami_directive_status="paused")   # a paused ferry moves nothing: the pile is spare again
    p = lg.plan(devices=devs[:-1] + [idle], **args)
    assert [g for r in p["runs"] for c in r.get("cargos") or [] for g in c["legs"] if g["pile"] == "B-1"]
