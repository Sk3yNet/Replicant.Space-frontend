"""2026-12-26 mining plan: Mining template gets a mobile fleet, Miner_8 runs a 3-rig trial; "abundant" belt ratings score."""
from rsweb import fleets as fl
from rsweb import prospects as pr
from corelib import *  # noqa: F401,F403


def _cfg():
    return {"phases": [{"id": "printing-hub", "name": "Mining", "wants": {"mining_rig": 8, "belt_surveyor": 5,
                                                                         "mobile_fleet": 0, "surge_carrier": 0}},
                       {"id": "survey", "wants": {"survey_drone": 8}}]}


def test_mining_plan_once():
    fleets = [{"id": "miner-8", "template": "printing-hub", "home": "AENYRAR"},
              {"id": "miner-1", "template": "printing-hub", "home": "AELFINA"}]
    cfg, out, changed = fl.mining_plan(_cfg(), fleets, "2026-12-26T14:00:00+00:00")
    assert changed and cfg[fl.MINING_PLAN_FLAG]
    tpl = next(p for p in cfg["phases"] if p["id"] == "printing-hub")
    assert tpl["wants"]["mobile_fleet"] == 0 and tpl["wants"]["mining_rig"] == 8
    m8 = next(f for f in out if f["id"] == "miner-8")
    assert m8["template"] is None and m8["wants"] == {"mining_rig": 3, "belt_surveyor": 5}
    assert "surge_carrier" in m8["zero"]
    assert m8["trial"]["rigs"] == 3
    assert next(f for f in out if f["id"] == "miner-1")["template"] == "printing-hub"
    _, _, again = fl.mining_plan(cfg, out)
    assert not again


def test_abundant_scores():
    def belt(level):
        return {"asteroid_belt": {"belts": [{"designation": "X-BELT-1", "density": "dense",
                                             "resources": {"rares": level, "carbon": "low"}}]}}
    hi = pr.score("X", belt("high"), {}, [], 10, True)
    ab = pr.score("X", belt("abundant"), {}, [], 10, True)
    rich = pr.score("X", belt("rich"), {}, [], 10, True)
    assert hi["parts"]["richness"] < ab["parts"]["richness"] < rich["parts"]["richness"]
    assert "rares" in ab["best"]


def test_undo_mobile_fleet_from_260():
    cfg = _cfg()
    cfg["phases"][0]["wants"]["mobile_fleet"] = 1
    fleets = [{"id": "miner-8", "template": None, "wants": {"mining_rig": 3, "mobile_fleet": 1}, "zero": ["surge_carrier"]}]
    cfg, out, changed = fl.undo_mobile_fleet(cfg, fleets)
    assert changed and cfg["phases"][0]["wants"]["mobile_fleet"] == 0
    assert out[0]["wants"] == {"mining_rig": 3} and "mobile_fleet" in out[0]["zero"]
    assert not fl.undo_mobile_fleet(cfg, out)[2]


def test_four_rig_template_puts_miner_8_back():
    cfg, out, _ = fl.mining_plan(_cfg(), [{"id": "miner-8", "template": "printing-hub"}], "t")
    cfg, out, changed = fl.four_rig_template(cfg, out)
    assert changed and cfg["phases"][0]["wants"]["mining_rig"] == fl.TEMPLATE_RIGS == 4
    assert out[0]["template"] == "printing-hub" and "trial" not in out[0]
    assert fl.resolve_template(dict(out[0]), cfg)["wants"]["mining_rig"] == 4
    assert not fl.four_rig_template(cfg, out)[2]


def test_new_belt_fleet_names_and_record():
    items = [{"id": "miner-10", "name": "Miner_10"}, {"id": "miner-2", "name": "Miner_2"}, {"id": "x", "name": "Delta Miner 2"}]
    assert fl.next_miner_names(items, 2) == ["Miner_11", "Miner_12"]
    f = fl.belt_fleet("Miner_11", "ARAULOR", items)
    assert f["id"] == "miner-11" and f["template"] == "printing-hub" and f["station"] and f["auto_relocate"]


def test_new_belt_fleets_take_free_belts_once(client):
    import json
    from rsweb import fleets as fl_
    eng, db = client.app.state.worker.automations, client.app.state.db

    async def commandable(devices, stars=None, without=None, **kw):
        return {"HOMEA", "AHEADB"}
    eng.commandable = commandable
    stars = {"HOMEA": (0, 0, 0), "AHEADB": (5, 0, 0)}
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": k, "position": dict(zip("xyz", v))} for k, v in stars.items()]})
    belt = {"asteroid_belt": {"belts": [{"designation": "X", "density": "dense", "resources": {"conductive": "high"}}]}}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("AHEADB", json.dumps(belt), "2026-10-08T00:00:00+00:00"))
    devs = [{"device_code": f"S{i}", "device_type": "belt_surveyor", "location": "HOMEA-5-L4", "status": "idle",
             "tags": ["spare"]} for i in range(5)]
    devs += [{"device_code": f"REL{s}", "device_type": "ftl_relay", "location": f"{s}-5-L4", "status": "relaying", "tags": []}
             for s in ("HOMEA", "AHEADB")]
    client.portal.call(db.kv_set, "devices", devs)
    client.portal.call(eng.save_fleets, [{"id": "homea-hub", "name": "Hub", "role": "mining", "home": "HOMEA", "station": True,
                                          "wants": {}, "auto_relocate": True}])
    client.portal.call(db.kv_set, "loadouts", {fl_.FOUR_RIGS_FLAG: True, "phases": []})
    client.portal.call(eng.pathing_pass, True)
    new = [f for f in client.portal.call(eng.fleets) if f["id"].startswith("miner-")]
    assert [(f["name"], f["home"]) for f in new] == [("Miner_1", "AHEADB")], new
    assert client.portal.call(db.kv_get, fl_.NEW_BELT_KV, None)["made"]
    client.portal.call(eng.pathing_pass, True)
    assert len([f for f in client.portal.call(eng.fleets) if f["id"].startswith("miner-")]) == 1
