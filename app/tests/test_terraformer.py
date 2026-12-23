import json
from datetime import datetime, timezone

from rsweb import terraformer as tr
from test_ops import client  # noqa: F401  (fixture)

H = {"X-Auth-Request-Email": "joe@example.com"}
HX = {**H, "HX-Request": "true"}
PLANET = "SOL-4"


def dev(code, t, loc=PLANET, status="idle", **kw):
    return {"device_code": code, "device_type": t, "location": loc, "status": status, "tags": ["fleet:tf"],
            "features": ["cruise", "stow"], "available_commands": ["activate", "deactivate", "stow", "deploy"], **kw}


def report(**vals):
    base = {"temperature": 285, "pressure": 1.0, "oxygen": 21, "toxicity": 2, "hydrosphere": 55, "biosphere": 50,
            "tectonic": 15}
    base.update(vals)
    return {"body": PLANET, "attributes": {a: {"value": v, "delta": 0} for a, v in base.items()}}


CFG = tr.settings({})
KIT = [dev("MON", "terraform_monitor", status="monitoring"), dev("REG", "atmospheric_regulator"),
       dev("MIR", "orbital_mirror"), dev("SHA", "orbital_shade"), dev("LAN", "thermal_lance"), dev("CRY", "cryo_disperser"),
       dev("ATM", "atmo_processor"), dev("GAS", "gas_separator"), dev("FIL", "filtration_array"),
       dev("AQU", "aquifer_tap"), dev("BIO", "bio_seeder")]


def test_cold_world_warms_gently_or_hard_and_never_both_ways():
    p = tr.plan(report(temperature=262), tr.HUMANS, KIT, CFG)
    s = p["set"]
    assert s["MIR"]["on"] and not s["SHA"]["on"] and not s["CRY"]["on"]
    assert not s["LAN"]["on"]   # 23 K from the middle: the gentle mirrors do it
    p = tr.plan(report(temperature=275.5), tr.HUMANS, KIT, CFG)
    assert p["set"]["MIR"]["on"] is False   # inside the band: nothing to do


def test_lance_only_for_big_gaps_and_regulator_locks_held_values():
    p = tr.plan(report(temperature=250), tr.HUMANS, KIT, CFG)
    assert p["set"]["LAN"]["on"] and p["set"]["MIR"]["strength"] == 1.0
    assert not p["regulate"] and not p["set"]["REG"]["on"]
    p = tr.plan(report(temperature=280, oxygen=12), tr.HUMANS, KIT, CFG)
    assert p["regulate"] and p["set"]["REG"]["on"]
    assert p["set"]["GAS"] == {"on": True, "strength": 1.0, "direction": "increase"}
    assert not p["set"]["MIR"]["on"] and not p["set"]["ATM"]["on"]
    assert p["set"]["MON"]["on"]


def test_reversible_devices_get_a_direction_and_bio_waits_for_preconditions():
    p = tr.plan(report(pressure=2.0, biosphere=10, temperature=150), tr.HUMANS, KIT, CFG)
    assert p["set"]["ATM"]["direction"] == "decrease" and p["set"]["ATM"]["on"]
    assert not p["set"]["BIO"]["on"] and "preconditions" in p["why"]["bio_seeder"]
    p = tr.plan(report(biosphere=10), tr.HUMANS, KIT, CFG)
    assert p["set"]["BIO"]["on"]


def test_push_stops_once_the_projection_reaches_the_middle():
    st = report(temperature=280)
    st["attributes"]["temperature"]["delta"] = 1.0
    assert "temperature" not in tr.wants(st, tr.HUMANS, 15, {"temperature": 1})   # 280 + 6 ≥ 285
    st["attributes"]["temperature"]["delta"] = 0.1
    assert tr.wants(st, tr.HUMANS, 15, {"temperature": 1})["temperature"]["dir"] == 1   # keeps going inside the band


def test_commands_only_for_changes():
    devs = [dev("MIR", "orbital_mirror", status="terraforming", configuration={"settings": {"strength": 1.0}}),
            dev("SHA", "orbital_shade", status="terraforming"), dev("ATM", "atmo_processor")]
    sets = {"MIR": {"on": True, "strength": 1.0, "direction": None}, "SHA": {"on": False, "strength": None, "direction": None},
            "ATM": {"on": True, "strength": 0.5, "direction": "increase"}}
    cmds = tr.commands(sets, devs)
    assert cmds == [("ATM", "settings", {"configuration": {"settings": {"strength": 0.5, "direction": "increase"}}}),
                    ("ATM", "activate", {"command": "activate"}), ("SHA", "deactivate", {"command": "deactivate"})]
    assert tr.commands(sets, devs, {"ATM": tr.key(sets["ATM"]), "SHA": tr.key(sets["SHA"])}) == []


def _setup(client, devices, terraform=None, wants=None):  # noqa: F811
    db, e = client.app.state.db, client.app.state.worker.automations
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + devices)
    client.portal.call(e.save_fleets, [{"id": "tf", "name": "Greening", "role": "terraformer", "home": "SOL",
                                        "wants": wants or {}, "terraform": {"planet": PLANET, **(terraform or {})}}])
    return db, e


def _report_event(client, st, seq=99950):  # noqa: F811
    db = client.app.state.db
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    client.portal.call(db.execute, "INSERT INTO events(id, seq, event, device_code, location, payload, created_at, received_at) "
                       "VALUES(?,?,?,?,?,?,?,?)", (f"ev-{seq}", seq, "terraform.status", "MON", PLANET, json.dumps(st), now, now))


def test_engine_waits_for_a_replicant_then_flies_everyone_to_the_planet(client):  # noqa: F811
    vessel = {"device_code": "VES", "device_type": "cargo_vessel", "location": "SOL-3", "status": "idle", "tags": ["fleet:tf"],
              "features": ["surge", "cruise"], "stow_capacity": 50, "attach_capacity": 3, "available_commands": ["travel", "attach"]}
    devs = [vessel, dev("MON", "terraform_monitor", "SOL-3"), dev("MIR", "orbital_mirror", "SOL-3")]
    db, e = _setup(client, devs)
    assert client.portal.call(e.terraformer_pass) == []
    f = client.portal.call(e.fleets)[0]
    assert f["tf_run"]["phase"] == "gathering" and "replicant" in f["tf_run"]["note"] and f["pick_matrix"] is True
    matrix = {"device_code": "MAT", "device_type": "replicant_matrix", "location": "SOL-3", "status": "stowed",
              "stowed_in_device_code": "VES", "tags": []}
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + [matrix])
    out = client.portal.call(e.terraformer_pass)
    assert out == [f"Greening: → {PLANET}"]
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [st.get("body") for st in job["steps"]]
    assert {"command": "stow", "target": "VES"} in bodies and {"command": "travel", "destination": PLANET} in bodies
    assert bodies[-1] == {"command": "deploy"} and job["meta"]["fleet"] == "tf"
    f = client.portal.call(e.fleets)[0]
    assert f["tf_run"]["phase"] == "moving" and f["tf_run"]["departed"] and f["station"] is False


def test_steering_is_off_by_default_only_the_monitor_is_switched_on(client):  # noqa: F811
    kit = [dict(d) for d in KIT]
    kit[0]["status"] = "idle"
    db, e = _setup(client, kit)
    _report_event(client, report(temperature=262, pressure=12))
    client.portal.call(e.terraformer_pass)
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    assert [(s["path"], s["body"]) for s in job["steps"]] == [("/devices/MON", {"command": "activate"})]
    rows = client.portal.call(db.fetchall, "SELECT level FROM notifications WHERE title LIKE '%Greenhouse%'")
    assert [r["level"] for r in rows] == ["error"]   # you steer it: you must act
    assert "you steer it" in client.portal.call(e.fleets)[0]["tf_run"]["note"]


def test_engine_steers_alerts_and_stays_terraforming(client):  # noqa: F811
    db, e = _setup(client, [dict(d) for d in KIT], {"steer": True})
    st = report(temperature=262, pressure=12)
    _report_event(client, st)
    out = client.portal.call(e.terraformer_pass)
    assert any("disaster" in x for x in out) and any(x.startswith("Greening: steering SOL-4") for x in out)
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [(s["method"], s["path"], s.get("body")) for s in job["steps"]]
    assert ("POST", "/devices/MIR", {"command": "activate"}) in bodies
    assert ("PATCH", "/devices/ATM", {"configuration": {"settings": {"direction": "decrease"}}}) in bodies   # full strength already
    assert not any(p == "/devices/SHA" for _m, p, _b in bodies)
    rows = client.portal.call(db.fetchall, "SELECT level, title FROM notifications")
    assert [r["level"] for r in rows if "Greenhouse runaway" in r["title"]] == ["warning"]
    client.portal.call(e.terraformer_pass)   # the same disaster again: no second notification
    rows = client.portal.call(db.fetchall, "SELECT title FROM notifications WHERE title LIKE '%Greenhouse%'")
    assert len(rows) == 1
    # every value in range: it holds the world and still reports terraforming
    _report_event(client, report(), seq=99951)
    client.portal.call(e.terraformer_pass)
    f = client.portal.call(e.fleets)[0]
    assert f["tf_run"]["phase"] == "terraforming" and "holding it" in f["tf_run"]["note"]
    page = client.get("/fleets/details?all=1", headers=H).text
    assert "Terraformer" in page and "terraforming" in page and "New mission" not in page
    r = client.post("/fleets/tf/terraform", data={"action": "settings", "planet": "SOL-5", "species": "humans",
                                                  "margin_pct": "10"}, headers=HX)
    assert "Assigned to SOL-5" in r.text
    f = client.portal.call(e.fleets)[0]
    assert f["terraform"]["planet"] == "SOL-5" and f["terraform"]["steer"] is False   # unticked
    assert "a moon" in client.post("/fleets/tf/terraform", data={"action": "settings", "planet": "SOL"}, headers=HX).text


def test_fleets_overview_shows_it_terraforming(client):  # noqa: F811
    _setup(client, [dict(d) for d in KIT])
    r = client.get("/fleets/overview", headers=H)
    assert r.status_code == 200 and "terraforming SOL-4" in r.text


def test_the_fleet_takes_its_own_matrix_container_along(client):  # noqa: F811
    # Joe 2026-11-15: Terraformer 1's matrix container (Sk3y-34) sat at SOLARES-4-L4 while the fleet left
    carrier = {"device_code": "MOB", "device_type": "mobile_fleet", "location": "SOL-3", "status": "idle", "tags": ["fleet:tf"],
               "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"]}
    cont = {"device_code": "CONT", "device_type": "matrix_container", "location": "SOL-3-L4", "status": "idle",
            "tags": ["fleet:tf"], "features": ["cradle", "cruise"], "available_commands": ["travel"],
            "hosting_replicant": {"name": "Sk3y-34", "replicant_code": "2B1F014B"}}
    db, e = _setup(client, [carrier, cont, dev("MON", "terraform_monitor", "SOL-3")])
    assert client.portal.call(e.terraformer_pass) == [f"Greening: → {PLANET}"]
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [st.get("body") for st in job["steps"]]
    assert {"command": "attach", "device": "CONT"} in bodies
    assert {"command": "detach", "device": "CONT"} not in bodies   # it stays aboard at the planet


def test_return_home_boards_everyone_and_flies_back(client):  # noqa: F811
    # Joe 2026-11-15: Terraformer 1 back to SOLARES for a closer planet
    carrier = {"device_code": "MOB", "device_type": "mobile_fleet", "location": "FAR-4", "status": "idle", "tags": ["fleet:tf"],
               "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"]}
    devs = [carrier, dev("MON", "terraform_monitor", "FAR-4", status="monitoring"), dev("MIR", "orbital_mirror", "FAR-4")]
    db, e = _setup(client, devs, {"planet": "FAR-4"})
    r = client.post("/fleets/tf/terraform", data={"action": "home"}, headers=HX)
    assert "Returning to SOL" in r.text
    client.portal.call(e.terraformer_pass)
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [st.get("body") for st in job["steps"]]
    assert bodies[0] == {"command": "deactivate"} and job["steps"][0]["path"] == "/devices/MON"
    assert {"command": "stow", "target": "MOB"} in bodies or {"command": "attach", "device": "MON"} in bodies
    assert any(b and b.get("command") == "travel" and b["destination"].startswith("SOL") for b in bodies)
    assert not any(b and b.get("command") in ("deploy", "detach") for b in bodies)
    f = client.portal.call(e.fleets)[0]
    assert f["tf_run"]["phase"] == "returning" and f["terraform"]["planet"] == ""
    # home with everyone aboard: idle, waiting for a planet
    ds = client.portal.call(db.kv_get, "devices")
    for d in ds:
        if d["device_code"] == "MOB":
            d["location"] = "SOL-3"
        elif d["device_code"] in ("MON", "MIR"):
            d.update(location=None, stowed_in_device_code="MOB")
    client.portal.call(db.kv_set, "devices", ds)
    client.portal.call(e.cancel, job["id"])
    client.portal.call(e.terraformer_pass)
    f = client.portal.call(e.fleets)[0]
    assert f["tf_run"]["phase"] == "idle" and "back in SOL" in f["tf_run"]["note"] and not f["tf_run"].get("home_trip")


def test_a_trip_to_the_old_planet_ends_when_reassigned(client):  # noqa: F811
    # Joe 2026-11-15: Terraformer 1 kept flying to MAZARAR-2 after he set ALAYEBASAN-4
    from rsweb.automations import step
    carrier = {"device_code": "MOB", "device_type": "mobile_fleet", "location": "SOL-3", "status": "idle", "tags": ["fleet:tf"],
               "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"]}
    db, e = _setup(client, [carrier, dev("MON", "terraform_monitor", "SOL-3")])
    old = client.portal.call(e.create_job, "terraformer", "Greening: to OLD-2", "MOB",
                             [step("MOB → OLD-2", "/devices/MOB", {"command": "travel", "destination": "OLD-2"})],
                             {"devices": ["MOB"], "fleet": "tf"})
    old = next(j for j in client.portal.call(e.jobs) if j["id"] == old["id"])
    client.portal.call(e._update, {**old, "status": "waiting"})   # still under way
    f = client.portal.call(e.fleets)
    f[0]["tf_run"] = {"planet": PLANET, "job": old["id"], "phase": "moving"}
    client.portal.call(e.save_fleets, f)
    client.portal.call(e.terraformer_pass)
    jobs = {j["id"]: j for j in client.portal.call(e.jobs)}
    assert jobs[old["id"]]["status"] == "cancelled"
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert run.get("job") != old["id"]


def test_page_lists_only_places_with_a_running_monitor(client):  # noqa: F811
    db = client.app.state.db
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + [
        dev("REGSOL", "atmospheric_regulator", loc="SOL-3-1"),
        dev("MONOFF", "terraform_monitor", loc="SOLARES-4-L4"), dev("LANCE", "thermal_lance", loc="SOLARES-4-L4"),
        dev("REGW", "atmospheric_regulator"), dev("MON", "terraform_monitor", status="monitoring",
                                                  terraform_status={"body": PLANET, **report(temperature=280)})])
    t = client.get("/terraforming", headers={"X-Auth-Request-Email": "joe@example.com"}).text
    assert "REGSOL" not in t and "SOL-3-1" not in t   # no monitor there: left off
    assert "MONOFF" in t and "LANCE" not in t and "its 1 other terraform device(s)" in t   # monitor off: it alone
    assert "REGW" in t and PLANET in t
    import time
    client.portal.call(db.kv_set, "terraform_pending", {"MONOFF": {"on": True, "at": time.time()}})   # just switched on
    out = client.get("/terraforming/world/SOLARES-4-L4", headers={"X-Auth-Request-Email": "joe@example.com", "HX-Request": "true"}).text
    assert "LANCE" in out and "Monitor off" not in out   # switched on: the rest shows


def _at_work(client, devs, terraform=None, wants=None):  # noqa: F811
    db, e = _setup(client, devs, terraform, wants)
    f = client.portal.call(e.fleets)
    f[0]["tf_run"] = {"planet": PLANET, "departed": "2026-11-15T04:00:00+00:00", "phase": "terraforming"}
    client.portal.call(e.save_fleets, f)
    return db, e


def _jobs(client, e, title):  # noqa: F811
    return [j for j in client.portal.call(e.jobs) if title in j["title"]]


def test_a_broken_monitor_isnt_switched_on_again_until_repaired(client):  # noqa: F811
    # live 2026-11-15: Terraformer 1's monitor E13168A9 at 17 %, "activate" refused every 6 minutes
    kit = [dict(d) for d in KIT]
    kit[0].update(status="idle", operational_capacity=17.0)
    db, e = _at_work(client, kit)
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "steer")[0]
    job["steps"][0].update(status="skipped", error="Device non-operational (capacity 17%). Requires repair.")
    client.portal.call(e._update, {**job, "status": "done"})
    client.portal.call(e.terraformer_pass)
    assert len(_jobs(client, e, "steer")) == 1   # not ordered again
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert run["broken"] == {"MON": 17.0} and "MON" in run["upkeep"] and "no service bot" in run["upkeep"]
    rows = client.portal.call(db.fetchall, "SELECT level, title FROM notifications WHERE title LIKE '%out of order%'")
    assert [r["level"] for r in rows] == ["error"]
    ds = client.portal.call(db.kv_get, "devices")
    next(d for d in ds if d["device_code"] == "MON")["operational_capacity"] = 100.0   # repaired
    client.portal.call(db.kv_set, "devices", ds)
    client.portal.call(e.terraformer_pass)
    assert len(_jobs(client, e, "steer")) == 2 and "broken" not in client.portal.call(e.fleets)[0]["tf_run"]


def test_the_service_bot_patrols_and_repaired_devices_come_back_on(client):  # noqa: F811
    carrier = {"device_code": "MOB", "device_type": "mobile_fleet", "location": PLANET, "status": "idle", "tags": ["fleet:tf"],
               "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"]}
    bot = {"device_code": "BOT", "device_type": "service_bot", "location": None, "status": "stowed", "tags": ["fleet:tf"],
           "stowed_in_device_code": "MOB", "features": ["cruise", "repair", "stow", "ami"],
           "available_commands": ["deploy", "set_directive", "repair"]}
    devs = [carrier, bot, dev("MON", "terraform_monitor", status="monitoring"),
            dev("SHA", "orbital_shade", status="terraforming", operational_capacity=30.0)]
    db, e = _at_work(client, devs, wants={"service_bot": 1})
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "upkeep")[0]
    assert [s.get("body") for s in job["steps"]] == [{"command": "deploy"},
                                                     {"command": "set_directive", "directive": "patrol"}]
    client.portal.call(e.cancel, job["id"])
    # on patrol, repairing the shade (switched off by the game)
    ds = client.portal.call(db.kv_get, "devices")
    for d in ds:
        if d["device_code"] == "BOT":
            d.update(location=PLANET, stowed_in_device_code=None, status="repairing (SHA)",
                     ami_directive={"name": "patrol"})
        elif d["device_code"] == "SHA":
            d["status"] = "idle"
    client.portal.call(db.kv_set, "devices", ds)
    client.portal.call(e.terraformer_pass)
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert run["fixing"] == ["SHA"] and "SHA" in run["repair_off"] and "repairing SHA" in run["upkeep"]
    assert len(_jobs(client, e, "upkeep")) == 1
    for d in ds:
        if d["device_code"] == "BOT":
            d["status"] = "idle"
        elif d["device_code"] == "SHA":
            d["operational_capacity"] = 100.0
    client.portal.call(db.kv_set, "devices", ds)
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "upkeep")[-1]
    assert [(s["path"], s.get("body")) for s in job["steps"]] == [("/devices/SHA", {"command": "activate"})]


def test_a_member_added_after_departure_is_brought_by_logistics(client):  # noqa: F811
    # Joe 2026-11-15: a service bot added to Terraformer 1's loadout while it worked at ALAYEBASAN-4
    spare = {"device_code": "SB1", "device_type": "service_bot", "location": "SOL-3", "status": "coordinating",
             "tags": ["spare"], "features": ["cruise", "repair", "stow", "ami"], "available_commands": ["deploy"]}
    db, e = _at_work(client, [dev("MON", "terraform_monitor", status="monitoring"), spare], wants={"service_bot": 1})
    out = client.portal.call(e.terraformer_pass)
    assert any("SB1 (service_bot) is free" in x for x in out)
    job = _jobs(client, e, "upkeep")[0]
    cfg = job["steps"][0]["body"]["configuration"]
    assert cfg["add_tags"] == [f"at:{PLANET.lower()}"] and "spare" in cfg["remove_tags"]
    client.portal.call(e.cancel, job["id"])
    client.portal.call(e.terraformer_pass)
    assert len(_jobs(client, e, "upkeep")) == 1   # not sent for twice
    assert "on the way by logistics: SB1" in client.portal.call(e.fleets)[0]["tf_run"]["upkeep"]
    ds = client.portal.call(db.kv_get, "devices")
    next(d for d in ds if d["device_code"] == "SB1").update(location=PLANET, tags=[f"at:{PLANET.lower()}"], status="idle")
    client.portal.call(db.kv_set, "devices", ds)
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "upkeep")[-1]
    assert job["steps"][0]["body"]["configuration"] == {"add_tags": ["fleet:tf"], "remove_tags": [f"at:{PLANET.lower()}"]}
    assert "fetch" not in client.portal.call(e.fleets)[0]["tf_run"]


def test_old_pins_come_off_members_at_work(client):  # noqa: F811
    reg = dev("REG", "atmospheric_regulator", tags=["at:sol-belt-1", "fleet:tf"])
    db, e = _at_work(client, [dev("MON", "terraform_monitor", status="monitoring"), reg])
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "upkeep")[0]
    assert job["steps"][0]["body"] == {"configuration": {"remove_tags": ["at:sol-belt-1"]}}


def test_an_anomaly_is_one_warning_from_forecast_to_end(client):  # noqa: F811
    # live 2026-11-15: each anomaly was two errors (forecast, then active) with the raw dict as text
    db, e = _setup(client, [dict(d) for d in KIT])
    st = report()
    st["anomaly"] = {"anomaly_type": "volcanic_eruption", "label": "Volcanic Eruption", "severity": "dramatic",
                     "ticks_active": None, "ticks_until": 12}
    assert tr.anomaly_text(st) == "Volcanic Eruption (dramatic) in 12 ticks"
    _report_event(client, st)
    client.portal.call(e.terraformer_pass)
    st["anomaly"].update(ticks_active=0, ticks_until=0)
    assert tr.anomaly_text(st) == "Volcanic Eruption (dramatic), active"
    _report_event(client, st, seq=99951)
    client.portal.call(e.terraformer_pass)
    rows = client.portal.call(db.fetchall, "SELECT level, title FROM notifications WHERE title LIKE '%anomaly%'")
    assert [(r["level"], r["title"].split(": anomaly at ")[1]) for r in rows] == \
        [("warning", "SOL-4: Volcanic Eruption (dramatic) in 12 ticks")]


def test_a_new_planet_takes_everyone_from_the_old_one_without_waiting_for_the_loadout(client):  # noqa: F811
    # live 2026-11-16: Terraformer 1 reassigned ALAYEBASAN-4 → ADHARA-2, short a regulator: Fill from spares flew its
    # carrier to SOLARES and left every device at the old planet
    carrier = {"device_code": "MOB", "device_type": "mobile_fleet", "location": "FAR-4", "status": "idle", "tags": ["fleet:tf"],
               "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"],
               "hosting_replicant": {"name": "Sk3y-34"}}
    spare = {"device_code": "REG2", "device_type": "atmospheric_regulator", "location": "SOL-3", "status": "idle",
             "tags": ["spare"], "features": ["stow"], "available_commands": ["deploy"]}
    devs = [carrier, spare, dev("MON", "terraform_monitor", "FAR-4", status="monitoring"),
            dev("MIR", "orbital_mirror", "FAR-4", status="terraforming")]
    db, e = _setup(client, devs, wants={"atmospheric_regulator": 1, "terraform_monitor": 1, "orbital_mirror": 1,
                                        "mobile_fleet": 1})
    f = client.portal.call(e.fleets)
    f[0]["tf_run"] = {"planet": "FAR-4", "phase": "terraforming"}   # reassigned: departed dropped with the old planet
    client.portal.call(e.save_fleets, f)
    assert client.portal.call(e.fill_fleets, True) == []
    assert client.portal.call(e.terraformer_pass) == [f"Greening: → {PLANET}"]
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [st.get("body") for st in job["steps"]]
    assert bodies[0] == {"command": "deactivate"} and {"command": "travel", "destination": PLANET} in bodies
    assert {"command": "attach", "device": "MIR"} in bodies or {"command": "stow", "target": "MOB"} in bodies


def test_extras_coming_for_the_loadout_are_called_off(client):  # noqa: F811
    # Joe 2026-11-16: Terraformer 1 had prints queued and a spare regulator on its way after Fill from spares filled the gap
    fac = {"device_code": "FAC", "device_type": "autofactory", "location": "SOL-3", "status": "idle", "tags": [],
           "print_queue": [{"device_type": "orbital_mirror", "quantity": 1, "tags": ["fleet:tf"], "virtual": True},
                           {"device_type": "orbital_shade", "quantity": 1, "tags": ["fleet:tf"], "virtual": True}]}
    reg = {"device_code": "REG2", "device_type": "atmospheric_regulator", "location": "SOL-3", "status": "idle",
           "tags": ["at:old-2", "to:old"], "features": ["stow"]}
    aqu = {"device_code": "AQU2", "device_type": "aquifer_tap", "location": "SOL-3", "status": "idle",
           "tags": ["at:old-2", "to:old"], "features": ["stow"]}
    devs = [fac, reg, aqu, dev("MON", "terraform_monitor", status="monitoring"), dev("MIR", "orbital_mirror"),
            dev("REG", "atmospheric_regulator")]
    db, e = _at_work(client, devs, wants={"terraform_monitor": 1, "orbital_mirror": 1, "orbital_shade": 1,
                                          "atmospheric_regulator": 1, "aquifer_tap": 1})
    f = client.portal.call(e.fleets)
    f[0]["tf_run"]["fetch"] = {"REG2": {"type": "atmospheric_regulator", "at": "2026-11-16T13:23:10+00:00"},
                               "AQU2": {"type": "aquifer_tap", "at": "2026-11-16T13:23:10+00:00"}}
    client.portal.call(e.save_fleets, f)
    calls = []

    async def fake_cancel(c, orders):
        calls.append((c["factory"], c["device_type"]))
        return orders
    e.cancel_loadout_print = fake_cancel
    out = client.portal.call(e.terraformer_pass)
    assert calls == [("FAC", "orbital_mirror")]   # the shade is still short
    assert any("REG2 (atmospheric_regulator) not needed" in x for x in out) and any("AQU2 sent on to SOL-4" in x for x in out)
    job = _jobs(client, e, "deliveries")[0]
    bodies = {s["path"]: s["body"]["configuration"] for s in job["steps"]}
    assert bodies["/devices/REG2"] == {"add_tags": ["spare"], "remove_tags": ["at:old-2", "to:old"]}
    assert "at:sol-4" in bodies["/devices/AQU2"]["add_tags"]
    assert list(client.portal.call(e.fleets)[0]["tf_run"]["fetch"]) == ["AQU2"]


def test_untagged_devices_fill_a_working_fleet_and_the_card_says_why_not(client):  # noqa: F811
    # Joe 2026-11-16: three untagged thermal lances idle at FALQUORYX-BELT-1 never went to Terraformer 1
    lance = {"device_code": "LAN2", "device_type": "thermal_lance", "location": "SOL-3", "status": "idle", "tags": [],
             "features": ["stow"]}
    held = {"device_code": "LAN3", "device_type": "thermal_lance", "location": "SOL-3", "status": "idle",
            "tags": ["contract:x"], "features": ["stow"]}
    db, e = _at_work(client, [dev("MON", "terraform_monitor", status="monitoring"), lance, held],
                     wants={"terraform_monitor": 1, "thermal_lance": 2})
    out = client.portal.call(e.terraformer_pass)
    assert any("LAN2 (thermal_lance) is free" in x for x in out) and not any("LAN3" in x for x in out)
    up = client.portal.call(e.fleets)[0]["tf_run"]["upkeep"]
    assert "1× thermal lance (no free spare anywhere" in up


def test_print_missing_counts_spares_on_their_way(client):  # noqa: F811
    # Joe 2026-11-16: Print what's missing printed thermal lances already on their way to Terraformer 1
    fac = {"device_code": "FAC", "device_type": "autofactory", "location": "SOL-3", "status": "idle", "tags": [],
           "available_commands": ["enqueue_print"], "print_queue": []}
    db, e = _at_work(client, [fac, dev("MON", "terraform_monitor", status="monitoring")],
                     wants={"terraform_monitor": 1, "thermal_lance": 2})
    f = client.portal.call(e.fleets)
    f[0]["tf_run"]["fetch"] = {"L1": {"type": "thermal_lance", "at": "2026-11-16T23:00:00+00:00"},
                               "L2": {"type": "thermal_lance", "at": "2026-11-16T23:00:00+00:00"}}
    client.portal.call(e.save_fleets, f)
    r = client.post("/fleets/tf/print", headers=HX)
    assert "Nothing missing" in r.text


def test_planet_pull_is_estimated_from_the_report():
    # live ADHARA-2 2026-11-16 22:24: tectonic delta 0.0 with three lances on → the planet pulls about −0.3 a tick
    from rsweb import terraform as tf
    lance = {"device_type": "thermal_lance", "effects": [{"attribute": "temperature", "direction": "increase"},
                                                         {"attribute": "tectonic", "direction": "increase"},
                                                         {"attribute": "pressure", "direction": "increase"}]}
    st = {"attributes": {"tectonic": {"value": 1.9, "delta": 0.0}, "pressure": {"value": 1.19, "delta": 0.0049},
                         "oxygen": {"value": 19.25, "delta": -0.2022}, "toxicity": {"value": 0.0, "delta": -0.52},
                         "biosphere": {"value": 63.59, "delta": 0.0}},
          "effects": {"devices": {"L1": lance, "L2": lance, "L3": lance,
                                  "AP": {"device_type": "atmo_processor", "effects": [{"attribute": "pressure", "direction": "decrease"}]}},
                      "equilibrium": [{"attribute": a, "direction": d, "strength": "weak"} for a, d in
                                      (("pressure", "increase"), ("oxygen", "decrease"), ("toxicity", "increase"), ("tectonic", "decrease"))]}}
    p = tf.pull(st)
    assert p["tectonic"] == -0.3 and p["pressure"] == 0.025 and p["oxygen"] == -0.702   # biological scrubbing adds +0.5
    assert "toxicity" not in p   # pinned at 0: no estimate
    assert tf.pull_avg([st, st]) == p


def test_world_console_shows_the_pull_number(client):  # noqa: F811
    _setup(client, [dev("MON", "terraform_monitor", status="monitoring"), dev("LAN", "thermal_lance", status="terraforming")])
    st = report(tectonic=1.9)
    st["effects"] = {"devices": {"LAN": {"device_type": "thermal_lance",
                                         "effects": [{"attribute": "tectonic", "direction": "increase"}]}},
                     "equilibrium": [{"attribute": "tectonic", "direction": "decrease", "strength": "weak"}]}
    _report_event(client, st)
    page = client.get(f"/terraforming/world/{PLANET}", headers=H).text
    assert "tectonic decrease (weak, <span" in page and "≈ -0.1/tick" in page


def test_recall_takes_a_terraformer_home_not_to_the_nearest_receiving_point():
    # Joe 2026-11-17: Terraformer 1 at ADHARA-2 would have recalled to ASELOLUSP (another fleet's station)
    from rsweb import fleets as fl
    tf_fleet = {"id": "tf", "role": "terraformer", "home": "SOL", "station": False}
    other = {"id": "m", "role": "mining", "home": "NEAR", "station": True}
    devs = [dict(dev("MON", "terraform_monitor", "FAR-2"))]
    assert fl.recall_target(tf_fleet, [tf_fleet, other], devs, lambda a, b: 1.0) == ("SOL", "its home")


def test_a_working_terraformer_prints_what_no_spare_covers(client):  # noqa: F811
    # Joe 2026-11-17: a terraformer has a long assignment at its planet and should get new devices there
    fac = {"device_code": "FAC", "device_type": "autofactory", "location": "SOL-3", "status": "idle", "tags": [],
           "available_commands": ["enqueue_print"], "print_queue": []}
    db, e = _at_work(client, [fac, dev("MON", "terraform_monitor", status="monitoring")],
                     wants={"terraform_monitor": 1, "thermal_lance": 2})
    client.portal.call(db.kv_set, "blueprints", [{"device_type": "thermal_lance", "print_time": 600}])
    out = client.portal.call(e.terraformer_pass)
    assert any("printing 2" in x for x in out), out
    job = next(j for j in client.portal.call(e.jobs) if (j.get("meta") or {}).get("print"))
    bodies = [s["body"] for s in job["steps"]]
    assert all(b["command"] == "enqueue_print" and b["device_type"] == "thermal_lance" and b["tags"] == ["fleet:tf"]
               for b in bodies) and sum(b["quantity"] for b in bodies) == 2
    client.portal.call(e.cancel, job["id"])
    client.portal.call(e.terraformer_pass)   # the device list hasn't caught up yet: not printed twice
    assert sum(1 for j in client.portal.call(e.jobs) if (j.get("meta") or {}).get("print")) == 1


def test_an_evacuated_fleet_flies_back_with_both_carriers(client):  # noqa: F811
    # live 2026-11-17: Terraformer 1 evacuated ADHARA to SOLARES before an impact and then sat there ("members away from
    # the planet in other systems"), its second carrier holding 9 devices
    def car(code):
        return {"device_code": code, "device_type": "mobile_fleet", "location": "SOL-3", "status": "idle", "tags": ["fleet:tf"],
                "features": ["surge", "cruise"], "attach_capacity": 36, "available_commands": ["travel", "attach"],
                **({"hosting_replicant": {"name": "Sk3y-34"}} if code == "MOB" else {})}
    devs = [car("MOB"), car("MOB2"), dev("MON", "terraform_monitor", "SOL-3", attached_to_device_code="MOB"),
            dev("MIR", "orbital_mirror", "SOL-3", attached_to_device_code="MOB2"), dev("BOT", "service_bot", "FAR-4-L4")]
    db, e = _setup(client, devs, {"planet": "FAR-4"}, wants={"orbital_shade": 3, "terraform_monitor": 1})
    f = client.portal.call(e.fleets)
    f[0]["tf_run"] = {"planet": "FAR-4", "departed": "2026-11-16T14:38:47+00:00", "phase": "returning", "home_trip": True}
    client.portal.call(e.save_fleets, f)
    assert client.portal.call(e.terraformer_pass) == ["Greening: → FAR-4"]
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [(st["path"], st.get("body")) for st in job["steps"]]
    assert ("/devices/MOB", {"command": "travel", "destination": "FAR-4"}) in bodies
    assert ("/devices/MOB2", {"command": "travel", "destination": "FAR-4"}) in bodies
    assert ("/devices/MOB", {"command": "detach", "device": "MON"}) in bodies
    assert ("/devices/MOB2", {"command": "detach", "device": "MIR"}) in bodies
    assert not any("BOT" in p or (b or {}).get("device") == "BOT" for p, b in bodies)   # parked at the planet already
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert run["phase"] == "moving" and run["departed"] and not run.get("home_trip") and not run.get("left")


def test_members_that_dont_fit_board_the_second_carrier(client):  # noqa: F811
    # live 2026-11-18: Terraformer 1 left ADHARA-2 for ALKALAROPS-3 on 20EF9B48 alone; 11 members that had no seat and
    # the empty second carrier 583EBC0D stayed behind, out of reach once the replicant had gone
    def car(code, cap):
        return {"device_code": code, "device_type": "mobile_fleet", "location": "SOL-3", "status": "idle", "tags": ["fleet:tf"],
                "features": ["surge", "cruise", "attach"], "attach_capacity": cap, "available_commands": ["travel", "attach"],
                **({"hosting_replicant": {"name": "Sk3y-34"}} if code == "MOB" else {})}
    devs = [car("MOB", 1), car("MOB2", 36), dev("MON", "terraform_monitor", "SOL-3"),
            dev("MIR", "orbital_mirror", "SOL-3"), dev("SH", "orbital_shade", "SOL-3")]
    db, e = _setup(client, devs, {"planet": "FAR-4"}, wants={"orbital_shade": 1, "orbital_mirror": 1, "terraform_monitor": 1})
    f = client.portal.call(e.fleets)
    f[0]["tf_run"] = {"planet": "FAR-4", "go": True}
    client.portal.call(e.save_fleets, f)
    assert client.portal.call(e.terraformer_pass) == ["Greening: → FAR-4"]
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "terraformer")
    bodies = [(st["path"], st.get("body")) for st in job["steps"]]
    assert ("/devices/MOB", {"command": "attach", "device": "MIR"}) in bodies or \
        ("/devices/MOB", {"command": "attach", "device": "MON"}) in bodies
    two = [b["device"] for p, b in bodies if p == "/devices/MOB2" and (b or {}).get("command") == "attach"]
    assert len(two) == 2
    assert ("/devices/MOB2", {"command": "travel", "destination": "FAR-4"}) in bodies
    assert all(("/devices/MOB2", {"command": "detach", "device": c}) in bodies for c in two)
    # the carrier without the replicant leaves first, while the replicant is still there to command it
    go2 = bodies.index(("/devices/MOB2", {"command": "travel", "destination": "FAR-4"}))
    assert go2 < min(i for i, (p, b) in enumerate(bodies) if p == "/devices/MOB")
    assert not client.portal.call(e.fleets)[0]["tf_run"].get("left")


def test_open_console_reads_its_devices_by_location(client):  # noqa: F811
    """1.481.0: an open console re-reads its world's devices (GET /devices?location=) at most every DEVICE_READ_S."""
    from rsweb import web_terraform as wt
    db = client.app.state.db
    world = client.app.state.api.http._transport.app.state.world
    wt._dev_read.clear()
    live = dev("SHADE1", "orbital_shade", loc=PLANET, status="terraforming")
    world.devices.append({**live, "operational_capacity": 42.0})
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + [
        {**live, "status": "idle", "operational_capacity": 90.0},
        dev("MON", "terraform_monitor", loc=PLANET, status="monitoring", terraform_status={"body": PLANET, **report(temperature=280)})])
    H = {"X-Auth-Request-Email": "joe@example.com", "HX-Request": "true"}
    out = client.get(f"/terraforming/world/{PLANET}", headers=H).text
    shade = next(d for d in client.portal.call(db.kv_get, "devices") if d["device_code"] == "SHADE1")
    assert shade["status"] == "terraforming" and shade["operational_capacity"] == 42.0
    assert "devices read" in out
    world.devices[-1]["status"] = "idle"   # a second ask within the window reads nothing
    client.get(f"/terraforming/world/{PLANET}", headers=H)
    shade = next(d for d in client.portal.call(db.kv_get, "devices") if d["device_code"] == "SHADE1")
    assert shade["status"] == "terraforming"


def test_location_read_falls_back_to_fleet_tags(client):  # noqa: F811
    """1.482.0: a game answer with devices from elsewhere (filter ignored) reads the fleet tags seen at the world."""
    from rsweb import web_terraform as wt
    db = client.app.state.db
    world = client.app.state.api.http._transport.app.state.world
    world.ignore_location = True
    wt._dev_read.clear()
    live = dev("SHADE2", "orbital_shade", loc=PLANET, status="terraforming")
    world.devices.insert(0, dev("FAR", "orbital_shade", loc="SOL-3", status="idle"))
    world.devices.append(live)
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + [
        {**live, "status": "idle"},
        dev("MON", "terraform_monitor", loc=PLANET, status="monitoring", terraform_status={"body": PLANET, **report(temperature=280)})])
    client.get(f"/terraforming/world/{PLANET}", headers={"X-Auth-Request-Email": "joe@example.com", "HX-Request": "true"})
    devs = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices")}
    assert devs["SHADE2"]["status"] == "terraforming" and "FAR" not in devs   # nothing from elsewhere kept
    rec = client.portal.call(db.kv_get, "location_reads")[PLANET]
    assert rec["via"] == "tags" and rec["elsewhere"] >= 1


def test_command_stays_pending_until_the_game_agrees(client):  # noqa: F811
    """1.491.0: a commanded setting stays dotted past 2 minutes, and is dropped once a device read agrees."""
    import time
    from rsweb import web_terraform as wt
    db = client.app.state.db
    wt._dev_read.clear()
    sep = dev("SEP", "gas_separator", status="terraforming", settings={"strength": 1.0, "direction": "increase"})
    client.portal.call(db.kv_set, "devices", client.portal.call(db.kv_get, "devices") + [sep,
        dev("MON", "terraform_monitor", status="monitoring", terraform_status={"body": PLANET, **report(temperature=280)})])
    client.portal.call(db.kv_set, wt.PENDING_KV, {"SEP": {"set": {"direction": "decrease"}, "at": time.time() - 300}})
    H = {"X-Auth-Request-Email": "joe@example.com", "HX-Request": "true"}
    client.get(f"/terraforming/world/{PLANET}", headers=H)
    assert "SEP" in client.portal.call(db.kv_get, wt.PENDING_KV)   # 5 minutes on, the game still says increase
    devs = client.portal.call(db.kv_get, "devices")
    next(d for d in devs if d["device_code"] == "SEP")["settings"]["direction"] = "decrease"
    client.portal.call(db.kv_set, "devices", devs)
    client.get(f"/terraforming/world/{PLANET}", headers=H)
    assert "SEP" not in client.portal.call(db.kv_get, wt.PENDING_KV)   # agreed: settled


def test_a_finished_trip_waits_for_a_fresh_list_and_clears_left_behind(client):  # noqa: F811
    # live 2026-11-20: 16 devices on 583EBC0D were detached at ALPHERAG-3 at 00:40:16; the pass at 00:40:20 read the
    # device list from before, saw them aboard, and listed them as left behind for good
    from datetime import timedelta
    def car(code):
        return {"device_code": code, "device_type": "mobile_fleet", "location": PLANET, "status": "idle", "tags": ["fleet:tf"],
                "features": ["surge", "cruise", "attach"], "attach_capacity": 36, "available_commands": ["travel", "attach"],
                **({"hosting_replicant": {"name": "Sk3y-34"}} if code == "MOB" else {})}
    devs = [car("MOB"), car("MOB2"), dev("MON", "terraform_monitor", status="monitoring"), dev("MIR", "orbital_mirror"),
            dev("SH", "orbital_shade", attached_to_device_code="MOB2")]
    db, e = _at_work(client, devs, wants={"terraform_monitor": 1, "orbital_mirror": 1, "orbital_shade": 1})
    now = datetime.now(timezone.utc)
    f = client.portal.call(e.fleets)
    f[0]["tf_run"].update({"left": ["MIR", "SH"], "job_end": now.isoformat(timespec="seconds")})
    client.portal.call(e.save_fleets, f)
    client.portal.call(db.kv_set, "sync:devices", {"ok": True, "at": (now - timedelta(seconds=5)).isoformat(timespec="seconds")})
    client.portal.call(e.terraformer_pass)
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert run["left"] == ["SH"] and run.get("job_end")   # MIR is at work: off the list
    assert not _jobs(client, e, "devices to")             # the list predates the trip's end: nothing moves yet
    client.portal.call(db.kv_set, "sync:devices", {"ok": True, "at": (now + timedelta(seconds=60)).isoformat(timespec="seconds")})
    client.portal.call(e.terraformer_pass)
    run = client.portal.call(e.fleets)[0]["tf_run"]
    assert not run.get("job_end") and not run.get("left")
    job = _jobs(client, e, "devices to")[0]
    assert ("/devices/MOB2", {"command": "detach", "device": "SH"}) in [(s["path"], s.get("body")) for s in job["steps"]]


def test_recall_is_the_terraformers_own_return_home(client):  # noqa: F811
    # live 2026-11-20: Joe recalled Terraformer 1 at ALPHERAG-3 and nothing compacted or moved. The generic recall held
    # the fleet (the terraformer pass never ran) and asked one carrier to attach everything as it stood.
    def d(code, t, **kw):
        return {"device_code": code, "device_type": t, "location": PLANET, "status": "idle", "tags": ["fleet:tf"],
                "features": ["cruise", "terraform"], "available_commands": ["activate", "deactivate", "travel"], **kw}
    car = d("CAR", "mobile_fleet", features=["surge", "cruise", "attach"], attach_capacity=36, replicant_code="ED399202",
            available_commands=["attach", "detach", "travel"])
    devs = [car, d("MON", "terraform_monitor", status="monitoring"), d("MIR", "orbital_mirror"),
            d("REG", "atmospheric_regulator", features=["cruise", "modular", "terraform"],
              available_commands=["activate", "compact", "deactivate", "travel", "unfurl"])]
    db, e = _at_work(client, devs)
    f = client.portal.call(e.fleets)
    f[0]["mission"] = {"status": "ended", "targets": [], "log": [], "job": None, "phase": "recall"}   # an old one, as live
    client.portal.call(e.save_fleets, f)
    r = client.post("/fleets/tf/control", data={"action": "recall_now"}, headers=HX)
    assert r.status_code == 200
    f = client.portal.call(e.fleets)[0]
    assert not f.get("recall_hold") and f["terraform"]["planet"] == "" and f["tf_run"]["home_trip"]
    assert (f.get("mission") or {}).get("status") == "ended"   # no generic homing mission
    client.portal.call(db.kv_set, "sync:devices", {"ok": True, "at": "2099-01-01T00:00:00+00:00"})
    client.portal.call(e.terraformer_pass)
    job = _jobs(client, e, "to SOL")[0]
    descs = [s["desc"] for s in job["steps"]]
    assert "deactivate MON" in descs and any("compact" in x and "REG" in x for x in descs), descs
    assert any("attach MIR" in x for x in descs) and any("CAR →" in x for x in descs)
    html = client.get("/fleets/details?fleet=tf", headers=H).text
    assert "recalling" in html


def test_harmonic_dampener_lowers_high_tectonic_only():
    """v4.2.0: the harmonic dampener (tectonic -0.5, pressure -0.02) is the terraformer's tool for tectonic."""
    kit = KIT + [dev("DAM", "harmonic_dampener")]
    p = tr.plan(report(tectonic=55), tr.HUMANS, kit, CFG)
    assert p["set"]["DAM"]["on"] and p["why"]["harmonic_dampener"] == "tectonic down"
    p = tr.plan(report(tectonic=15), tr.HUMANS, kit, CFG)
    assert not p["set"]["DAM"]["on"]
    assert tr.tf.RATES["harmonic_dampener"] == {"tectonic": 0.5, "pressure": 0.02}
