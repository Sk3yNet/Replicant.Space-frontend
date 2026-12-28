"""Pile choice when no system covers a request (Joe 2026-12-28: NIO's emitter prints asked 131k conductive, the nearest
piles held 7 and 168, ISOLITHOR 91k; no carrier reached the 7-unit pile, so the request gave up for the pass)."""
from rsweb import logistics as lg

from test_logistics import BPS, FLEETS, SURGE, dev

POS = {"A": {"x": 0, "y": 0, "z": 0}, "B": {"x": 5, "y": 0, "z": 0}, "Z": {"x": 60, "y": 0, "z": 0},
       "Y": {"x": 110, "y": 0, "z": 0}}


def plan(devs, inv, price):
    c = {"designation": "EV1", "location": "Z-3", "title": "Big", "price": price}
    return lg.plan(fleets=FLEETS, devices=devs, bps=BPS, inventory=inv, pos=POS, commandable={"A", "B", "Y"},
                   hosts={"HV": "R1"}, busy=set(), reach=100, contracts=[c], trades=[], incoming={},
                   replicants={"R1": {"location": "A-1"}}, drop=lambda s: f"{s}-1")


def ships():
    return [dev("F9", "cargo_freighter", "A-1", cargo_capacity=500, **SURGE), dev("HV", "heaven_vessel", "A-1", **SURGE)]


def test_a_full_load_far_off_goes_before_a_sliver_nearby_when_nothing_covers_the_need():
    p = plan(ships(), {"B-5": {"carbon": 10}, "A-5": {"carbon": 3000}}, {"carbon": 5000})
    run = next(r for r in p["runs"] if r["req"] == "contract:EV1")
    assert [l["pile"] for c in run["cargos"] for l in c["legs"]] == ["A-5"] and run["carry"] == {"carbon": 500}


def test_a_system_no_carrier_reaches_is_passed_over_for_the_next():
    # Y is nearer the destination but 110 ly from every carrier (reach 100)
    p = plan(ships(), {"Y-5": {"carbon": 600}, "A-5": {"carbon": 600}}, {"carbon": 2000})
    run = next(r for r in p["runs"] if r["req"] == "contract:EV1")
    assert [l["pile"] for c in run["cargos"] for l in c["legs"]] == ["A-5"]


def test_a_run_between_hubs_brings_back_what_the_first_hubs_prints_lack():
    """Joe 2026-12-28: carriers took ISOLITHOR's conductive to NIO and flew back empty while ISOLITHOR waited for rares."""
    fleets = [{"id": "cab", "name": "Cab", "role": "logistics", "home": "A"},
              {"id": "ha", "name": "HubA", "role": "mining", "home": "A", "station": True, "materials": "self"},
              {"id": "hb", "name": "HubB", "role": "mining", "home": "B", "station": True, "materials": "self"}]
    bps = {"emitter": {"device_type": "emitter", "resources": {"conductive": 300, "rares": 200}}}

    def fac(code, loc, status="waiting_for_resources"):
        return dev(code, "autofactory", loc, tags=[], status=status,
                   print_queue=[{"device_type": "emitter", "quantity": 1}], printing={"device_type": "emitter"})
    devs = [dev("F9", "cargo_freighter", "A-1", cargo_capacity=500, **SURGE), fac("FA", "A-1", "idle"), fac("FB", "B-1")]
    inv = {"A-1": {"conductive": 900, "rares": 0}, "B-1": {"conductive": 0, "rares": 900}}
    p = lg.plan(fleets=fleets, devices=devs, bps=bps, inventory=inv, pos=POS, commandable={"A", "B"}, hosts={},
                busy=set(), reach=100, contracts=[], trades=[], incoming={}, replicants={}, drop=lambda s: f"{s}-1")
    run = next(r for r in p["runs"] if r["req"] == "print:B-1")
    assert run["carry"]["conductive"] >= 300
    assert run["backhaul"] == {"pile": "B-1", "to": "A-1", "takes": {"F9": {"rares": 400}}}
    assert lg.back_meta(run) == {"back": {"to": "A-1", "carry": {"rares": 400}}}
    steps = [s for s in lg.run_steps(run, {d["device_code"]: d for d in devs}) if s["body"]]
    cmds = [s["body"]["command"] for s in steps]
    assert cmds[cmds.index("deposit_resources") + 1:] == ["collect_resources", "travel", "deposit_resources"]
    # a ship that didn't start from the hub it would bring the load to makes no such trip
    devs[0]["location"] = "B-1"
    p = lg.plan(fleets=fleets, devices=devs, bps=bps, inventory=inv, pos=POS, commandable={"A", "B"}, hosts={},
                busy=set(), reach=100, contracts=[], trades=[], incoming={}, replicants={}, drop=lambda s: f"{s}-1")
    assert not any(r.get("backhaul") for r in p["runs"])
