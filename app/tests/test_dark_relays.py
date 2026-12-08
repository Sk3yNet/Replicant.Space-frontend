"""Game v4.0.0: an FTL relay switches on only at an L4/L5 point (live 2026-11-09: 18 relays dropped at Oort clouds and
Kuiper belts by two relay runs were refused and left dark out of reach)."""
from rsweb import loadouts as lo
from test_ops import add, client, eng as _eng  # noqa: F401


async def _noop(*a, **k):
    return None


def _run(entry=None):
    by = {c: {"device_code": c, "device_type": "ftl_relay", "location": None, "stowed_in_device_code": "HV",
              "tags": [f"to:{t.lower()}"]} for c, t in (("R1", "AAA"), ("R2", "BBB"))}
    by["HV"] = {"device_code": "HV", "device_type": "heaven_vessel", "location": "HUB-1"}
    dl = {"carrier": "HV", "carrier_loc": "HUB-1", "from": "HUB", "to": "AAA", "devices": ["R1", "R2"], "replicant": "REP",
          "mode": "stow", "dest_of": {"R2": "BBB"}, "stops": ["BBB"], "stay": True}
    stars = {"AAA": {"entry_point": entry}} if entry else {}
    return lo.delivery_steps(dl, by, stars, False)


def test_a_relay_run_flies_to_an_l4_l5_point_before_each_drop():
    steps = _run()
    entry = [s for s in steps if s.get("to_entry")]
    assert [s["to_entry"] for s in entry] == ["AAA", "BBB"]
    descs = [s["desc"] for s in steps]
    assert descs.index("HV → AAA (deliver 1 to AAA)") < steps.index(entry[0]) < descs.index("deploy R1 in AAA")
    act = next(s for s in steps if s["desc"] == "activate R1")
    assert act["critical"]   # refused: the job stops with the replicant still there, never flies off leaving it dark
    # the catalog knows AAA's entry point (an L4): no extra trip there
    assert [s["to_entry"] for s in _run("AAA-2-L4") if s.get("to_entry")] == ["BBB"]


def test_to_entry_resolves_the_spot_from_the_catalog(client):  # noqa: F811
    add(client, device_code="HV000001", device_type="heaven_vessel", location="AAA-OORT", status="idle", tags=[])
    e = _eng(client)
    client.portal.call(e.db.kv_set, "stars", {"stars": [{"designation": "AAA", "entry_point": "AAA-3-L5"}]})
    e._update = _noop
    st = {"desc": "x", "path": "/devices/HV000001", "method": "POST", "to_entry": "AAA", "wait_device": "HV000001",
          "body": {"command": "travel", "destination": "AAA"}, "match": {"destination": "AAA"}}
    job = {"idx": 0, "id": "j", "steps": [st], "meta": {}}
    assert client.portal.call(e._to_entry, st, job) is None
    assert st["body"]["destination"] == "AAA-3-L5" and st["match"] == {"destination": "AAA-3-L5"}
    assert job["meta"]["entries"] == {"AAA": "AAA-3-L5"}
    st2 = {**st, "to_entry": "ZZZ", "body": {"command": "travel", "destination": "ZZZ"}}
    assert "no L4/L5 point known in ZZZ" in client.portal.call(e._to_entry, st2, job)


def test_a_relay_deploy_waits_for_its_carrier_to_reach_an_l4_l5_point(client):  # noqa: F811
    """Jobs planned before the rule: the runner flies the carrier to an L4/L5 point before the deploy."""
    add(client, device_code="HV000001", device_type="heaven_vessel", location="AAA-OORT", status="idle", tags=[])
    add(client, device_code="RL000001", device_type="ftl_relay", location=None, status="stowed",
        stowed_in_device_code="HV000001", tags=[])
    e = _eng(client)
    e._update = _noop
    trip = {"desc": "HV → AAA", "path": "/devices/HV000001", "method": "POST", "status": "done", "wait_device": "HV000001",
            "body": {"command": "travel", "destination": "AAA"}}
    dep = {"desc": "deploy RL", "path": "/devices/RL000001", "method": "POST", "status": "pending", "tries": 1,
           "body": {"command": "deploy"}}
    act = {"desc": "activate RL", "path": "/devices/RL000001", "method": "POST", "status": "pending",
           "body": {"command": "activate"}}
    job = {"idx": 1, "id": "j", "steps": [trip, dep, act], "meta": {}}
    assert client.portal.call(e._relay_drop_spot, dep, job) is True
    assert job["steps"][1]["to_entry"] == "AAA" and job["steps"][2] is dep
    assert client.portal.call(e._relay_drop_spot, dep, job) is False   # checked once


def test_dark_relays_get_a_wake_trip(client):  # noqa: F811
    e = _eng(client)
    devices = [
        {"device_code": "DR1", "device_type": "ftl_relay", "location": "AAA", "status": "out_of_range", "tags": []},
        {"device_code": "DR2", "device_type": "ftl_relay", "location": "BBB", "status": "out_of_range", "tags": []},
        {"device_code": "LIT", "device_type": "ftl_relay", "location": "CCC", "status": "out_of_range", "tags": []},
        {"device_code": "ON", "device_type": "ftl_relay", "location": "CCC-1-L4", "status": "relaying", "tags": []},
        {"device_code": "HV", "device_type": "heaven_vessel", "location": "HUB-1", "status": "idle",
         "features": ["surge"], "available_commands": ["travel"], "stow_capacity": 10, "stow_used": 0,
         "hosting_replicant": {"replicant_code": "REP"}, "tags": ["fleet:logistics"]}]
    made = []

    async def devs():
        return devices

    async def jobs():
        return []

    async def fleets():
        return [{"id": "logistics", "role": "logistics"}]

    async def create_job(rule, title, device, steps, meta=None, force=False):
        made.append((title, steps, meta))
        return {"id": "j"}
    e.devices, e.jobs, e.fleets, e.create_job, e.log = devs, jobs, fleets, create_job, _noop
    client.portal.call(e.db.kv_set, "stars", {"stars": [{"designation": s, "position": {"x": x, "y": 0, "z": 0}}
                                                        for s, x in (("HUB", 0), ("AAA", 5), ("BBB", 9), ("CCC", 2))]})
    client.portal.call(e.dark_relay_pass)
    assert len(made) == 1
    title, steps, meta = made[0]
    assert title == "wake dark relays: HV → AAA → BBB" and meta["wake"] and meta["devices"] == ["DR1", "DR2"]
    descs = [s["desc"] for s in steps]
    assert "stow DR1 in HV" in descs and "activate DR2" in descs and descs[-1] == "HV → HUB-1 (back)"
    assert [s["to_entry"] for s in steps if s.get("to_entry")] == ["AAA", "BBB"]
    assert [s["meet"] for s in steps if s.get("meet")] == ["DR1", "DR1", "DR2", "DR2"]



def test_dark_relay_stations_ride_attached_never_stowed(client):  # noqa: F811
    """Live 2026-11-20: "Cannot stow a deep space relay station"; a heaven vessel was sent to stow three at DALLORAL. A
    station waits for a carrier that attaches; a matrix container riding that carrier brings the replicant."""
    e = _eng(client)
    st = {"device_code": "ST1", "device_type": "deep_space_relay_station", "location": "AAA", "status": "out_of_range",
          "features": ["cruise", "relay", "modular"], "available_commands": ["compact", "travel", "unfurl"], "tags": []}
    hv = {"device_code": "HV", "device_type": "heaven_vessel", "location": "HUB-1", "status": "idle",
          "features": ["surge"], "available_commands": ["travel"], "stow_capacity": 10, "stow_used": 0,
          "hosting_replicant": {"replicant_code": "REP"}, "tags": ["fleet:logistics"]}
    devices = [st, hv]
    made = []

    async def devs():
        return devices

    async def jobs():
        return []

    async def fleets():
        return [{"id": "logistics", "role": "logistics"}]

    async def create_job(rule, title, device, steps, meta=None, force=False):
        made.append((title, steps, meta))
        return {"id": "j"}
    e.devices, e.jobs, e.fleets, e.create_job, e.log = devs, jobs, fleets, create_job, _noop
    client.portal.call(e.db.kv_set, "stars", {"stars": [{"designation": s, "position": {"x": x, "y": 0, "z": 0}}
                                                        for s, x in (("HUB", 0), ("AAA", 5))]})
    client.portal.call(e.dark_relay_pass)
    assert made == []   # the heaven vessel can't take it
    mf = {"device_code": "MF", "device_type": "mobile_fleet", "location": "HUB-1", "status": "idle",
          "features": ["surge", "cruise", "attach"], "available_commands": ["travel", "attach"], "attach_capacity": 4,
          "attach_used": 1, "tags": ["fleet:logistics"]}
    mc = {"device_code": "MC", "device_type": "matrix_container", "location": "HUB-1", "attached_to_device_code": "MF",
          "hosting_replicant": {"replicant_code": "REP2"}, "tags": []}
    devices += [mf, mc]
    client.portal.call(e.dark_relay_pass)
    title, steps, _meta = made[0]
    assert title == "wake dark relays: MF → AAA"
    descs = [s["desc"] for s in steps]
    assert "MF: attach ST1" in descs and "MF: detach ST1 in AAA" in descs and not any("stow" in d for d in descs)
    assert steps[0]["path"] == "/devices/MF"


def test_mining_rigs_away_from_their_controller_belt_are_brought_back():
    """Live 2026-11-10: Miner_4's 8 rigs idle at MURKEB-4-L4, its controller at MURKEB-BELT-1; only drones counted."""
    from rsweb import salvage as sv
    ctrl = {"device_code": "C1", "device_type": "ami_mining_controller", "location": "MUR-BELT-1", "status": "coordinating",
            "ami_directive": {"name": "gather_evenly", "config": {}}, "ami_directive_status": "active"}
    rigs = [{"device_code": f"G{i}", "device_type": "mining_rig", "location": "MUR-4-L4", "status": "idle",
             "controller_device_code": "C1"} for i in range(3)]
    devs = [ctrl, *rigs]
    assert sv.scattered(ctrl, devs) == ["G0", "G1", "G2"]
    p = sv.back_to_belt_plan([ctrl], devs, {}, {"MUR-BELT-1": 1}, {"MUR": ["MUR-BELT-1"]}, set())
    assert p and p[0]["away"] == ["G0", "G1", "G2"] and p[0]["belt"] == "MUR-BELT-1"


def test_season_reset_makes_old_scans_stale_and_rescans_fleet_homes(client):  # noqa: F811
    """Season 4 reset every system to unexplored (live 2026-11-10: FENIRON unexplored, no entry point)."""
    from rsweb import season
    e = _eng(client)
    db = e.db
    assert season.stale("2026-11-09T19:00:00+00:00", season.SEASON_4_START)
    assert not season.stale("2026-11-09T21:00:00+00:00", season.SEASON_4_START)
    client.portal.call(db.kv_set, season.SEASON_KV, {"number": 4})
    assert client.portal.call(season.reset_at, db) == season.SEASON_4_START
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("AAA", "{}", "2026-11-01T00:00:00+00:00"))
    devices = [{"device_code": "HV", "device_type": "heaven_vessel", "location": "HUB-1", "status": "idle",
                "features": ["surge", "system_scan"], "available_commands": ["travel"],
                "hosting_replicant": {"replicant_code": "REP"}, "tags": ["fleet:logistics"]}]
    made = []

    async def devs():
        return devices

    async def jobs():
        return []

    async def fleets():
        return [{"id": "logistics", "role": "logistics"}, {"id": "m", "role": "mining", "home": "AAA", "station": True},
                {"id": "n", "role": "mining", "home": "BBB", "station": True}]

    async def create_job(rule, title, device, steps, meta=None, force=False):
        made.append((title, steps))
        return {"id": "j"}
    e.devices, e.jobs, e.fleets, e.create_job, e.log = devs, jobs, fleets, create_job, _noop
    client.portal.call(db.kv_set, "replicants", {})
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": s, "position": {"x": x, "y": 0, "z": 0}}
                                                     for s, x in (("HUB", 0), ("AAA", 5), ("BBB", 9))]})
    client.portal.call(e.season_rescan_pass)
    assert made and made[0][0] == "new season rescan: HV → AAA → BBB"
    devices.append({"device_code": "SH", "device_type": "system_hub", "location": "BBB-1-L4", "status": "active"})
    made.clear()
    client.portal.call(e.season_rescan_pass)
    assert made[0][0] == "new season rescan: HV → BBB → AAA"   # hub systems first
    assert [s.get("scan_star") for s in made[0][1] if s.get("scan_star")] == ["BBB", "AAA"]
    # a fleet home beyond the sector range (there and back) is never scouted (6AA05D44 ARADRAXIS → CENIX, 2026-11-19)
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": s, "position": {"x": x, "y": 0, "z": 0}}
                                                     for s, x in (("HUB", 0), ("AAA", 5), ("BBB", 30000))]})
    made.clear()
    client.portal.call(e.season_rescan_pass)
    assert made[0][0] == "new season rescan: HV → AAA"
    client.portal.call(db.kv_set, "stars", {"stars": [{"designation": s, "position": {"x": x, "y": 0, "z": 0}}
                                                     for s, x in (("HUB", 0), ("AAA", 5), ("BBB", 9))]})

    # a replicant in a matrix container can't scan (live 2026-11-10): its system gets the scout, it isn't scanned in place
    sent = []

    async def send(method, path, body, note):
        sent.append(path)
        return False, None, "Device does not have system scan capability"
    devices.append({"device_code": "MC", "device_type": "matrix_container", "location": "AAA-2-L4", "status": "idle",
                    "features": ["cruise", "cradle"], "hosting_replicant": {"replicant_code": "SURV"}})
    client.portal.call(db.kv_set, "replicants", {"SURV": {"hosted_device_code": "MC", "location": "AAA-2-L4"}})
    e.send = send
    made.clear()
    client.portal.call(e.season_rescan_pass)
    assert not sent
    assert made[0][0] == "new season rescan: HV → BBB → AAA"
    # a scout needs a host that scans
    devices[0]["features"] = ["surge"]
    made.clear()
    client.portal.call(e.season_rescan_pass)
    assert not made


def test_a_season_reset_clears_last_seasons_contracts_and_finds(client):  # noqa: F811
    """Joe 2026-11-10: contracts end with the season (game docs); salvage and life found before the reset are gone."""
    import json
    from rsweb import gameevents as gev, season, traffic
    e = _eng(client)
    db = e.db
    for i, (ev, at) in enumerate((("event.discovered", "2026-11-08T10:00:00-05:00"),
                                  ("event.discovered", "2026-11-09T23:00:00+00:00"))):
        client.portal.call(db.execute, "INSERT INTO events(id, event, payload, created_at, received_at) VALUES(?,?,?,?,?)",
                           (f"x{i}", ev, json.dumps({"designation": f"E{i}", "location": "AAA-2"}), at, at))
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("AAA", json.dumps({"planets": [], "system_tags": ["hazardous"]}), "2026-11-01T00:00:00+00:00"))
    client.portal.call(db.kv_set, "contract_approvals", {"body:AAA-2": True})
    client.portal.call(db.kv_set, "viability", {"AAA-BELT-1": {"verdict": "move"}})
    client.portal.call(db.kv_set, "salvage_gone", {"AAA-2": ["iron"]})
    client.portal.call(db.kv_set, "miner_no_site", {"AAA-BELT-1": {"iron": "2026-11-01T00:00:00+00:00"}})
    client.portal.call(db.kv_set, "colony_stations", ["OLDSTATION"])
    assert set(client.portal.call(gev.load, db)) == {"E0", "E1"}   # no reset known (season 3)
    client.portal.call(db.kv_set, season.SEASON_KV, {"number": 4})
    assert set(client.portal.call(gev.load, db)) == {"E1"}
    systems, _ = client.portal.call(traffic.life_sources, db)
    assert "AAA" not in systems

    async def fleets():
        return []
    e.fleets, e.log = fleets, _noop
    client.portal.call(e.season_rescan_pass)
    assert client.portal.call(db.kv_get, "contract_approvals", None) == {}
    assert client.portal.call(db.kv_get, "viability", None) == {}
    for k in ("salvage_gone", "miner_no_site", "colony_stations"):   # marks from last season's belts and stations go
        assert not client.portal.call(db.kv_get, k, None)
    assert client.portal.call(db.kv_get, season.RESET_KV, None)["cleared"]
    row = client.portal.call(db.fetchone, "SELECT data FROM systems WHERE star='AAA'")
    assert json.loads(row["data"])["system_tags"] == []   # tags from before the reset wiped
