"""Life rescan (game v4.2.0, Joe 2026-12-23): Gamma's habitable-zone rocky planets surveyed before the release are
surveyed again for the newly revealed Waiolani, a trial of a few systems first."""
import json

from rsweb import fleets as fl
from rsweb import liferescan as lr
from test_ops import H, HX, client, eng as _eng  # noqa: F401

OLD, NEW = "2026-12-20T00:00:00+00:00", "2026-12-23T12:00:00+00:00"


def _p(des, typ="terrestrial", hz=True):
    return {"designation": des, "type": typ, "in_habitable_zone": hz}


def _scans():
    return {"NIO": {"planets": [_p("NIO-1"), _p("NIO-2", "gas giant"), _p("NIO-3", "Super Earth"), _p("NIO-4", hz=False)]},
            "WII": {"planets": [_p("WII-2")]},
            "FAR": {"planets": [_p("FAR-1")]},
            "SOLX": {"planets": [_p("SOLX-1")]}}


REGION = {"NIO": "gamma", "WII": "gamma", "FAR": "gamma", "SOLX": "alpha"}


def test_every_planet_of_the_region_surveyed_before_the_release():
    """Joe 2026-12-24: widened from habitable-zone rocky planets (4 of the first 5 new worlds were outside the zone)."""
    assert lr.candidates(_scans(), REGION, "gamma")["NIO"] == ["NIO-1", "NIO-2", "NIO-3", "NIO-4"]
    c = lr.candidates(_scans(), REGION, "gamma", "hz_rocky")
    assert c == {"NIO": ["NIO-1", "NIO-3"], "WII": ["WII-2"], "FAR": ["FAR-1"]}
    surveyed = {"NIO-1": OLD, "NIO-3": NEW, "WII-2": OLD}   # FAR-1 never surveyed: the ordinary survey's work
    assert lr.pending(c, surveyed, set(), lr.DEFAULT["before"]) == {"NIO": ["NIO-1"], "WII": ["WII-2"]}
    assert lr.pending(c, surveyed, {"NIO-1"}, lr.DEFAULT["before"]) == {"WII": ["WII-2"]}   # already known Waiolani
    assert lr.pending(c, surveyed, set(), lr.DEFAULT["before"], only={"WII"}) == {"WII": ["WII-2"]}
    d = {"NIO": 0.0, "WII": 5.6, "FAR": None}
    assert lr.pick_trial({"NIO": ["a"] * 4, "WII": ["b"] * 3, "FAR": ["c"]}, d.get) == ["NIO", "WII"]


def test_rescan_steps_release_the_drones_and_scan_each_planet():
    fleet = {"id": "s9", "role": "explore"}
    t = fl.fleet_tag("s9")
    devs = [{"device_code": "D1", "device_type": "survey_drone", "location": "NIO-BELT-1", "status": "idle", "tags": [t],
             "controller_device_code": "C1"},
            {"device_code": "D2", "device_type": "survey_drone", "location": None, "stowed_in_device_code": "HV",
             "status": "stowed", "tags": [t]},
            {"device_code": "C1", "device_type": "ami_survey_controller", "location": "NIO-BELT-1", "tags": [t]}]
    steps, problems = fl.rescan_steps(fleet, devs, ["NIO-1", "NIO-3"])
    assert not problems
    assert [s["desc"] for s in steps] == ["C1: release 1 for ", "D1 → NIO-1 (rescan)", "D1: scan NIO-1",
                                          "D1 → NIO-3 (rescan)", "D1: scan NIO-3"]
    assert steps[2]["match"] == {"scan_target": "NIO-1"}
    assert fl.rescan_steps(fleet, devs[1:], ["NIO-1"]) == ([], [])   # no deployed drone: the ordinary survey


def test_the_trial_opens_the_region_on_a_new_find_and_stops_without_one(client):  # noqa: F811
    e = _eng(client)
    db = e.db
    for star, scan in _scans().items():
        client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                           (star, json.dumps(scan), OLD))
    client.portal.call(db.kv_set, "surveyed", {"NIO-1": OLD, "NIO-3": OLD, "WII-2": OLD})
    # 1.628.0's campaign (habitable-zone rocky planets) stopped without a find: it starts over under the wider filter
    client.portal.call(db.kv_set, lr.KV, {**lr.DEFAULT, "phase": "stopped", "trial": ["WII"], "trial_found": []})
    by = {s: {"designation": s, "region": r} for s, r in REGION.items()}
    xyz = {"NIO": (0.0, 0.0, 0.0), "WII": (5.0, 0.0, 0.0), "FAR": (90.0, 0.0, 0.0), "SOLX": (500.0, 0.0, 0.0)}
    real = e.star_lookup

    async def star_lookup(what):
        return {"by": by, "xyz": xyz}.get(what) or await real(what)

    async def fleets():
        return [{"id": "s9", "role": "explore", "home": "NIO"}]

    async def log(*a, **k):
        logs.append(a[1])
    logs = []
    e.star_lookup, e.fleets, e.log = star_lookup, fleets, log
    lr.TRIAL_SYSTEMS, lr.TRIAL_BODIES = 1, 6
    try:
        client.portal.call(e.life_rescan_pass)
    finally:
        lr.TRIAL_SYSTEMS, lr.TRIAL_BODIES = 3, 6
    st = client.portal.call(db.kv_get, lr.KV, None)
    assert st["phase"] == "trial" and st["trial"] == ["NIO"] and st["trial_bodies"] == ["NIO-1", "NIO-3"]
    assert st["total"] == 3 and st["filter"] == "planets" and st["earlier"]["trial"] == ["WII"]
    assert "widened" in logs[0] and "Trial first" in logs[-1]
    # while the trial runs only its systems count as not surveyed
    assert client.portal.call(e.life_rescan_pending) == {"NIO": ["NIO-1", "NIO-3"]}
    client.portal.call(db.kv_set, "ami_surveyed", {"NIO": OLD, "WII": OLD})
    assert not client.portal.call(e.system_surveyed, "NIO")
    assert client.portal.call(e.system_surveyed, "WII")
    assert client.portal.call(e.life_rescan_pass) == []   # planets still to rescan
    # the drones rescan both: NIO-3 turns out to be Waiolani
    rep = {"planet": {"designation": "NIO-3", "life_stage": "spacefaring", "species_name": "Waiolani"}}
    client.portal.call(db.execute, "INSERT INTO events(id, event, payload, created_at, received_at) VALUES(?,?,?,?,?)",
                       ("w1", "scan.completed", json.dumps({"report": rep, "scan_target": "NIO-3"}), NEW, NEW))
    client.portal.call(db.kv_merge, "surveyed", {"NIO-1": NEW, "NIO-3": NEW})
    assert client.portal.call(e.life_rescan_pass) == ["life rescan: trial confirmed"]
    st = client.portal.call(db.kv_get, lr.KV, None)
    assert st["phase"] == "run" and st["trial_found"] == ["NIO-3"]
    assert client.portal.call(e.life_rescan_pending) == {"WII": ["WII-2"]}   # the whole region now
    client.portal.call(db.kv_merge, "surveyed", {"WII-2": NEW})
    assert client.portal.call(e.life_rescan_pass) == ["life rescan finished"]
    assert client.portal.call(db.kv_get, lr.KV, None)["found"] == ["NIO-3"]
    r = client.get("/rescan", headers=H)
    assert r.status_code == 200 and "Finished" in r.text and "NIO-3" in r.text
    # a trial with nothing new stops, and Rescan the whole region now runs it anyway
    client.portal.call(db.kv_set, lr.KV, {**st, "phase": "trial", "trial_bodies": ["NIO-1"], "trial": ["NIO"]})
    client.portal.call(db.kv_merge, "surveyed", {"WII-2": OLD})
    assert client.portal.call(e.life_rescan_pass) == ["life rescan: trial found nothing"]
    assert client.portal.call(db.kv_get, lr.KV, None)["phase"] == "stopped"
    assert client.portal.call(e.life_rescan_pending) == {}
    assert client.post("/rescan", data={"action": "run"}, headers=HX).status_code == 200
    assert client.portal.call(e.life_rescan_pending) == {"WII": ["WII-2"]}


def test_far_planets_are_reached_on_the_fleet_carrier():
    """Joe 2026-12-27: Surveyor 9's drones at WEAOWEA-10-L4 were refused the long cruises to WEAOWEA-1..3 (tagged lift)
    and their scans then went out where they stood, 8 times. The heaven vessel takes one there instead."""
    fleet = {"id": "s9", "role": "explore"}
    t = fl.fleet_tag("s9")
    drone = {"device_type": "survey_drone", "location": "W-10-L4", "status": "idle", "features": ["stow"]}
    devs = [{**drone, "device_code": "D1", "tags": [t, "at:w-1", "lift"]}, {**drone, "device_code": "D2", "tags": [t]},
            {"device_code": "HV", "device_type": "heaven_vessel", "location": "W-10-L4", "status": "idle", "tags": [t],
             "features": ["surge", "cruise"], "stow_capacity": 10}]
    radii = {"W-1": 0.4, "W-9": 30.0, "W-10-L4": 32.0}
    steps, problems = fl.rescan_steps(fleet, devs, ["W-1", "W-9"], radii, 5.0)
    assert not problems
    descs = [s["desc"] for s in steps]
    assert descs[0] == "tag D1 −at:w-1 −lift"
    assert descs[1:3] == ["D1 → W-9 (rescan)", "D1: scan W-9"]   # close by: it cruises itself
    assert "stow D1 in HV" in descs and "HV → W-1 with D1 (rescan)" in descs and "D1: scan W-1" in descs
    assert descs.index("deploy D1 from HV") < descs.index("D1: scan W-1")
    assert descs[-2] == "HV → W-10-L4 (back on station)"
    assert not any(d == "D1 → W-1 (rescan)" for d in descs)
    # no carrier: the far planet is left out with a note, no refused trip and scan
    steps, problems = fl.rescan_steps(fleet, devs[:2], ["W-1"], radii, 5.0)
    assert problems and not any("scan W-1" in s["desc"] for s in steps)
