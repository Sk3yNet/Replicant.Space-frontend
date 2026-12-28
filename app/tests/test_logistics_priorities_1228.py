"""2026-12-28: hub upkeep waited 10-14 h behind the 2-day reserves, which shared its lane and soaked up the carriers."""
from rsweb import logistics as lg, wardhub as wh

from test_hub_upkeep import _plan, hub
from test_logistics import SURGE, dev

RESERVE = {"code": "reserve:A", "location": "A-1", "target": {"carbon": 40000}, "urgent": True,
           "label": "2-day reserve at A"}


def test_hub_upkeep_is_tier_one_and_goes_before_an_urgent_reserve():
    devs = [dev("F1", "cargo_freighter", "B-1", cargo_capacity=1000, **SURGE), dev("HV", "heaven_vessel", "A-1", **SURGE),
            hub(cap=95)]
    inv = {"A-1": {"carbon": 500, "structural": 900}, "B-1": {"carbon": 90000}}
    up = wh.upkeep_rows(devs, inv) + [RESERVE]
    p = _plan(devs, inv, up)
    by = {r["id"]: r for r in p["requests"]}
    assert by["upkeep:HUB1"]["tier"] == 1 and by["upkeep:HUB1"]["category"] == "upkeep"   # not urgent (95 %), still tier 1
    assert by["upkeep:reserve:A"]["category"] == "reserves"
    ids = [r["id"] for r in p["requests"]]
    assert ids.index("upkeep:HUB1") < ids.index("upkeep:reserve:A")
    assert any(x["req"] == "upkeep:HUB1" for x in p["runs"])   # the hub's few hundred units get a carrier


def test_reserves_get_no_lane_of_their_own():
    assert "reserves" not in lg.LANES and "reserves" in lg.CATEGORIES
    assert lg.category({"kind": "upkeep", "tier": 1, "hub": "reserve:A", "reserve": True}) == "reserves"
    assert lg.category({"kind": "upkeep", "tier": 1, "hub": "HUB1"}) == "upkeep"
    assert lg.category({"kind": "upkeep", "tier": 2, "hub": "riker-stock"}) == "upkeep"


def test_shop_stock_and_station_rows_keep_their_tiers():
    up = [{"code": "riker-stock", "location": "A-1", "target": {"carbon": 100}, "urgent": False, "label": "stock"}]
    reqs, _, _ = lg.requests(devices=[], bps={}, inventory={"B-1": {"carbon": 900.0}}, pos={}, contracts=[], trades=[],
                             incoming={}, fleets=[], gather={}, busy_stars=set(), upkeep=up)
    assert next(r for r in reqs if r["id"] == "upkeep:riker-stock")["tier"] == 2


def test_a_reserve_takes_no_carrier_an_existing_need_could_use():
    # one carrier, a contract needing carbon and an urgent reserve: the contract gets it
    devs = [dev("F1", "cargo_freighter", "B-1", cargo_capacity=1000, **SURGE), dev("HV", "heaven_vessel", "A-1", **SURGE)]
    inv = {"B-1": {"carbon": 90000}}
    c = {"designation": "A-2-EVT-1", "location": "A-2", "price": {"carbon": 300}, "title": "c"}
    p = lg.plan(fleets=__import__("test_logistics").FLEETS, devices=devs, bps=__import__("test_logistics").BPS,
                inventory=inv, pos=__import__("test_logistics").POS, commandable={"A", "B"}, hosts={"HV": "R1"},
                busy=set(), reach=100, contracts=[c], trades=[], incoming={}, replicants={"R1": {"location": "A-1"}},
                drop=lambda s: f"{s}-1", upkeep=[RESERVE])
    reqs = {x["req"] for x in p["runs"]}
    assert "contract:A-2-EVT-1" in reqs and "upkeep:reserve:A" not in reqs
    assert p["lanes"].get("F1") != "reserves"
