"""Hub-anchored mining homes (hubmine.py, Joe 2026-12-30)."""
import json
from datetime import datetime, timedelta, timezone

from rsweb import hubmine as hm
from rsweb import pathing as pa
from rsweb import prospects as pr

from test_ops import H, HX, client  # noqa: F401  (fixture)


def test_hub_wants_are_per_hub():
    xyz = {"HA": (0, 0, 0), "HB": (100, 0, 0), "F1": (2, 0, 0)}
    totals = {"HA": {"structural": 1e6, "carbon": 1e6, "silicates": 1e6, "rares": 1e6, "volatiles": 1e6, "conductive": 100},
              "HB": {r: 1e6 for r in pr.RESOURCES}}
    w = hm.hub_wants(["HA", "HB"], totals, [("F1", {"volatiles": 2e6})], xyz)
    assert w["HA"]["conductive"] > 0.9 and w["HA"]["volatiles"] > 0.4    # low stock; F1's print lacks volatiles
    assert not any(w["HB"].values())                                        # HB lacks nothing


def test_scores_use_the_nearest_hub():
    belt = {"asteroid_belt": {"belts": [{"designation": "X", "density": "dense", "resources": {"conductive": "high"}}]}}
    inp = {"scanned": {"NEAR": belt, "FAR": belt, "OFF": belt}, "resources": {}, "viability": [], "warded": set(),
           "xyz": {"HA": (0, 0, 0), "NEAR": (3, 0, 0), "FAR": (25, 0, 0), "OFF": (4, 0, 0)}}
    rows = hm.score_all(inp, [], ["HA"], {"HA": {"conductive": 1.0}}, {"NEAR", "FAR"}, relay_of=lambda s: True)
    assert [r["star"] for r in rows] == ["NEAR", "FAR"] and rows[0]["hub"] == "HA"   # OFF: outside the networks
    assert rows[0]["score"] > rows[1]["score"]


def _setup(client, monkeypatch, on):  # noqa: F811
    eng, db = client.app.state.worker.automations, client.app.state.db

    async def commandable(devices, stars=None, without=None, **kw):
        return {"HUB", "HOMEA", "RICHB", "FARC", "HUB2"}
    eng.commandable = commandable
    stars = {"HUB": (0, 0, 0), "HOMEA": (20, 0, 0), "RICHB": (3, 0, 0), "FARC": (300, 0, 0), "HUB2": (301, 0, 0)}
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": k, "position": dict(zip("xyz", v))} for k, v in stars.items()]})
    poor = {"asteroid_belt": {"belts": [{"designation": "X", "density": "sparse", "resources": {"structural": "low"}}]}}
    rich = {"asteroid_belt": {"belts": [{"designation": "X", "density": "dense", "resources": {"conductive": "rich"}}]}}
    for star, scan in (("HOMEA", poor), ("RICHB", rich), ("FARC", rich)):
        client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                           (star, json.dumps(scan), "2026-10-08T00:00:00+00:00"))
    rigs = [{"device_code": f"R{i}", "device_type": "mining_rig", "location": "HOMEA-BELT-1", "status": "mining",
             "tags": ["fleet:m1"]} for i in range(2)]
    client.portal.call(db.kv_set, "devices", rigs)
    client.portal.call(db.kv_set, "hub_inventory_totals", {"HUB2": {"conductive": 0}, "HUB": {"structural": 1e6, "carbon": 1e6, "silicates": 1e6, "rares": 1e6, "volatiles": 1e6, "conductive": 10}})
    client.portal.call(db.kv_set, hm.KV, {"on": on})
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec="seconds")
    client.portal.call(eng.save_fleets, [
        {"id": "hub", "name": "Hub", "role": "mining", "home": "HUB", "station": True, "materials": "self", "wants": {"system_hub": 1}},
        {"id": "hub2", "name": "Hub 2", "role": "mining", "home": "HUB2", "station": True, "materials": "self", "wants": {"system_hub": 1}},
        {"id": "m1", "name": "Miner 1", "role": "mining", "home": "HOMEA", "station": True, "wants": {},
         "materials": "supply", "auto_relocate": True, "arrived_at": old, "arrived_home": "HOMEA"}])
    pr.forget_inputs()
    return eng, db


def test_preview_only_when_off(client, monkeypatch):  # noqa: F811
    eng, db = _setup(client, monkeypatch, False)
    assert client.portal.call(eng.pathing_pass, True) == []
    p = client.portal.call(db.kv_get, hm.KV_PREVIEW)
    v = p["fleets"][0]
    assert not p["on"] and v["best"] == "RICHB" and v["move"] and v["hub"] == "HUB"
    assert p["hubs"]["HUB"]["top"][0]["star"] == "RICHB" and "conductive" in p["hubs"]["HUB"]["wants"]
    assert not next(x for x in client.portal.call(eng.fleets) if x["id"] == "m1").get("next_home")


def test_a_working_fleet_moves_for_a_much_better_home_when_on(client, monkeypatch):  # noqa: F811
    eng, db = _setup(client, monkeypatch, True)
    assert client.portal.call(eng.pathing_pass, True) == ["Miner 1: next home RICHB (better)"]
    f = next(x for x in client.portal.call(eng.fleets) if x["id"] == "m1")
    assert f["next_home"] == "RICHB" and "vs" in f["path_note"]


def test_prospects_page_shows_the_preview(client, monkeypatch):  # noqa: F811
    eng, db = _setup(client, monkeypatch, False)
    client.portal.call(eng.pathing_pass, True)
    r = client.get("/systems/prospects", headers=H)
    assert r.status_code == 200 and "Hub-anchored homes" in r.text and "would move" in r.text
    assert client.post("/systems/prospects/hub-mining", data={"on": "1"}, headers=HX).status_code == 200
    assert client.portal.call(db.kv_get, hm.KV)["on"] is True


def test_fleets_claim_systems_in_turn(client, monkeypatch):  # noqa: F811
    eng, db = _setup(client, monkeypatch, False)
    items = client.portal.call(eng.fleets)
    m2 = dict(next(x for x in items if x["id"] == "m1"), id="m2", name="Miner 2", home="HOMEA2")
    items.append(m2)
    client.portal.call(eng.save_fleets, items)
    pr.forget_inputs()
    client.portal.call(eng.pathing_pass, True)
    v = {x["fleet"]: x for x in client.portal.call(db.kv_get, hm.KV_PREVIEW)["fleets"]}
    picks = [x["best"] for x in v.values() if x["move"]]
    assert picks and len(picks) == len(set(picks))            # RICHB goes to one fleet only
    assert v["Miner 1"]["rank"] == 1 and v["Miner 1"]["ly"] == 17.0


def test_trip_hours_count_against_far_picks():
    pos = {"A": {"x": 0, "y": 0, "z": 0}, "NEAR": {"x": 13, "y": 0, "z": 0}, "FAR": {"x": 410, "y": 0, "z": 0}}
    rows = [{"star": "A", "score": 30, "status": "ok"}, {"star": "NEAR", "score": 48, "status": "ok"},
            {"star": "FAR", "score": 49, "status": "ok"}]
    tr = hm.with_trip(rows, "A", pos)
    assert tr[0]["score"] == 30 and tr[2]["raw"] == 49 and tr[2]["trip_h"] == 5.7
    assert pa.choose({"home": "A"}, [], tr, {}, [], None, 60, {"A", "NEAR", "FAR"})[0] == "NEAR"
    rows[2]["score"] = 70                                  # a big enough gain still goes far
    assert pa.choose({"home": "A"}, [], hm.with_trip(rows, "A", pos), {}, [], None, 60, {"A", "NEAR", "FAR"})[0] == "FAR"
