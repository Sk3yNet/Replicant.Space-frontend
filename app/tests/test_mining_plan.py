"""2026-12-26 mining plan: Mining template gets a mobile fleet, Miner_8 runs a 3-rig trial; "abundant" belt ratings score."""
from rsweb import fleets as fl
from rsweb import prospects as pr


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
