from rsweb import fleets as fl
from test_ops import H, HX, client, eng  # noqa: F401  (fixture)


def dev(code, t, loc=None, **kw):
    return {"device_code": code, "device_type": t, "location": loc, "status": kw.pop("status", "idle"),
            "tags": kw.pop("tags", ["fleet:f"]), **kw}


def _reach_everywhere(e):
    """Every system commandable (a relay network with a replicant everywhere): relocations aren't held for reach."""
    async def commandable(devices, stars=None, without=None, **kw):
        return {fl.star_of(d.get("location")) for d in devices} | {"SOL", "LERNA", "LYRHYRAN", "FALQUORYX", "A", "B",
                                                                    "ABOTEIN", "AHEADB"}
    e.commandable = commandable


def test_readiness_counts_only_what_is_in_the_home_system():
    f = {"id": "f", "home": "A", "station": True, "wants": {"mining_drone": 3, "surge_carrier": 1}}
    devs = [dev("C", "surge_carrier", "A-OORT"),
            dev("M1", "mining_drone", None, attached_to_device_code="C"),     # aboard the carrier in A
            dev("M2", "mining_drone", "A-BELT-1"),
            dev("M3", "mining_drone", "B-BELT-1")]                             # elsewhere: doesn't count
    r = fl.readiness(f, devs)
    assert not r["ready"] and r["short"] == {"mining_drone": 1} and r["elsewhere"] == {"mining_drone": ["M3"]}
    assert "1× mining drone (1 elsewhere)" in fl.readiness_text(r)
    devs[3]["location"] = "A-BELT-1"
    assert fl.readiness(f, devs)["ready"]


def _fleet(e, client, devs, **f):
    client.portal.call(client.app.state.db.kv_set, "devices", devs)
    base = {"id": "f", "name": "F", "role": "mining", "home": "SOL", "station": True,
            "wants": {"mining_drone": 2, "surge_carrier": 1}}
    client.portal.call(e.save_fleets, [{**base, **f}])


def test_new_home_does_not_wait_for_a_complete_loadout(client):
    """Owner 2026-10-21: the loadout is no barrier to moving; the loadout pass fills the fleet at its new home."""
    e = eng(client)
    _reach_everywhere(e)
    devs = [dev("C", "surge_carrier", "SOL-OORT", features=["surge"], attach_capacity=9),
            dev("M1", "mining_drone", "SOL-BELT-1")]
    _fleet(e, client, devs)
    f = client.portal.call(e.fleets)[0]
    f["home"] = "ABOTEIN"
    how = client.portal.call(e.start_relocation, f, "SOL", "ABOTEIN", devs)
    assert "pending" not in how and f["home"] == "ABOTEIN" and not f.get("pending_home")


def test_new_home_moves_from_wherever_the_fleet_is_gathered(client):
    """Seen live 2026-10-11: a fleet back from a mission in LYRHYRAN's direction got a new home and waited for its
    loadout in FALQUORYX, its old home — all in one place anywhere is enough."""
    e = eng(client)
    _reach_everywhere(e)
    devs = [dev("C", "surge_carrier", "LERNA-OORT", features=["surge"], attach_capacity=9),
            dev("M1", "mining_drone", None, attached_to_device_code="C"), dev("M2", "mining_drone", "LERNA-BELT-1")]
    r = fl.readiness_anywhere({"id": "f", "home": "SOL", "station": True, "wants": {"mining_drone": 2, "surge_carrier": 1}},
                              devs, prefer="SOL")
    assert r["ready"] and r["at"] == "LERNA"
    _fleet(e, client, devs)
    items = client.portal.call(e.fleets)
    f = items[0]
    f["home"] = "ABOTEIN"
    how = client.portal.call(e.start_relocation, f, "SOL", "ABOTEIN", devs)
    assert "pending" not in how and f["home"] == "ABOTEIN" and not f.get("pending_home")
    assert "relocation mission" in how and f["mission"]["from"] == "LERNA"   # mining too, seats allowing (1.456.0)
    f = {**f, "role": "explore", "home": "ABOTEIN", "mission": None}
    client.portal.call(e.start_relocation, f, "SOL", "ABOTEIN", devs)
    assert f["mission"]["from"] == "LERNA"


def test_mission_waits_at_the_gate_until_complete_or_sent_anyway(client):
    e = eng(client)
    devs = [dev("C", "surge_carrier", "SOL-OORT"), dev("M1", "mining_drone", None, attached_to_device_code="C")]
    m = {"status": "running", "phase": "gather", "idx": 0, "targets": ["ABOTEIN"], "log": [], "opts": {}}
    _fleet(e, client, devs, mission=m)
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["phase"] == "gather" and m["watch_note"].startswith("waiting to leave") and not m.get("departed")
    assert "Launch anyway" in client.get("/fleets/details?all=1", headers=H).text
    client.post("/fleets/f/control", data={"action": "partial"}, headers=HX)
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m.get("departed") and m["phase"] != "gather"


def test_mission_boards_everyone_before_it_leaves(client):
    """Seen live 2026-10-11: Surveyor 3's gather failed, a retry flew the empty vessel off — in the system isn't aboard."""
    e = eng(client)
    devs = [dev("C", "surge_carrier", "SOL-OORT", features=["surge"], attach_capacity=9),
            dev("M1", "mining_drone", None, attached_to_device_code="C"), dev("M2", "mining_drone", "SOL-BELT-1")]
    m = {"status": "running", "phase": "gather", "idx": 0, "targets": ["ABOTEIN"], "log": [], "opts": {}}
    _fleet(e, client, devs, mission=m)
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert not m.get("departed") and "not aboard yet (M2)" in m["watch_note"] and m["phase"] == "assemble"
    assert any(j["title"] == "F: board before leaving" for j in client.portal.call(e.jobs))


def test_mission_with_no_room_aboard_stalls_and_names_the_extra_cargo(client):
    """Live 2026-10-23..25: Surveyor 2's vessel at FALQUORYX held a fleetless FTL slingshot, its 8th survey drone never
    fit and the mission re-logged the same problem for 41 h. Now it stalls (alert, auto retry); Launch anyway leaves."""
    e = eng(client)
    hold = [{"device_code": "M1", "device_type": "mining_drone"}, {"device_code": "X", "device_type": "replicant_matrix"},
            {"device_code": "S", "device_type": "ftl_slingshot"}]
    devs = [dev("C", "heaven_vessel", "SOL-OORT", features=["surge"], stow_capacity=3, stow_used=3, stowed_devices=hold),
            dev("M1", "mining_drone", None, stowed_in_device_code="C", status="stowed", features=["stow"]),
            dev("M2", "mining_drone", "SOL-OORT", features=["stow"]),
            dev("X", "replicant_matrix", None, stowed_in_device_code="C", status="stowed", tags=[]),
            dev("S", "ftl_slingshot", None, stowed_in_device_code="C", status="stowed", tags=[])]
    m = {"status": "running", "phase": "gather", "idx": 0, "targets": ["ABOTEIN"], "log": [], "opts": {}}
    _fleet(e, client, devs, mission=m, wants={"mining_drone": 2, "heaven_vessel": 1})
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["status"] == "stalled" and not m.get("departed") and m["auto_retry"]["at"]
    assert "M2 (mining_drone)" in m["watch_note"] and "S ftl_slingshot, not in the fleet" in m["watch_note"]
    assert "X replicant_matrix" not in m["watch_note"]
    assert "Launch anyway" in client.get("/fleets/details?all=1", headers=H).text
    client.post("/fleets/f/control", data={"action": "partial"}, headers=HX)
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["status"] == "running" and m.get("departed")


def test_add_devices_lists_other_fleets_members_grouped(client):
    e = eng(client)
    devs = [dev("M1", "mining_drone", "SOL-BELT-1", tags=["fleet:other"]), dev("M2", "mining_drone", "SOL-BELT-1", tags=[]),
            dev("M3", "mining_drone", "SOL-BELT-1", tags=["fleet:f"])]
    client.portal.call(client.app.state.db.kv_set, "devices", devs)
    client.portal.call(e.save_fleets, [{"id": "f", "name": "F", "role": "mining", "home": "SOL", "wants": {}},
                                       {"id": "other", "name": "Other", "role": "mining", "home": "SOL", "wants": {}}])
    page = client.get("/fleets/details?all=1", headers=H).text
    assert 'name="add"' not in page                                    # the list loads when the box opens
    card = client.get("/fleets/f/picker", headers=H).text
    assert "in no fleet" in card and "in Other" in card
    assert card.index("in no fleet") < card.index("in Other")          # fleetless first
    assert 'name="add" value="M3"' not in card                        # its own members aren't offered


def test_trip_eta_and_busy_errors():
    from rsweb import automations as au
    eta = au._trip_eta({"route": [{"time_seconds": 3600}, {"time_seconds": 18000}]})
    assert 21500 < (eta - au._now()).total_seconds() <= 21600
    assert au._trip_eta({"arrives_at": "2030-01-01T00:00:00Z"}).year == 2030
    assert au.BUSY_RE.search("Cannot deploy while replicant is travelling")
    assert au.BUSY_RE.search("Device is already in motion") and not au.BUSY_RE.search("Unknown star designation")


def test_long_trip_wait_and_busy_retry(client):
    from datetime import timedelta
    from rsweb import automations as au
    e = eng(client)
    db = client.app.state.db
    sent = []

    async def fake_send(method, path, body, label):
        sent.append((path, (body or {}).get("command")))
        if (body or {}).get("command") == "travel":
            return True, {"route": [{"time_seconds": 6 * 3600}]}, None
        if (body or {}).get("command") == "deploy" and len([x for x in sent if x[1] == "deploy"]) == 1:
            return False, None, "Cannot deploy while replicant is travelling"
        return True, {}, None
    e.send = fake_send
    steps = [au.step("V → FAR", "/devices/V1", {"command": "travel", "destination": "FAR"}),
             {**au.step("wait for V1 at FAR", "", None, method="WAIT", wait=["travel.arrived"]), "wait_device": "V1"},
             au.step("deploy D1", "/devices/D1", {"command": "deploy"})]
    job = client.portal.call(e.create_job, "fleets", "trip", "V1", steps, {}, True)
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == job["id"])
    assert job["steps"][1]["status"] == "waiting" and job["steps"][1]["timeout"] > 6 * 3600   # waits out the ETA
    # past the timeout but the vessel is still surging: keep waiting
    client.portal.call(db.kv_set, "devices", [{"device_code": "V1", "status": "surging", "location": None, "unlisted": True}])
    jobs = client.portal.call(e.jobs)
    j = next(x for x in jobs if x["id"] == job["id"])
    j["steps"][1]["started_at"] = (au._now() - timedelta(hours=8)).isoformat()
    client.portal.call(e.save_jobs, jobs)
    client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["steps"][1]["status"] == "waiting" and j["steps"][1].get("extended") == 1
    # it arrives; the deploy is refused once (still travelling) and retried, not skipped
    client.portal.call(db.kv_set, "devices", [{"device_code": "V1", "status": "idle", "location": "FAR-OORT"}])
    j["steps"][1]["status"] = "done"
    j["idx"], j["status"] = 2, "running"
    jobs = [x if x["id"] != j["id"] else j for x in client.portal.call(e.jobs)]
    client.portal.call(e.save_jobs, jobs)
    client.portal.call(e._advance, j["id"])
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["steps"][2]["status"] == "retrying" and j["status"] == "waiting"
    j["steps"][2]["retry_at"] = au._now().isoformat()
    client.portal.call(e.save_jobs, [x if x["id"] != j["id"] else j for x in client.portal.call(e.jobs)])
    client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["steps"][2]["status"] == "done" and j["status"] == "done"


def _trip_job(client, e, extra_steps):
    from rsweb import automations as au

    async def fake_send(method, path, body, label):
        if (body or {}).get("command") == "travel":
            return True, {"arrives_at": (au._now()).isoformat()}, None
        if (body or {}).get("command") == "deploy":
            return False, None, "Cannot deploy while replicant is travelling"
        return True, {}, None
    e.send = fake_send
    steps = [au.step("V → FAR", "/devices/V1", {"command": "travel", "destination": "FAR"}),
             {**au.step("wait for V1 at FAR", "", None, method="WAIT", wait=["travel.arrived"], match={"destination": "FAR"}),
              "wait_device": "V1"}] + extra_steps
    job = client.portal.call(e.create_job, "fleets", "trip", "V1", steps, {}, True)
    return job["id"]


def test_canceled_trip_stops_the_job(client):
    from rsweb import automations as au
    e = eng(client)
    jid = _trip_job(client, e, [au.step("deploy D1", "/devices/D1", {"command": "deploy"})])
    client.portal.call(e.on_event, {"event": "travel.cancelled", "device_code": "V1", "payload": {"origin": "HOME", "return_time_seconds": 600}})
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == jid)
    assert j["status"] == "failed" and "travel canceled" in j["steps"][1]["error"] and j["steps"][2]["status"] == "pending"


def test_timed_out_arrival_somewhere_else_stops_the_job(client):
    from datetime import timedelta
    from rsweb import automations as au
    e = eng(client)
    jid = _trip_job(client, e, [au.step("deploy D1", "/devices/D1", {"command": "deploy"})])
    client.portal.call(client.app.state.db.kv_set, "devices", [{"device_code": "V1", "status": "idle", "location": "HOME-OORT"}])
    jobs = client.portal.call(e.jobs)
    j = next(x for x in jobs if x["id"] == jid)
    j["steps"][1]["started_at"] = (au._now() - timedelta(hours=10)).isoformat()
    j["steps"][1]["timeout"] = 60
    client.portal.call(e.save_jobs, jobs)
    client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == jid)
    assert j["status"] == "failed" and "didn't arrive at FAR" in j["steps"][1]["error"]


def test_busy_retry_stops_when_the_carrier_turned_back(client):
    from rsweb import automations as au
    e = eng(client)
    db = client.app.state.db
    client.portal.call(db.kv_set, "devices", [{"device_code": "V1", "status": "idle", "location": "FAR-OORT"},
                                              {"device_code": "D1", "status": "stowed", "stowed_in_device_code": "V1"}])
    jid = _trip_job(client, e, [au.step("deploy D1", "/devices/D1", {"command": "deploy"})])
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == jid)
    j["steps"][1]["status"], j["idx"], j["status"] = "done", 2, "running"
    client.portal.call(e.save_jobs, [x if x["id"] != jid else j for x in client.portal.call(e.jobs)])
    client.portal.call(e._advance, jid)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == jid)
    assert j["steps"][2]["status"] == "retrying"
    # the vessel turned back home
    client.portal.call(db.kv_set, "devices", [{"device_code": "V1", "status": "travelling", "location": "FAR-OORT",
                                               "travel": {"destination": "HOME-OORT"}},
                                              {"device_code": "D1", "status": "stowed", "stowed_in_device_code": "V1"}])
    client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == jid)
    assert j["status"] == "failed" and "heading to HOME, not FAR" in j["steps"][2]["error"]


def test_bulk_add_and_remove_tags(client):
    from rsweb import web_bulk as wb
    assert wb.clean_tags("Spare, to:SOL  bad*tag") == ["spare", "to:sol", "badtag"]
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices")
    codes = [d["device_code"] for d in devs[:2]]
    page = client.get("/fleet", headers=H).text
    assert "Device list" in page and 'value="add_tags"' in page
    assert "Tags to add" in client.get("/fleet/bulk-form?command=add_tags", headers=HX).text
    r = client.post("/fleet/bulk", data={"command": "add_tags", "tags": "keep, Spare", "codes": codes}, headers=HX)
    assert "added: 2 of 2" in r.text
    by = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices")}
    assert all({"keep", "spare"} <= set(by[c].get("tags") or []) for c in codes)
    r = client.post("/fleet/bulk", data={"command": "remove_tags", "tags": "keep", "codes": codes}, headers=HX)
    assert "removed: 2 of 2" in r.text
    by = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices")}
    assert all("keep" not in (by[c].get("tags") or []) and "spare" in by[c]["tags"] for c in codes)


def test_prospects_ward_column_add_and_remove(client):
    e = eng(client)
    db = client.app.state.db
    client.get("/systems/SOL", headers=H)   # a scanned system on the prospects list
    devs = client.portal.call(db.kv_get, "devices")
    devs.append({"device_code": "WD1", "device_type": "system_ward", "location": "SOL-3", "status": "inactive",
                 "available_commands": ["activate"], "tags": []})
    client.portal.call(db.kv_set, "devices", devs)
    page = client.get("/systems/prospects", headers=H).text
    assert "Prospects" in page and "add ward" in page and "WD1 idle" in page
    r = client.post("/systems/SOL/ward", data={"action": "add"}, headers=HX)
    assert "activating WD1" in r.text
    jobs = client.portal.call(e.jobs)
    assert any("activate ward WD1" in j["title"] for j in jobs)
    # once active: shown as yours, and remove deactivates it
    for d in devs:
        if d["device_code"] == "WD1":
            d["status"] = "warding"
    client.portal.call(db.kv_set, "devices", devs)
    client.portal.call(e.ward_orders_pass)
    assert "SOL" not in (client.portal.call(db.kv_get, "ward_orders") or {})
    assert "⛨ yours" in client.get("/systems/prospects", headers=H).text
    r = client.post("/systems/SOL/ward", data={"action": "remove"}, headers=HX)
    assert "deactivating WD1" in r.text


def test_add_ward_sends_a_spare_or_prints(client):
    e = eng(client)
    db = client.app.state.db
    client.get("/systems/SOL", headers=H)
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") != "system_ward"]
    client.portal.call(db.kv_set, "devices", devs + [{"device_code": "WD2", "device_type": "system_ward", "location": "SOL-BELT-1",
                                                     "status": "stowed", "tags": ["spare"]}])
    msg = client.portal.call(e.order_ward, "ABOTEIN", "joe")
    assert "sending spare ward WD2" in msg
    job = next(j for j in client.portal.call(e.jobs) if "WD2 → ABOTEIN" in j["title"])
    assert job["steps"][0]["body"]["configuration"]["add_tags"] == ["to:abotein"]
    client.portal.call(db.kv_set, "devices", devs)
    msg = client.portal.call(e.order_ward, "LERNA", "joe")
    assert "print" in msg or "no spare ward and no autofactory" in msg


def test_ward_prints_spread_over_factories_and_skip_compacted_ones():
    from rsweb import ward_orders as wo
    pos = {"A": {"x": 0, "y": 0, "z": 0}, "B": {"x": 1, "y": 0, "z": 0}}
    f1 = {"device_code": "F1", "device_type": "autofactory", "location": "A-1", "tags": ["fleet:hub"],
          "print_queue": [{"device_type": "system_ward", "tags": ["to:b"]}]}
    f2 = {"device_code": "F2", "device_type": "autofactory", "location": "A-2", "tags": ["fleet:hub"]}
    f3 = {"device_code": "F3", "device_type": "autofactory", "location": "A-3", "status": "compacted"}
    assert wo.factory_near([f1, f2, f3], "B", set(), pos, 100)["device_code"] == "F2"
    assert wo.factory_near([f1, f2, f3], "B", set(), pos, 100, {"F2": 2})["device_code"] == "F1"
    f4 = {"device_code": "F4", "device_type": "autofactory", "location": "B-4", "print_queue": [{}, {}]}
    assert wo.factory_near([f1, f2, f4], "B", set(), pos, 100)["device_code"] == "F2"   # queue before distance
    assert wo.queued_at(f1, "B") == 0 and wo.queued_at(f2, "B") is None


def test_queued_ward_print_gives_way_to_a_spare(client):
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") not in ("system_ward", "autofactory")]
    fac = {"device_code": "FX1", "device_type": "autofactory", "location": "SOL-1", "status": "printing (system_ward)",
           "printing": {"device_type": "system_ward", "tags": ["to:lerna"]},
           "print_queue": [{"device_type": "system_ward", "tags": ["to:abotein"]}]}
    spare = {"device_code": "WD9", "device_type": "system_ward", "location": "SOL-BELT-1", "status": "inactive", "tags": []}
    client.portal.call(db.kv_set, "devices", devs + [fac, spare])
    client.portal.call(db.kv_set, "ward_orders", {"ABOTEIN": {"at": "2099-01-01T00:00:00+00:00", "how": "print", "factory": "FX1"},
                                                  "LERNA": {"at": "2099-01-01T00:00:00+00:00", "how": "print", "factory": "FX1"}})
    client.portal.call(e.ward_orders_pass)
    orders = client.portal.call(db.kv_get, "ward_orders")
    assert orders["ABOTEIN"]["how"] == "send" and orders["ABOTEIN"]["device"] == "WD9"
    assert orders["LERNA"]["how"] == "print"          # already printing: left alone
    job = next(j for j in client.portal.call(e.jobs) if "WD9 → ABOTEIN" in j["title"])
    assert job["steps"][0]["body"] == {"command": "dequeue_print", "index": 0}
    assert job["steps"][1]["body"]["configuration"]["add_tags"] == ["to:abotein"]


def test_to_tag_naming_a_fleet_means_its_home():
    from rsweb import loadouts as lo
    d = {"tags": ["to:sol-printing-hub"]}
    assert lo.bound_for(d, {"SOLARES"}, {"sol-printing-hub": "SOLARES"}) == "SOLARES"
    assert lo.bound_for({"tags": ["to:solares"]}, {"SOLARES"}) == "SOLARES"
    steps = lo.arrived_steps("X1", {"device_code": "X1", "location": "SOLARES-2", "tags": ["to:sol-printing-hub"]}, {})
    assert "to:sol-printing-hub" in steps[-1]["body"]["configuration"]["remove_tags"]


def test_removing_a_ward_order_drops_its_queued_print(client):
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") not in ("system_ward", "autofactory")]
    fac = {"device_code": "FX2", "device_type": "autofactory", "location": "SOL-1",
           "print_queue": [{"device_type": "system_ward", "tags": ["to:lerna"]}, {"device_type": "system_ward", "tags": ["to:abotein"]}]}
    client.portal.call(db.kv_set, "devices", devs + [fac])
    client.portal.call(db.kv_set, "ward_orders", {"ABOTEIN": {"at": "2099-01-01T00:00:00+00:00", "how": "print", "factory": "FX2"}})
    msg = client.portal.call(e.remove_ward, "ABOTEIN", "joe")
    assert "queued print on FX2 dropped" in msg
    job = next(j for j in client.portal.call(e.jobs) if "drop the queued ward for ABOTEIN" in j["title"])
    assert job["steps"][0]["body"] == {"command": "dequeue_print", "index": 1}


def test_systems_page_requests_relays_and_beacons_and_lists_fleets(client):
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") not in ("ftl_relay", "ftl_beacon")]
    client.portal.call(db.kv_set, "devices", devs + [
        {"device_code": "RL1", "device_type": "ftl_relay", "location": "SOL-BELT-1", "status": "stowed", "tags": ["spare"]},
        {"device_code": "BC1", "device_type": "ftl_beacon", "location": "SOL-2", "status": "monitoring", "tags": []}])
    client.portal.call(e.save_fleets, [{"id": "h", "name": "Homers", "role": "mining", "home": "SOL", "station": True, "wants": {}},
                                       {"id": "x", "name": "Scouts", "role": "explore", "home": "LERNA", "wants": {},
                                        "mission": {"status": "running", "targets": ["SOL-3"]}}])
    page = client.get("/systems", headers=H).text
    row = page[page.index('href="/systems/SOL"'):].split("</tr>")[0]
    assert "⌂ Homers" in row and "→ Scouts" in row
    assert 'data-kind="relay"' in row and 'data-kind="beacon"' in row and 'class="op-chk"' in row
    r = client.post("/systems/ABOTEIN/ward", data={"action": "add", "kind": "relay"}, headers=HX)
    assert "sending spare FTL relay RL1 to ABOTEIN" in r.text
    assert client.portal.call(db.kv_get, "relay_requests")["ABOTEIN"]["device"] == "RL1"
    r = client.post("/systems/SOL/ward", data={"action": "remove", "kind": "beacon"}, headers=HX)
    assert "retiring BC1 in SOL" in r.text          # a beacon has no off switch ("Nothing to deactivate")
    job = next(j for j in client.portal.call(e.jobs) if "BC1 in SOL and mark it spare" in j["title"])
    assert len(job["steps"]) == 1 and job["steps"][0]["body"]["configuration"]["add_tags"] == ["spare"]
    r = client.post("/systems/ABOTEIN/ward", data={"action": "remove", "kind": "relay"}, headers=HX)
    assert "order canceled" in r.text and "ABOTEIN" not in client.portal.call(db.kv_get, "relay_requests")


def test_requested_beacon_goes_to_the_local_civilization(client):
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") != "ftl_beacon"]
    beacon = {"device_code": "BC7", "device_type": "ftl_beacon", "location": "LOR-1", "status": "monitoring", "tags": [],
              "available_commands": ["stow", "deploy"]}
    vessel = {"device_code": "CV7", "device_type": "cargo_vessel", "location": "LOR-1", "status": "idle", "features": ["cruise", "stow"],
              "stow_capacity": 4, "tags": []}
    client.portal.call(db.kv_set, "devices", devs + [beacon, vessel])
    client.portal.call(db.kv_set, "beacon_requests", {"LOR": {"at": "2099-01-01T00:00:00+00:00", "how": "send", "device": "BC7"}})

    async def cov():
        return [{"location": "LOR-3", "star": "LOR", "open": [{"designation": "E1"}], "completed": [], "life": None}]
    e.civ_coverage = cov
    client.portal.call(e.ward_orders_pass)
    job = next(j for j in client.portal.call(e.jobs) if j["title"].startswith("beacon to the civilization at LOR-3"))
    assert [s["desc"] for s in job["steps"]][-2:] == ["CV7: travel LOR-1 → LOR-3", "deploy beacon BC7 at LOR-3"]
    assert "LOR" in client.portal.call(db.kv_get, "beacon_requests")         # not done until it works at LOR-3
    page = client.get("/systems", headers=H).text
    assert "local civilization at LOR-3" in page
    beacon.update(location="LOR-3")
    client.portal.call(db.kv_set, "devices", devs + [beacon, vessel])
    client.portal.call(e.ward_orders_pass)
    assert "LOR" not in client.portal.call(db.kv_get, "beacon_requests")


def test_requested_beacon_covers_every_civilization_in_the_system(client):
    """Joe 2026-10-22: two civilizations in one system both get a beacon from one Add."""
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") not in ("ftl_beacon", "autofactory")]
    at3 = {"device_code": "BC3", "device_type": "ftl_beacon", "location": "LOR-3", "status": "monitoring", "tags": []}
    loose = {"device_code": "BC7", "device_type": "ftl_beacon", "location": "LOR-1", "status": "monitoring", "tags": [],
             "available_commands": ["stow", "deploy"]}
    vessel = {"device_code": "CV7", "device_type": "cargo_vessel", "location": "LOR-1", "status": "idle", "features": ["cruise", "stow"],
              "stow_capacity": 4, "tags": []}

    async def cov():
        return [{"location": "LOR-3", "star": "LOR", "open": [{"designation": "E1"}], "completed": [], "life": None},
                {"location": "LOR-5", "star": "LOR", "open": [], "completed": [{"designation": "E2"}], "life": None}]
    e.civ_coverage = cov
    client.portal.call(db.kv_set, "devices", devs + [at3])
    msg = client.portal.call(e.order_outpost, "beacon", "LOR", "joe")
    assert "already works" not in msg and "no spare FTL beacon" in msg     # LOR-5 still needs one
    page = client.get("/systems", headers=H).text
    row = page[page.index('href="/systems/LOR"'):].split("</tr>")[0]
    assert 'data-kind="beacon" data-label="FTL beacon" data-working="1" checked' in row and "each civilization needs its own" in row
    client.portal.call(db.kv_set, "devices", devs + [at3, loose, vessel])
    msg = client.portal.call(e.order_outpost, "beacon", "LOR", "joe")
    assert "activating BC7" in msg and "1 of 2 civilizations still need one (LOR-5)" in msg
    job = next(j for j in client.portal.call(e.jobs) if j["title"].startswith("beacon to the civilization at LOR-5"))
    assert [s["desc"] for s in job["steps"]][-2:] == ["CV7: travel LOR-1 → LOR-5", "deploy beacon BC7 at LOR-5"]
    loose.update(location="LOR-5")
    client.portal.call(db.kv_set, "devices", devs + [at3, loose, vessel])
    client.portal.call(e.ward_orders_pass)
    assert "LOR" not in client.portal.call(db.kv_get, "beacon_requests")
    assert "every civilization in LOR" in client.portal.call(e.order_outpost, "beacon", "LOR", "joe")


def test_resumed_recall_does_not_wait_on_a_cleared_survey_controller(client):
    """Seen live 2026-10-11: Surveyors stalled in recall, was resumed, and sat in watch for hours — its controller was
    aboard with the directive cleared, so it never reported no_targets."""
    e = eng(client)
    devs = [dev("V", "cargo_vessel", "SOL-6-L4", features=["surge"], stow_capacity=20),
            dev("SC", "ami_survey_controller", None, status="stowed", stowed_in_device_code="V"),
            dev("D1", "survey_drone", None, status="stowed", stowed_in_device_code="V")]
    assert fl.watch_done({"role": "explore", "id": "f"}, {}, devs, "2026-10-11T00:00:00+00:00")[0]
    m = {"status": "stalled", "phase": "recall", "idx": 0, "targets": ["SOL"], "log": [], "opts": {}, "departed": True}
    _fleet(e, client, devs, role="explore", wants={"ami_survey_controller": 1, "cargo_vessel": 1, "survey_drone": 1}, mission=m)
    client.post("/fleets/f/control", data={"action": "resume"}, headers=HX)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["phase"] != "watch" and m["status"] in ("running", "done")


def test_a_wait_for_an_arrival_ends_when_the_device_is_already_there(client):
    """Seen live 2026-10-11: Surveyors' assemble waited half an hour for its controller to land at SOLARES-BELT-1,
    where it had landed before the job began."""
    e = eng(client)
    client.portal.call(client.app.state.db.kv_set, "devices", [dev("SC", "ami_survey_controller", "SOL-BELT-1")])
    w = fl._wait_arrive("SC", "SOL-BELT-1")
    job = client.portal.call(e.create_job, "fleets", "F: assemble", None, [w], {"devices": ["SC"]}, True)
    assert client.portal.call(e._get, job["id"])["status"] == "done"


def test_member_aboard_another_fleets_vessel_in_flight_is_left_out_not_fatal():
    """Seen live 2026-10-11: a Surveyors drone rode off in Surveyor 2's vessel; assemble and recall kept failing
    'Cannot deploy while container is in transit'."""
    fleet = {"id": "f", "role": "explore", "home": "SOL", "wants": {}}
    devs = [dev("V", "cargo_vessel", "SOL-4-L4", features=["surge"], stow_capacity=20),
            dev("D1", "survey_drone", "SOL-4-L4", features=["stow"]),
            dev("D2", "survey_drone", None, status="stowed", stowed_in_device_code="H", features=["stow"]),
            dev("H", "heaven_vessel", None, status="travelling", tags=["fleet:other"],
                travel={"destination": "NOSOXA-OORT", "arrives_at": "2099-01-01T00:00:00+00:00"})]
    steps, problems = fl.assemble_steps(fleet, devs)
    assert not any("deploy out of H" in s["desc"] for s in steps) and any("D2 is aboard H" in p for p in problems)
    assert any(s["desc"] == "stow D1 in V" for s in steps)


def test_survey_crew_skips_a_surveyed_target_and_stays_aboard_at_home(client):
    e = eng(client)
    client.portal.call(client.app.state.db.kv_set, "ami_surveyed", {"LERNA": "2026-10-11T00:00:00+00:00"})
    devs = [dev("V", "cargo_vessel", "LERNA-4-L4", features=["surge"], stow_capacity=20),
            dev("D1", "survey_drone", None, status="stowed", stowed_in_device_code="V")]
    fleet = {"id": "f", "name": "F", "role": "explore", "home": "SOL", "station": True, "wants": {}}
    m = {"status": "running", "phase": "travel", "idx": 0, "targets": ["LERNA"], "log": [], "opts": {}}
    steps, _ = client.portal.call(e.fleet_phase_steps, fleet, m, "deploy", devs)
    assert steps == [] and "already surveyed" in m["log"][-1]["text"]
    steps, _ = client.portal.call(e.fleet_phase_steps, fleet, m, "work", devs)
    assert steps == []
    devs[0]["location"] = "SOL-4-L4"
    steps, _ = client.portal.call(e.fleet_phase_steps, fleet, m, "unload", devs)
    assert not any(s["desc"].startswith("deploy D1") for s in steps)


def test_no_automated_long_cruise_for_a_drone(client):
    """Seen live 2026-10-11: a survey drone at an Oort cloud was sent on a ~320 min cruise to the inner system."""
    from rsweb.automations import step, chain_step
    e = eng(client)
    client.portal.call(client.app.state.db.kv_set, "devices", [dev("D1", "survey_drone", "SOL-OORT")])
    st = step("D1 → SOL-3", "/devices/D1", {"command": "travel", "destination": "SOL-3"})
    job = client.portal.call(e.create_job, "reopen_sites", "send D1", None, [st], {"devices": ["D1"]}, True)
    s0 = client.portal.call(e._get, job["id"])["steps"][0]
    assert s0["status"] in ("skipped", "failed") and "would cruise" in s0["error"]
    assert chain_step("D1", "travel", "SOL-3")["allow_far"]     # one you ask for yourself still goes


def test_manual_long_cruise_asks_first(client):
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices") + [dev("D9", "survey_drone", "SOL-OORT", available_commands=["travel"])]
    client.portal.call(db.kv_set, "devices", devs)
    r = client.post("/devices/D9/command", data={"command": "travel", "f.destination": "SOL-3"}, headers=HX)
    assert "would cruise" in r.text and "Send anyway" in r.text and 'name="confirm_far"' in r.text
    r = client.post("/devices/D9/command", data={"command": "travel", "f.destination": "SOL-3", "confirm_far": "1"}, headers=HX)
    assert "would cruise" not in r.text
    r = client.post("/devices/D9/command", data={"command": "travel", "f.destination": "SOL-OORT"}, headers=HX)
    assert "would cruise" not in r.text


def test_manual_long_cruise_doesnt_ask_for_a_surge_capable_device(client):
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices") + [dev("V9", "cargo_vessel", "SOL-OORT", features=["surge", "stow"],
                                                            available_commands=["travel"])]
    client.portal.call(db.kv_set, "devices", devs)
    r = client.post("/devices/V9/command", data={"command": "travel", "f.destination": "SOL-3"}, headers=HX)
    assert "would cruise" not in r.text


def test_shops_from_a_system_scan_are_offered_as_trades(client):
    """Seen live 2026-10-11: Bill's Skunkworks at NOSOXA-OORT was in the system scan but not in Fleets' trade list."""
    import json
    from rsweb.db import now_iso
    db = client.app.state.db
    scan = {"shops": [{"controller_code": "3BF0ED09", "location": "NOSOXA-OORT", "owner_name": "Bill", "shop_name": "The Skunkworks",
                       "trades": [{"trade_code": "TRD-023B34", "name": "Service Bot Upgrade", "current_stock": 5,
                                   "criteria": {"devices": {"maintenance_drone": 1}}, "rewards": {"devices": {"service_bot": 1}}}]}]}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("NOSOXA", json.dumps(scan), now_iso()))
    e = eng(client)
    client.portal.call(e.save_fleets, [{"id": "t", "name": "T", "role": "trade", "home": "SOL", "wants": {}}])
    page = client.get("/fleets/details?all=1", headers=H).text
    assert "The Skunkworks @ NOSOXA-OORT — Service Bot Upgrade: pay 1× maintenance_drone" in page


def test_trade_paid_in_devices_gets_them_delivered(client):
    e = eng(client)
    db = client.app.state.db
    spare = dev("MD1", "maintenance_drone", "SOL-BELT-1", tags=["spare"])
    client.portal.call(db.kv_set, "devices", [spare])
    trade = {"controller": "3BF0ED09", "trade_code": "TRD-023B34", "name": "Service Bot Upgrade", "star": "SOL",
             "location": "SOL-OORT", "price": {}, "rewards": {}, "devices": {"maintenance_drone": 1}}
    m = {"status": "running", "phase": "wait", "idx": 0, "targets": ["SOL"], "log": [], "opts": {}, "trade": trade}
    client.portal.call(e.save_fleets, [{"id": "t", "name": "T", "role": "trade", "home": "SOL", "wants": {}, "mission": m}])
    client.portal.call(e.contract_supply_pass, True)
    job = next(j for j in client.portal.call(e.jobs) if "send MD1" in j["title"])
    tags = job["steps"][0]["body"]["configuration"]["add_tags"]
    assert "at:sol-oort" in tags and any(t.startswith("contract:trade:") for t in tags)
    assert client.portal.call(e._deal_devices_short, m, [spare]) == "1× maintenance drone"
    assert client.portal.call(e._deal_devices_short, m, [{**spare, "location": "SOL-OORT"}]) == ""


def test_approved_trade_paid_in_devices_prints_them_when_no_spare(client):
    """Live 2026-11-02: Patch's Crystal Synthesis Lab (10 compute cores at DELTA-OBJ-2) was approved but never bought:
    the only spares were 29,000 ly away and a shop trade had no way to authorize prints. The approval now is that OK."""
    import json
    from rsweb import logistics as lg
    from rsweb.db import now_iso
    e = eng(client)
    db = client.app.state.db
    scan = {"shops": [{"controller_code": "AF933769", "location": "SOL-OORT", "owner_name": "Patch", "shop_name": "Crystal Lab",
                       "trades": [{"trade_code": "TRD-255C6B", "name": "Crystal Synthesis Lab", "current_stock": 3,
                                   "criteria": {"devices": {"compute_core": 2}},
                                   "rewards": {"devices": {"crystal_synthesis_lab": 1}}}]}]}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("SOL", json.dumps(scan), now_iso()))
    client.portal.call(db.kv_set, lg.KV_TRADES, {"trades": {"AF933769:TRD-255C6B": now_iso()}})
    client.portal.call(db.kv_set, "inventory", [{"location": "SOL-BELT-1", "items": [{"resource_type": "carbon", "quantity": 900}]}])
    client.portal.call(db.kv_set, "blueprints", [{"device_type": "compute_core", "resources": {"carbon": 40}, "print_time": 600}])
    client.portal.call(db.kv_set, "devices", [dev("AF9", "autofactory", "SOL-BELT-1", available_commands=["enqueue_print"])])
    client.portal.call(e.contract_supply_pass, True)
    pj = [j for j in client.portal.call(e.jobs) if j["rule"] == "contracts" and "print" in j["title"]]
    assert len(pj) == 1 and pj[0]["device"] == "AF9"
    body = pj[0]["steps"][0]["body"]
    assert body["command"] == "enqueue_print" and body["device_type"] == "compute_core" and body["quantity"] == 2
    assert "contract:trade:af933769:trd-255c" in body["tags"]
    sup = client.portal.call(db.kv_get, "contract_supply")["trade:AF933769:TRD-255C6B"]
    assert sup["print_ok"] == {"compute_core": 2}
    from rsweb.contractsupply import status_note
    assert status_note(sup) == "0/2 compute core there, 2 printing"


def test_bills_trail_can_be_picked_up_at_sol(client):
    """Bill always passes through SOL: with nothing to follow (or on request) the trail starts there."""
    from rsweb import trail as tl
    db = client.app.state.db
    client.portal.call(db.kv_set, tl.KV, {"target_name": "Bill", "target_code": tl.BILL_CODE, "beacons": {}, "audit": {}})
    assert "restart from SOL" in client.get("/trail", headers=H).text
    r = client.post("/trail/follow", data={"action": "start"}, headers=HX)
    assert "first stop SOL" in r.text
    fo = client.portal.call(db.kv_get, tl.KV)["follow"]
    assert fo["star"] == "SOL" and fo["active"] and fo["sol_tried"]
    s = client.portal.call(db.kv_get, tl.KV)                  # restart from SOL clears the old trail first
    s.update(beacons={"B1": {"location": "LERNA-OORT"}}, audit={"B1": [{"star": "LERNA"}]}, last_beacon="B1")
    client.portal.call(db.kv_set, tl.KV, s)
    assert "first stop SOL" in client.post("/trail/follow", data={"action": "sol"}, headers=HX).text
    s = client.portal.call(db.kv_get, tl.KV)
    assert s["beacons"] == {} and s["audit"] == {} and "last_beacon" not in s and s["follow"]["star"] == "SOL"
    page = client.get("/trail", headers=H).text                # the follow and departures redraw live
    assert 'hx-get="/trail/live"' in page and "sse:state" in page
    live = client.get("/trail/live", headers=HX).text
    assert "Follow to the end" in live and "Departures" in live and "SOL" in live


def test_shops_stay_listed_until_you_remove_them(client):
    import json
    from rsweb import shop
    db = client.app.state.db

    def scan(star, at, shops=None):
        data = {"planets": []} if shops is None else {"shops": [{"controller_code": c, "location": f"{star}-OORT",
                                                                  "shop_name": c, "trades": []} for c in shops]}
        client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                           (star, json.dumps(data), at))
    scan("LERNA", "2026-10-10T00:00:00+00:00", ["SK1"])
    scan("ABOTEIN", "2026-10-11T00:00:00+00:00", ["SK1", "SK2"])
    known = client.portal.call(shop.known_traders, db)
    assert known["SK1"]["location"] == "ABOTEIN-OORT" and "SK2" in known       # the newest sighting wins
    client.portal.call(shop.mark_gone, db, "SK2", "ABOTEIN-OORT", "2026-10-11T12:00:00+00:00")
    assert "SK2" in client.portal.call(shop.known_traders, db)                  # only Bill closes on his own
    scan("ABOTEIN", "2026-10-12T00:00:00+00:00")                                # a re-read without shops proves nothing
    scan("ABOTEIN", "2026-10-13T00:00:00+00:00", [])                            # nor does `shops: []` (live 2026-10-20)
    client.portal.call(db.kv_set, "traders_cache", {})                         # nor a directory without them
    assert {"SK1", "SK2"} <= set(client.portal.call(shop.known_traders, db))
    assert "Remove" in client.get("/shop", headers=H).text   # listed without trades
    client.post("/shop/forget", data={"controller": "SK2"}, headers=HX)
    known = client.portal.call(shop.known_traders, db)
    assert "SK2" not in known and "SK1" in known                                # removed by hand
    scan("ABOTEIN", "2099-01-01T00:00:00+00:00", ["SK2"])                       # until it's seen again
    assert "SK2" in client.portal.call(shop.known_traders, db)


def test_trader_refresh_says_what_it_found(client):
    r = client.post("/fleets/traders", headers=HX).text                          # the mock has no directory: an error
    assert "replicants" in r and ("no traders" in r or "lists no traders" in r) and "HX-Refresh" not in r
    page = client.get("/shop", headers=H).text
    assert "Directory read" in page and "0 traders listed" in page and 'hx-target="next .tr-r"' in page


def test_directory_shops_show_on_the_shop_page(client):
    """Live 2026-10-20: the directory listed 5 shops (Bill's without a location) and the Shop page showed none."""
    from rsweb import shop
    from rsweb.api import ApiError
    db = client.app.state.db
    client.portal.call(db.kv_set, shop.KNOWN_KV, {"3BF0ED09": {"controller_code": "3BF0ED09", "location": "NOSOXA-OORT",
                                                              "owner_name": "Bill", "seen_at": "2026-10-11T00:00:00+00:00"}})
    listed = [{"controller_code": "3BF0ED09", "is_local": False, "location": None, "owner_name": "Bill",
               "owner_replicant_code": "A8F48B26", "shop_name": "The Skunkworks", "star": None, "total_stock": 6,
               "trade_count": 2},
              {"controller_code": "17E8A0EE", "is_local": False, "location": "MAZARAR-OORT", "owner_name": "Dash",
               "owner_replicant_code": "340E4CA3", "shop_name": "Rock Droppers", "star": "MAZARAR", "total_stock": 20,
               "trade_count": 2}]

    class Api:
        async def get(self, path):
            if path.endswith("/traders"):
                return {"traders": listed}
            raise ApiError(403, "not here")
    assert client.portal.call(shop.refresh_directory, db, Api(), ["R1"]) == (2, None)
    known = client.portal.call(shop.known_traders, db)
    assert known["3BF0ED09"]["location"] == "NOSOXA-OORT"                       # no location given: the last one stays
    page = client.get("/shop", headers=H).text
    assert "The Skunkworks" in page and "Rock Droppers" in page and "MAZARAR-OORT" in page
    assert "2 trades, 20 in stock" in page


def test_a_shops_bobnet_post_moves_it(client):
    from rsweb import shop
    db, e = client.app.state.db, eng(client)
    client.portal.call(db.kv_set, "traders_cache", {"RD1": {
        "controller_code": "RD1", "location": "ROSALIATE-OORT", "shop_name": "Rock Droppers", "owner_name": "Dash",
        "owner_replicant_code": "DA5H0001", "read_at": "2026-10-20T04:40:00+00:00", "trades": [{"name": "charge"}]}})
    post = {"replicant_code": "DA5H0001", "replicant_name": "Dash", "current_star": "MAZARAR", "channel": "#trade",
            "message": "Rock Droppers: Rock Droppers is open for shoppers! Trade propulsors for vector charges. "
                       "10 propulsors per charge. Find me in the Oort."}
    assert "open at MAZARAR-OORT" in client.portal.call(e.shop_post, post)
    t = client.portal.call(shop.known_traders, db)["RD1"]
    assert t["location"] == "MAZARAR-OORT" and t["star"] == "MAZARAR" and t["trades"] == [{"name": "charge"}]
    assert client.portal.call(e.shop_post, {**post, "message": "o7"}) is None
    new = {**post, "replicant_code": "NEW00001", "replicant_name": "Ann", "current_star": "LERNA",
           "message": "Ann's Bazaar is open for shoppers!"}
    client.portal.call(e.shop_post, new)                                          # a shop not known yet is listed
    known = client.portal.call(shop.known_traders, db)
    assert known["post:NEW00001"]["location"] == "LERNA" and known["post:NEW00001"]["shop_name"] == "Ann's Bazaar"
    client.post("/shop/forget", data={"controller": "post:NEW00001"}, headers=HX)
    assert "post:NEW00001" not in client.portal.call(shop.known_traders, db)
    client.portal.call(e.shop_post, new)                                          # posted again: back
    cache = client.portal.call(db.kv_get, "traders_cache")
    cache["AN1"] = {"controller_code": "AN1", "location": "LERNA-OORT", "owner_replicant_code": "NEW00001",
                    "read_at": "2099-01-01T00:00:00+00:00", "trades": []}
    client.portal.call(db.kv_set, "traders_cache", cache)
    known = client.portal.call(shop.known_traders, db)                            # its controller seen: placeholder done
    assert "AN1" in known and "post:NEW00001" not in known
    cache["X1"] = {"controller_code": "X1", "location": "SOL-OORT", "read_at": "2099-01-01T00:00:00+00:00", "trades": []}
    client.portal.call(db.kv_set, "traders_cache", cache)                         # a shop with no owner code known
    client.portal.call(e.shop_post, {**new, "replicant_code": None, "replicant_name": "Zed",
                                     "message": "Zed Mart is open for shoppers!"})
    assert "post:zed" in client.portal.call(shop.known_traders, db)               # doesn't sweep a post without one


def test_trader_refresh_keeps_shops_out_of_reach(client):
    from rsweb import shop
    db = client.app.state.db

    class Api:
        async def get(self, path):
            return {"traders": [{"controller_code": "NEW", "location": "X-OORT"}]} if path.endswith("/traders") \
                else {"trades": []}
    client.portal.call(db.kv_set, "traders_cache", {"OLD": {"controller_code": "OLD", "location": "Y-OORT",
                                                            "read_at": "2026-10-01T00:00:00+00:00", "trades": []}})
    assert client.portal.call(shop.refresh_directory, db, Api(), ["R1"]) == (1, None)
    assert {"OLD", "NEW"} <= set(client.portal.call(shop.known_traders, db))


def test_gather_doesnt_fetch_spares_beyond_the_supply_range():
    """Seen live 2026-10-11: Surveyors' cargo vessel was sent from SOLARES across ~500 ly to FALQUORYX for one spare drone."""
    stars = {"SOL": {"position": {"x": 0, "y": 0, "z": 0}}, "FAR": {"position": {"x": 500, "y": 0, "z": 0}},
             "NEAR": {"position": {"x": 5, "y": 0, "z": 0}}}
    fleet = {"id": "f", "role": "explore", "home": "SOL", "station": True, "wants": {"survey_drone": 2, "cargo_vessel": 1}}
    devs = [dev("V", "cargo_vessel", "SOL-4-L4", features=["surge"], stow_capacity=20),
            dev("D1", "survey_drone", None, status="stowed", stowed_in_device_code="V"),
            dev("S1", "survey_drone", "FAR-BELT-1", tags=["spare"])]
    assert fl.gather_plan(fleet, devs, stars, set(), 100)["recruit"] == []
    devs.append(dev("S2", "survey_drone", "NEAR-BELT-1", tags=["spare"]))
    assert [d["device_code"] for d in fl.gather_plan(fleet, devs, stars, set(), 100)["recruit"]] == ["S2"]


def test_launch_anyway_still_boards_members_standing_by(client):
    e = eng(client)
    devs = [dev("C", "surge_carrier", "SOL-OORT", features=["surge"], attach_capacity=9),
            dev("M1", "mining_drone", None, attached_to_device_code="C"), dev("M2", "mining_drone", "SOL-OORT")]
    m = {"status": "running", "phase": "gather", "idx": 0, "targets": ["ABOTEIN"], "log": [], "opts": {"partial": True}}
    _fleet(e, client, devs, mission=m, wants={"mining_drone": 3, "surge_carrier": 1})
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert not m.get("departed") and m["phase"] == "assemble"


def test_a_carried_device_hasnt_arrived_while_its_carrier_travels():
    """Seen live 2026-10-11: 9E13498F counted as arrived in SOLARES mid-surge; the detach was refused for 3 h."""
    from rsweb import loadouts as lo
    car = dev("C", "surge_carrier", "SOLARES-4-L4", status="travelling",
              travel={"destination": "SOLARES-4-L4", "arrives_at": "2099-01-01T00:00:00+00:00"})
    af = dev("AF", "autofactory", "SOLARES-4-L4", attached_to_device_code="C")
    assert lo.in_transit(af, {"C": car, "AF": af})
    car.update(status="idle", travel=None)
    assert not lo.in_transit(af, {"C": car, "AF": af})


def test_trips_log_their_expected_arrival():
    from datetime import timedelta
    from rsweb import automations as au
    t = au._now() + timedelta(hours=4, minutes=12, seconds=30)
    assert "UTC (in 4 h 12 min)" in au.eta_text(t)


def test_a_refusal_while_the_carrier_travels_waits_for_its_eta(client):
    from datetime import timedelta
    from rsweb import automations as au
    e = eng(client)
    eta = (au._now() + timedelta(hours=3)).isoformat(timespec="seconds")
    client.portal.call(client.app.state.db.kv_set, "devices", [
        dev("C", "surge_carrier", "SOL-4-L4", status="travelling", travel={"destination": "SOL-4-L4", "arrives_at": eta})])
    st = au.step("C: detach X", "/devices/C", {"command": "detach", "device": "X"})
    assert client.portal.call(e._moving_eta, st).isoformat(timespec="seconds") == eta


def test_detach_lists_the_carriers_attached_devices():
    from rsweb import commands as cmdspec
    f = cmdspec.COMMANDS["detach"][0]
    devs = [dev("MF", "mobile_fleet", "SOL-4-L4"), dev("A1", "autofactory", "SOL-4-L4", attached_to_device_code="MF"),
            dev("X1", "mining_drone", "SOL-4-L4")]
    opts = cmdspec.device_options({"devices": devs, "here": "SOL-4-L4"}, f, "MF")
    assert [o["value"] for o in opts] == ["A1"]


def test_stow_attach_and_detach_work_from_either_side(client):
    from rsweb import commands as cmdspec
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices") + [
        dev("CV", "cargo_vessel", "SOL-4-L4", stow_capacity=10, available_commands=["stow", "attach", "detach", "travel"]),
        dev("MF", "mobile_fleet", "SOL-4-L4", available_commands=["attach", "detach"]),
        dev("D7", "survey_drone", "SOL-4-L4", available_commands=["stow", "attach", "detach"]),
        dev("D8", "survey_drone", "SOL-4-L4", attached_to_device_code="MF", available_commands=["detach"])]
    client.portal.call(db.kv_set, "devices", devs)
    sugg = {"devices": devs, "here": "SOL-4-L4"}
    into, cargo = cmdspec.COMMANDS["stow"]
    assert "CV" in [o["value"] for o in cmdspec.device_options(sugg, into, "D7")]
    assert "D7" in [o["value"] for o in cmdspec.device_options(sugg, cargo, "CV")]
    sent = lambda: [(r["path"], r["body"]) for r in client.portal.call(db.fetchall, "SELECT path, body FROM actions ORDER BY id DESC LIMIT 1")]  # noqa: E731
    client.post("/devices/CV/command", data={"command": "stow", "f.cargo": "D7"}, headers=HX)
    assert sent()[0][0] == "/devices/D7" and '"target": "CV"' in sent()[0][1]
    client.post("/devices/D7/command", data={"command": "attach", "f.carrier": "MF"}, headers=HX)
    assert sent()[0][0] == "/devices/MF" and '"device": "D7"' in sent()[0][1]
    client.post("/devices/D8/command", data={"command": "detach"}, headers=HX)
    assert sent()[0][0] == "/devices/MF" and '"device": "D8"' in sent()[0][1]


def test_only_the_side_a_device_fits_is_shown_and_deploy_works_from_the_carrier(client):
    from rsweb import commands as cmdspec
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices") + [
        dev("CV", "cargo_vessel", "SOL-4-L4", stow_capacity=10, available_commands=["stow", "deploy", "travel"]),
        dev("D7", "survey_drone", "SOL-4-L4"), dev("D9", "survey_drone", None, status="stowed", stowed_in_device_code="CV")]
    client.portal.call(db.kv_set, "devices", devs)
    sugg = {"devices": devs, "here": "SOL-4-L4"}
    shown = lambda cmd, me: [f.name for f in cmdspec.COMMANDS[cmd] if cmdspec.field_applies(sugg, f, me)]  # noqa: E731
    assert shown("stow", "D7") == ["target"] and shown("stow", "CV") == ["cargo"]
    assert shown("deploy", "D7") == [] and shown("deploy", "CV") == ["cargo"]
    assert shown("attach", "D7") == ["carrier"] and shown("detach", "D7") == []
    assert [o["value"] for o in cmdspec.device_options(sugg, cmdspec.COMMANDS["deploy"][0], "CV")] == ["D9"]
    client.post("/devices/CV/command", data={"command": "deploy", "f.cargo": "D9"}, headers=HX)
    row = client.portal.call(db.fetchall, "SELECT path, body FROM actions ORDER BY id DESC LIMIT 1")[0]
    assert row["path"] == "/devices/D9" and '"deploy"' in row["body"]


def test_carrier_card_on_an_attach_carrier():
    from rsweb import carrier as cm
    mf = dev("MF", "mobile_fleet", "SOL-4-L4", features=["surge"])
    devs = [mf, dev("A1", "autofactory", "SOL-4-L4", attached_to_device_code="MF", status="attached"),
            dev("D1", "mining_drone", "SOL-4-L4"), dev("AF2", "autofactory", "SOL-4-L4", features=["modular"]),
            dev("V", "cargo_vessel", "SOL-4-L4")]
    assert cm.is_carrier(mf, [])
    rows = {r["code"]: r for r in cm.carrier_rows(mf, [], devs, can_hold=False, can_attach=True)}
    assert rows["A1"]["carried"] and rows["A1"]["mode"] == "attach"
    assert rows["D1"]["can_stow"] and rows["D1"]["mode"] == "attach"
    assert not rows["AF2"]["can_stow"] and "compact" in rows["AF2"]["note"]
    assert "V" not in rows                                         # a vessel isn't cargo
    steps = cm.plan("MF", "SOL-4-L4", list(rows.values()), {"A1"}, {"D1"}, set(), "/devices/MF")
    assert [(s["path"], s["body"]) for s in steps] == [("/devices/MF", {"command": "detach", "device": "A1"}),
                                                       ("/devices/MF", {"command": "attach", "device": "D1"})]


def test_bills_move_post_stops_following_him(client):
    from rsweb import shop, trail as tl
    e = eng(client)
    db = client.app.state.db
    cat = client.portal.call(db.kv_get, "stars") or {}
    cat.setdefault("stars", []).append({"designation": "NOSOXA", "position": {"x": 7, "y": -39, "z": 15}})
    client.portal.call(db.kv_set, "stars", cat)
    from datetime import datetime, timedelta, timezone
    fresh = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(timespec="seconds")
    old_row = {"replicant_code": tl.BILL_CODE, "travel_type": "departure", "logged_at": "2026-10-10T01:00:00+00:00"}
    new_row = {**old_row, "logged_at": fresh}
    client.portal.call(db.kv_set, tl.KV, {"target_name": "Bill", "target_code": tl.BILL_CODE, "scanner": "REP1",
                                          "beacons": {"B1": {"star": "SOL"}}, "audit": {"B1": [old_row, new_row]},
                                          "follow": {"active": True, "replicant": "REP1", "star": "NOSOXA"}})
    client.portal.call(db.kv_set, "traders_cache", {"3BF0ED09": {"location": "NOSOXA-OORT", "owner_name": "Bill",
                                                                 "owner_replicant_code": tl.BILL_CODE, "trades": []}})
    post = {"replicant_code": tl.BILL_CODE, "replicant_name": "Bill", "channel": "#general",
            "message": "Skunkworks is on the move. NOSOXA is in the rear-view mirror. Tell no one."}
    text = client.portal.call(e.bill_moved, post)
    assert "left NOSOXA" in text and "stopped following him" in text   # following him is for the Trail page only
    s = client.portal.call(db.kv_get, tl.KV)
    assert not s["follow"]["active"] and s["moved"]["from"] == "NOSOXA"
    s["follow"] = {}
    client.portal.call(db.kv_set, tl.KV, s)
    assert "following" not in client.portal.call(e.bill_moved, post)   # nothing followed: nothing starts
    assert s["audit"]["B1"] == [] and "B1" in s["beacons"]   # his logs are dropped (leaving the shop he resets to SOL), the beacon kept
    assert "3BF0ED09" not in client.portal.call(shop.known_traders, db)        # closed until seen again
    assert client.portal.call(e.bill_moved, {**post, "message": "o7 all"}) is None
    assert client.portal.call(e.bill_moved, {**post, "replicant_code": "X", "replicant_name": "Ann"}) is None


def test_contracts_page_lists_known_shops_and_trades(client):
    import json
    from rsweb.db import now_iso
    db = client.app.state.db
    scan = {"shops": [{"controller_code": "3BF0ED09", "location": "NOSOXA-OORT", "owner_name": "Bill", "shop_name": "The Skunkworks",
                       "trades": [{"trade_code": "TRD-023B34", "name": "Service Bot Upgrade", "current_stock": 4,
                                   "criteria": {"devices": {"maintenance_drone": 1}}, "rewards": {"devices": {"service_bot": 1}}}]}]}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("NOSOXA", json.dumps(scan), now_iso()))
    page = client.get("/game-events", headers=H).text
    assert "Trades" in page and "The Skunkworks" in page and "Service Bot Upgrade" in page and "NOSOXA-OORT" in page
    assert "The Skunkworks" in client.get("/shop", headers=H).text


def test_a_new_device_types_directives_come_from_the_game_and_are_remembered(client):
    db = client.app.state.db
    world = client.app.state.api.http._transport.app.state.world
    bot = {"device_code": "SB0001", "device_type": "service_bot", "location": "SOL-4-L4", "status": "idle",
           "features": ["ami"], "available_commands": ["set_directive", "clear_directive"],
           "available_directives": ["repair_nearby", "escort"], "replicant_code": "77F75255"}
    world.devices.append(bot)
    devs = client.portal.call(db.kv_get, "devices") + [{k: v for k, v in bot.items() if k != "available_directives"}]
    client.portal.call(db.kv_set, "devices", devs)
    r = client.get("/devices/SB0001/command-form?command=set_directive", headers=HX)
    assert "repair_nearby" in r.text and "escort" in r.text
    assert client.portal.call(db.kv_get, "known_directives")["service_bot"] == ["repair_nearby", "escort"]


def test_relay_networks_links_and_bridges():
    from rsweb import relaynet as rn
    P = lambda x: {"x": x, "y": 0, "z": 0}  # noqa: E731
    pos = {"A": P(0), "B": P(7), "C": P(28), "D": P(37), "E": P(14), "F": P(21), "H": P(80), "FAR": P(500)}
    devs = [dev("R1", "ftl_relay", "A-4-L4", status="relaying"), dev("R2", "ftl_relay", "B-4-L4", status="relaying"),
            dev("R3", "ftl_relay", "C-4-L4", status="relaying"), dev("H1", "system_hub", "D-4-L4", status="active"),
            dev("R4", "ftl_relay", "FAR-4-L4", status="relaying"), dev("R5", "ftl_relay", "H-4-L4", status="inactive")]
    net = rn.networks(devs, pos)
    assert [n["stars"] for n in net["networks"]] == [["A", "B"], ["C", "D"], ["FAR"]]
    assert {(l["a"], l["b"]) for l in net["links"]} == {("A", "B"), ("C", "D")}
    br = rn.bridges(net, pos)
    # A–B and C–D (C–D 9 ly apart: the hub's 15 ly links them) are joined by new relays at E (14) and F (21)
    assert br and (br[0]["a"], br[0]["b"]) == (0, 1) and br[0]["stars"] in (["E", "F"], ["E"]) and br[0]["n"] <= 2
    assert br[0]["long"] == []
    assert not any(1 in (b["a"], b["b"]) and 2 in (b["a"], b["b"]) for b in br)   # FAR is beyond 10 relays


def test_bridges_async_runs_in_a_thread_and_shares_one_search(monkeypatch):
    """Live 2026-10-29: the map's bridge search took ~20 s of CPU on the event loop; pages now run it in a thread, and
    two refreshes at once share one search."""
    import asyncio
    import threading
    from rsweb import relaynet as rn
    P = lambda x: {"x": x, "y": 0, "z": 0}  # noqa: E731
    pos = {"A": P(0), "B": P(7), "C": P(28), "D": P(37), "E": P(14), "F": P(21)}
    devs = [dev("R1", "ftl_relay", "A-4-L4", status="relaying"), dev("R2", "ftl_relay", "B-4-L4", status="relaying"),
            dev("R3", "ftl_relay", "C-4-L4", status="relaying"), dev("R4", "ftl_relay", "D-4-L4", status="relaying")]
    net = rn.networks(devs, pos)
    want = rn._bridges(net, pos, rn.MAX_BRIDGE)
    rn._bridge_memo.clear()
    seen, real = [], rn._bridges

    def spy(*a, **k):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*a, **k)
    monkeypatch.setattr(rn, "_bridges", spy)

    async def two():
        return await asyncio.gather(rn.bridges_async(net, pos), rn.bridges_async(net, pos))
    a, b = asyncio.run(two())
    assert a == b == want and seen == [False]   # one search, off the main thread
    assert asyncio.run(rn.bridges_async(net, pos)) == want and seen == [False]   # then kept


def test_relay_station_bridges_wide_gaps():
    from rsweb import relaynet as rn
    P = lambda x: {"x": x, "y": 0, "z": 0}  # noqa: E731
    pos = {"A": P(0), "G": P(9), "B": P(18), "C": P(30), "M": P(34)}   # C and M: nothing between B and them
    devs = [dev("R1", "ftl_relay", "A-4-L4", status="relaying"), dev("R2", "ftl_relay", "B-4-L4", status="relaying"),
            dev("S1", rn.STATION, "C-4-L4", status="relaying")]
    net = rn.networks(devs, pos)
    assert net["nodes"]["C"]["range"] == 10.0 and net["long_hop"] == 10.0
    # 9 ly hops: no relay chain reaches; one station at G reaches both
    assert not any({b["a"], b["b"]} == {net["of"]["A"], net["of"]["B"]} for b in rn.bridges(net, pos))
    of = net["of"]
    br = {frozenset((b["a"], b["b"])): b for b in rn.bridges(net, pos, long=True)}
    ab = br[frozenset((of["A"], of["B"]))]
    assert ab["stars"] == ["G"] and ab["long"] == ["G"] and ab["n"] == 1
    # B–C is 12 ly and M lies 16 ly from B: nothing joins them
    assert frozenset((of["B"], of["C"])) not in br
    # a station's own range from its blueprint wins over the default
    net2 = rn.networks(devs, pos, {rn.STATION: {"device_type": rn.STATION, "relay_range_ly": 12}})
    assert net2["nodes"]["C"]["range"] == 12.0 and net2["long_hop"] == 12.0


def test_relays_page_and_route(client):
    db = client.app.state.db
    cat = client.portal.call(db.kv_get, "stars") or {"stars": []}
    cat["stars"] += [{"designation": d, "position": {"x": x, "y": 0, "z": 0}} for d, x in
                     (("RA", 1000), ("RB", 1007), ("RE", 1014), ("RF", 1021), ("RC", 1028))]
    client.portal.call(db.kv_set, "stars", cat)
    devs = client.portal.call(db.kv_get, "devices") + [
        dev("Q1", "ftl_relay", "RA-4-L4", status="relaying"), dev("Q2", "ftl_relay", "RC-4-L4", status="relaying")]
    client.portal.call(db.kv_set, "devices", devs)
    page = client.get("/map/relays", headers=H).text
    assert "Relay network" in page and "Add route" in page
    data = client.get("/api/map.json?part=overlay", headers=H).json()
    rl = data["relay_net"]
    assert {n["star"] for n in rl["nodes"]} >= {"RA", "RC"}
    assert not any(n["active"] for n in rl["nodes"] if n["star"] in ("RA", "RC"))   # no replicant there: inactive
    assert any(b["stars"] and {b["from"], b["to"]} == {"RA", "RC"} for b in rl["suggested"])
    assert "no replicant" in page
    reps = client.portal.call(db.kv_get, "replicants") or {}
    reps["RQ"] = {"location": "RA-4-L4"}
    client.portal.call(db.kv_set, "replicants", reps)
    client.portal.call(db.kv_set, "relay_requests", {"RE": {"star": "RE"}})
    rl = client.get("/api/map.json?part=overlay", headers=H).json()["relay_net"]
    assert next(n for n in rl["nodes"] if n["star"] == "RA")["active"]
    assert not next(n for n in rl["nodes"] if n["star"] == "RC")["active"]
    assert "RE" in rl["planned"]
    assert 'id="opt-relaynet" checked' not in client.get("/map", headers=H).text


def test_deliveries_outside_an_active_network_ride_a_replicant_vessel():
    from rsweb import loadouts as lo, relaynet as rn
    pos = {"A": {"x": 0, "y": 0, "z": 0}, "B": {"x": 5, "y": 0, "z": 0}, "Z": {"x": 50, "y": 0, "z": 0}}
    devs = [dev("R1", "ftl_relay", "A-4-L4", status="relaying")]
    net = rn.networks(devs, pos)
    assert rn.coverage(net, pos, set())["commandable"] == set() and not net["networks"][0]["active"]   # no replicant: inactive
    cov = rn.coverage(net, pos, {"A"})
    # a relay's range only links relays: it commands its own system alone (owner, 2026-10-18)
    assert cov["commandable"] == {"A"} and net["networks"][0]["active"]
    devs.append(dev("R2", "ftl_relay", "B-4-L4", status="relaying"))
    net = rn.networks(devs, pos)
    assert rn.coverage(net, pos, {"A"})["commandable"] == {"A", "B"}   # B linked by its own relay
    from test_core import _lo_world
    cfg, devices, bps, inv, stars = _lo_world()
    p_open = lo.plan(cfg, devices, bps, inv, stars, {"HV": "R1"}, set(), [], {})
    p_shut = lo.plan(cfg, devices, bps, inv, stars, {"HV": "R1"}, set(), [], {}, commandable=set())
    carried = lambda p: {c for dl in p["deliveries"] for c in dl["devices"]}  # noqa: E731
    assert all(dl["carrier"] == "HV" for dl in p_shut["deliveries"])   # only the replicant's vessel may go
    assert carried(p_shut) <= carried(p_open)
    # a pick-up in a system outside the network needs the replicant's vessel too, even bound for a covered one
    # (live 2026-10-20: a surge platform with no replicant flew into SOL for a gas separator and was stranded there)
    p_pick = lo.plan(cfg, devices, bps, inv, stars, {"HV": "R1"}, set(), [], {}, commandable={"BBB"})
    assert p_pick["deliveries"] and all(dl["carrier"] == "HV" for dl in p_pick["deliveries"])


def test_surge_capable_members_fly_to_a_new_home_on_their_own():
    """Owner 2026-10-13: surge-capable devices don't hold up a relocation (they fly straight to the new home after
    their current task), unless the fleet needs them as a carrier."""
    f = {"id": "f", "home": "A", "station": True, "wants": {"mining_drone": 1, "surge_carrier": 2, "cargo_freighter": 1}}
    devs = [dev("C1", "surge_carrier", "A-OORT", features=["surge"], attach_capacity=4),
            dev("C2", "surge_carrier", "FAR-OORT", features=["surge"], attach_capacity=4),   # spare carrier elsewhere
            dev("M1", "mining_drone", "A-BELT-1"),                                         # needs a seat
            dev("F1", "cargo_freighter", "FAR-3", features=["surge", "transport"], status="mining")]
    solo = fl.solo_flyers(f, devs)
    assert solo == {"C2", "F1"}                           # C1 is the seat M1 needs
    assert not fl.readiness_anywhere(f, devs, prefer="A")["ready"]
    assert fl.readiness_anywhere(f, devs, prefer="A", free=solo)["ready"]
    devs[2]["attached_to_device_code"] = "C2"            # M1 already rides C2: C2 is needed, C1 is free
    assert fl.solo_flyers(f, devs) == {"C1", "F1"}


def test_solo_flyers_leave_after_their_current_task(client):
    eng = client.app.state.worker.automations
    _reach_everywhere(eng)
    fleet = {"id": "f", "name": "Miner 1", "home": "B", "station": True}
    m = {"relocate": True, "targets": ["B"], "solo": ["F1", "F2"], "log": []}
    devs = [dev("F1", "cargo_freighter", "A-3", features=["surge"], status="collecting"),
            dev("F2", "cargo_freighter", "A-4", features=["surge"])]
    assert client.portal.call(eng.solo_pass, fleet, m, devs, {})
    assert m["solo_sent"] == ["F2"]                      # F1 is still collecting: it goes once that's done
    job = [j for j in client.portal.call(eng.jobs) if j.get("device") == "F2"][-1]
    assert job["steps"][0]["body"]["command"] == "travel" and job["steps"][0]["body"]["destination"].startswith("B")


def test_bill_leaving_his_shop_resets_to_sol():
    """Owner 2026-10-13: when Bill leaves his trade beacon he can't be followed — he resets to SOL."""
    from rsweb import trail as tl
    s = tl.normalize({"target_name": "Bill", "target_code": tl.BILL_CODE, "beacons": {"B": {"star": "NOSOXA"}},
                      "audit": {"B": [{"replicant_code": tl.BILL_CODE, "travel_type": "departure", "location": "NOSOXA-OORT",
                                       "logged_at": "2026-10-13T10:00:00+00:00", "vector": "1,0,0"}]},
                      "shop_stars": ["NOSOXA"]})
    pos = {"NOSOXA": {"x": 0, "y": 0, "z": 0}, "EAST": {"x": 5, "y": 0, "z": 0}, "SOL": {"x": -50, "y": 0, "z": 0}}
    assert tl.next_hop(s, "NOSOXA", pos, [])["go"] == "SOL"
    s["shop_stars"] = []                               # not his shop: an ordinary departure is followed
    assert tl.next_hop(s, "NOSOXA", pos, [])["go"] == "EAST"



def test_a_relay_dropped_off_at_its_point_is_activated():
    """Owner 2026-10-15: after dropping off a requested relay, switch it on."""
    from rsweb import loadouts as lo
    relay = {"device_code": "RL9", "device_type": "ftl_relay", "location": "ABOTEIN-1-L4", "status": "stowed", "tags": ["to:ABOTEIN"]}
    steps = lo.arrived_steps("RL9", relay, {"RL9": "CV1"})
    assert steps[0]["body"]["command"] == "deploy" and steps[-1]["body"] == {"command": "activate"}
    belt = dict(relay, location="ABOTEIN-BELT-1")   # not at an L4/L5 point: placement takes it there, then switches it on
    assert all(s["body"].get("command") != "activate" for s in lo.arrived_steps("RL9", belt, {"RL9": "CV1"}))
    assert lo.relay_ready_at(belt, "ABOTEIN-2-L5") and not lo.relay_ready_at(dict(belt, tags=["spare"]), "ABOTEIN-2-L5")


def test_a_delivered_relay_is_activated_before_its_carrier_leaves():
    """Live 2026-10-15: F6A3A357 was dropped at KAMUYIS and left off: out of everyone's reach, it can't be commanded."""
    from rsweb import loadouts as lo
    by = {"CV1": {"device_code": "CV1", "device_type": "cargo_vessel", "location": "SOL-1-L4", "features": ["cruise", "surge"]},
          "RL9": {"device_code": "RL9", "device_type": "ftl_relay", "location": "SOL-1-L4", "status": "inactive", "tags": []}}
    dl = {"carrier": "CV1", "carrier_loc": "SOL-1-L4", "to": "KAMUYIS", "devices": ["RL9"], "mode": "stow"}
    cmds = [(s["path"], (s["body"] or {}).get("command")) for s in lo.delivery_steps(dl, by, {}, True)]
    i = cmds.index(("/devices/RL9", "deploy"))
    assert cmds[i + 1] == ("/devices/RL9", "activate") and ("/devices/CV1", "travel") in cmds[i + 1:]


def test_civ_beacon_prints_never_go_to_a_vessel():
    """Owner 2026-10-15: printing beacons for a civilization still landed on replicant vessels (they take print orders)."""
    from rsweb import traffic as tr
    hv = {"device_code": "HV1", "device_type": "heaven_vessel", "location": "LOR-OORT", "status": "idle",
          "features": ["cruise", "stow"], "stow_capacity": 4, "available_commands": ["enqueue_print", "travel"]}
    af = {"device_code": "AF1", "device_type": "autofactory", "location": "LOR-1", "status": "idle",
          "features": [], "available_commands": ["enqueue_print"]}
    reps = {"R1": {"hosted_device_code": "HV1", "location": "LOR-OORT"}}
    p = tr.placement("LOR-3", [hv, af], reps, {}, set(), use_replicant_vessel=False)
    assert p["kind"] == "factory" and p["factory"] == "AF1"
    assert tr.placement("LOR-3", [hv], reps, {}, set(), use_replicant_vessel=False)["kind"] == "none"


def test_civ_beacon_pass_never_prints_on_the_vessel_of_a_replicant_at_the_body():
    """Owner 2026-10-16: heaven vessels still got civ beacon prints. A replicant sitting at the event body took the
    `print` branch (its replicant print lands in the vessel's queue); only the manual Place beacon may do that."""
    from rsweb import traffic as tr
    hv = {"device_code": "HV1", "device_type": "heaven_vessel", "location": "LOR-3", "status": "idle",
          "features": ["cruise", "stow"], "stow_capacity": 4, "available_commands": ["enqueue_print", "travel"]}
    af = {"device_code": "AF1", "device_type": "autofactory", "location": "LOR-1", "status": "idle",
          "features": [], "available_commands": ["enqueue_print"]}
    reps = {"R1": {"hosted_device_code": "HV1", "location": "LOR-3"}}
    assert tr.placement("LOR-3", [hv, af], reps, {}, set(), use_replicant_vessel=False, vessel_print=False)["factory"] == "AF1"
    assert tr.placement("LOR-3", [hv], reps, {}, set(), use_replicant_vessel=False, vessel_print=False)["kind"] == "none"
    assert tr.placement("LOR-3", [hv], reps, {}, set())["kind"] == "print"      # manual: still allowed


def test_carrier_card_fetches_far_devices_instead_of_a_long_cruise():
    """Owner 2026-10-20: a stow that would send a device on a very long cruise uses the carrier to pick it up."""
    from rsweb import carrier as cm
    hv = dev("HV", "heaven_vessel", "SOL-BELT-1", features=["surge"], stow_capacity=10)
    devs = [hv, dev("N1", "survey_drone", "SOL-3", features=["cruise", "stow"]),          # near: flies in
            dev("F1", "survey_drone", "SOL-OORT", features=["cruise", "stow"]),           # ~2000 AU out: fetched
            dev("B1", "ftl_beacon", "SOL-4", features=["stow"])]                         # can't travel: fetched
    rows = cm.carrier_rows(hv, [], devs)
    steps = cm.plan("HV", "SOL-BELT-1", rows, set(), {"N1", "F1", "B1"}, set(), "/devices/HV",
                    radii={"SOL-3": 1.5, "SOL-4": 5.2, "SOL-BELT-1": 2.8}, max_cruise_au=30)
    descs = [s["desc"] for s in steps]
    assert "N1 → SOL-BELT-1 (to be picked up)" in descs and not any(d.startswith("F1 →") for d in descs)
    moves = [d for d in descs if d.startswith("vessel → ")]
    assert moves == ["vessel → SOL-4 (pick-up)", "vessel → SOL-OORT (pick-up)", "vessel → SOL-BELT-1 (return)"]


def test_survey_fleet_collects_every_member_before_moving(client):
    """Owner 2026-10-21: a survey fleet moves only once all its members are together; one in another system is
    collected first (the relocation's gather phase fetches it), whatever its loadout still lacks."""
    e = eng(client)
    _reach_everywhere(e)
    devs = [dev("C", "surge_carrier", "SOL-OORT", features=["surge"], attach_capacity=9),
            dev("M1", "survey_drone", "SOL-BELT-1"), dev("M2", "survey_drone", "LERNA-BELT-1")]
    _fleet(e, client, devs, role="explore", wants={"survey_drone": 3, "surge_carrier": 1})   # one drone short
    f = client.portal.call(e.fleets)[0]
    f["home"] = "ABOTEIN"
    how = client.portal.call(e.start_relocation, f, "SOL", "ABOTEIN", devs)
    assert "relocation mission" in how and f["home"] == "ABOTEIN" and f["mission"]["from"] == "SOL"
    r = fl.together(f, devs, prefer="SOL")
    assert not r["ready"] and r["elsewhere"] == {"survey_drone": ["M2"]}       # the travel gate waits for M2
    steps, _ = client.portal.call(e.fleet_phase_steps, f, f["mission"], "gather", devs)
    assert steps[0]["desc"] == "C → LERNA (pick up 1)"                        # C fetches M2 from LERNA
    devs[2]["location"] = "SOL-BELT-1"
    assert fl.together(f, devs, prefer="SOL")["ready"]                        # all together: it leaves, one short


def test_later_leg_boards_stragglers_before_traveling(client):
    """Live 2026-10-21: a survey fleet left AINELRAMU for PHEVENIA without its survey controller (withdrawn by the
    recall, never boarded): every leg now boards anyone not aboard first."""
    e = eng(client)
    _reach_everywhere(e)
    devs = [dev("C", "surge_carrier", "AAA-OORT", features=["surge"], attach_capacity=9),
            dev("SC", "survey_controller", "AAA-3"),
            dev("D", "survey_drone", None, attached_to_device_code="C")]
    client.portal.call(client.app.state.db.kv_set, "devices", devs)
    m = {"status": "running", "phase": "recall", "idx": 0, "targets": ["AAA", "BBB"], "departed": True, "log": [],
         "job": None, "started_at": "2026-10-20T00:00:00+00:00"}
    client.portal.call(e.save_fleets, [{"id": "f", "name": "F", "role": "explore", "home": "HOME", "wants": {},
                                        "mission": m}])
    client.portal.call(e.run_fleets)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["phase"] == "board" and m["board_next"] == "travel" and m["idx"] == 1
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == m["job"])
    assert any((s.get("body") or {}).get("device") == "SC" or "SC" in s["path"] for s in job["steps"])
    assert fl.next_phase("explore", m) == "travel" and m["idx"] == 1          # then the same leg, to BBB


def test_a_crew_left_behind_travels_again_instead_of_stalling(client):
    """Live 2026-10-21: Surveyor 2's vessel sat in XANTETHUS with the whole crew aboard while the mission, bound for
    HYRDALEL, stalled in work ('the survey controller is in XANTETHUS') at every resume — no new travel order."""
    e = eng(client)
    devs = [dev("V", "heaven_vessel", "LERNA-4", features=["surge"], stow_capacity=10),
            dev("SC", "ami_survey_controller", None, status="stowed", stowed_in_device_code="V"),
            dev("D1", "survey_drone", None, status="stowed", stowed_in_device_code="V")]
    assert [c["device_code"] for c in fl.left_behind({"id": "f"}, devs, "SOL")] == ["V"]
    assert not fl.left_behind({"id": "f"}, devs, "LERNA")
    m = {"status": "stalled", "phase": "work", "idx": 1, "targets": ["LERNA", "SOL"], "log": [], "opts": {},
         "departed": True}
    _fleet(e, client, devs, role="explore", wants={"ami_survey_controller": 1, "heaven_vessel": 1, "survey_drone": 1},
           mission=m)
    client.post("/fleets/f/control", data={"action": "resume"}, headers=HX)
    m = client.portal.call(e.fleets)[0]["mission"]
    assert m["phase"] == "travel" and m["status"] == "running" and "travelling again" in m["log"][-2]["text"]
    job = client.portal.call(e._get, m["job"])
    assert any((s.get("body") or {}).get("command") == "travel" and s["path"] == "/devices/V" for s in job["steps"])
    # a crew that still doesn't get there stalls with the reason, not on the controller
    m2 = {"status": "running", "idx": 1, "targets": ["LERNA", "SOL"], "log": [], "retravel": {"1": 2}}
    steps, problems = client.portal.call(e.fleet_phase_steps, client.portal.call(e.fleets)[0], m2, "work", devs)
    assert not steps and m2.get("stall") and "still not in SOL" in problems[0]


def test_release_lists_only_controlled_devices():
    from rsweb import commands as cmdspec
    devs = [{"device_code": "AMI", "device_type": "ami_controller", "features": ["ami"], "location": "SOL-4-L4"},
            {"device_code": "M1", "device_type": "mining_drone", "location": "SOL-4-L4", "controller_device_code": "AMI"},
            {"device_code": "M2", "device_type": "mining_drone", "location": "SOL-4-L4", "controller_device_code": "X"},
            {"device_code": "M3", "device_type": "mining_drone", "location": "SOL-4-L4"}]
    f = cmdspec.COMMANDS["release"][0]
    assert [o["value"] for o in cmdspec.device_options({"devices": devs, "here": "SOL-4-L4"}, f, "AMI")] == ["M1"]


def test_lost_relay_print_is_sourced_again(client):
    """Live 2026-10-21/22: relay orders on two autofactories with 10-slot queues never got printed and all expired."""
    e = eng(client)
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") not in ("ftl_relay", "autofactory")]
    full = {"device_code": "FX3", "device_type": "autofactory", "location": "SOL-1", "queue_size": 2,
            "print_queue": [{"device_type": "mining_drone"}, {"device_type": "mining_drone"}]}
    open_f = {"device_code": "FX4", "device_type": "autofactory", "location": "SOL-2", "queue_size": 2, "print_queue": []}
    spare = {"device_code": "RL9", "device_type": "ftl_relay", "location": "SOL-BELT-1", "status": "inactive",
             "tags": ["spare", "stock"]}
    old = "2026-10-21T02:57:13+00:00"
    orders = {s: {"at": old, "how": "print", "factory": "FX3"} for s in ("ABOTEIN", "LERNA", "OXETH", "NENQ")}
    client.portal.call(db.kv_set, "devices", devs + [full, open_f, spare])
    client.portal.call(db.kv_set, "relay_requests", orders)
    client.portal.call(e.ward_orders_pass)
    orders = client.portal.call(db.kv_get, "relay_requests")
    assert len(orders) == 4                                   # none dropped, though older than 3 days
    assert sum(o["how"] == "send" for o in orders.values()) == 1   # the spare goes first
    printed = [o for o in orders.values() if o.get("factory")]
    assert len(printed) == 2 and {o["factory"] for o in printed} == {"FX4"}   # only the free slots, never the full queue
    waiting = [o for o in orders.values() if o["how"] == "print" and not o.get("factory")]
    assert len(waiting) == 1 and "free print slot" in waiting[0]["note"]
    assert all(o["at"] > old for o in orders.values() if o["how"] == "send" or o.get("factory"))
    # a fresh print isn't sourced twice while its queue catches up
    client.portal.call(e.ward_orders_pass)
    again = client.portal.call(db.kv_get, "relay_requests")
    assert [o.get("factory") for o in again.values()] == [o.get("factory") for o in orders.values()]
    assert sum("print a FTL relay on FX4" in j["title"] for j in client.portal.call(e.jobs)) == 2


def test_fleet_details_index_and_cards_load_on_their_own(client):
    e = eng(client)
    client.portal.call(client.app.state.db.kv_set, "devices", [dev("M1", "mining_drone", "SOL-BELT-1", tags=["fleet:f"])])
    client.portal.call(e.save_fleets, [{"id": "f", "name": "Alpha", "role": "mining", "home": "SOL", "wants": {}},
                                       {"id": "g", "name": "Beta", "role": "mining", "home": "SOL", "wants": {}}])
    page = client.get("/fleets/details", headers=H).text          # index, and each card loads as it scrolls in
    assert 'href="/fleets/details?fleet=g"' in page and 'hx-get="/fleets/details/card/f"' in page and "M1" not in page
    assert "M1" in client.get("/fleets/details/card/f", headers=H).text
    one = client.get("/fleets/details?fleet=f", headers=H).text  # one fleet alone, the other not even as a placeholder
    assert "M1" in one and 'id="fleet-g"' not in one and 'href="/fleets/details?fleet=g"' in one
    assert "no fleet" in client.get("/fleets/details/card/zz", headers=H).text.lower()


def test_systems_checkboxes_save_in_background(client):
    db = client.app.state.db
    devs = [d for d in client.portal.call(db.kv_get, "devices") if d.get("device_type") != "ftl_relay"]
    client.portal.call(db.kv_set, "devices", devs + [
        {"device_code": "RL1", "device_type": "ftl_relay", "location": "SOL-BELT-1", "status": "stowed", "tags": ["spare"]}])
    page = client.get("/systems", headers=H).text
    assert 'id="op-filters"' in page and 'data-relay="0"' in page
    assert 'data-civ="' in page
    r = client.post("/systems/ABOTEIN/ward", data={"action": "add", "kind": "relay", "bg": "1"}, headers=HX)
    assert "HX-Refresh" not in r.headers and r.json()["on"] is True and "RL1" in r.json()["msg"]
    r = client.post("/systems/ABOTEIN/ward", data={"action": "remove", "kind": "relay", "bg": "1"}, headers=HX)
    assert r.json() == {"msg": r.json()["msg"], "on": False} and "order canceled" in r.json()["msg"]


def test_server_unavailable_step_is_retried_not_skipped(client):
    """Snapshot 2026-10-31: a trip answered "Service Unavailable" was skipped and the job failed waiting for a carrier
    that never left. The same step is sent again a little later."""
    from rsweb import automations as au
    e = eng(client)
    calls = []

    async def fake_send(method, path, body, label):
        calls.append((body or {}).get("command"))
        if len(calls) == 1:
            return False, None, "Service Unavailable"
        return True, {}, None
    e.send = fake_send
    job = client.portal.call(e.create_job, "logistics", "trip", "V1",
                             [au.step("V1 → FAR", "/devices/V1", {"command": "travel", "destination": "FAR"})], {}, True)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["steps"][0]["status"] == "retrying" and j["status"] == "waiting"
    j["steps"][0]["retry_at"] = au._now().isoformat()
    client.portal.call(e.save_jobs, [x if x["id"] != j["id"] else j for x in client.portal.call(e.jobs)])
    client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert calls == ["travel", "travel"] and j["steps"][0]["status"] == "done"


def test_persistent_500_cools_the_device_down(client):
    """Live 2026-12-02: four propulsors wedged in the game answered 500 to every command and the chase pass made new jobs
    for them every 3 min. A 500 is retried like a 503; still failing after every try, the device gets no automated job
    for an hour."""
    from rsweb import automations as au
    e = eng(client)
    calls = []

    async def fake_send(method, path, body, label):
        calls.append(path)
        return False, None, "Internal server error"
    e.send = fake_send
    steps = [au.step("P1: switch off", "/devices/P1", {"command": "deactivate"}, critical=True)]
    job = client.portal.call(e.create_job, "rock_chaser", "trip", "P1", steps, {})
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["steps"][0]["status"] == "retrying", (j["steps"][0], calls)
    for _ in range(au.SERVER_TRIES):
        jobs = client.portal.call(e.jobs)
        for x in jobs:
            for st in x["steps"]:
                if st.get("retry_at"):
                    st["retry_at"] = au._now().isoformat()
        client.portal.call(e.save_jobs, jobs)
        client.portal.call(e.tick)
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["status"] == "failed" and len(calls) == au.SERVER_TRIES
    again = [au.step("P1: switch off", "/devices/P1", {"command": "deactivate"}, critical=True)]
    assert client.portal.call(e.create_job, "rock_chaser", "trip again", "P1", again, {}) is None
    other = [au.step("P2: switch off", "/devices/P2", {"command": "deactivate"}, critical=True)]
    assert client.portal.call(e.create_job, "rock_chaser", "other", "P2", other, {}) is not None


def test_ferry_freighter_is_no_stray():
    devs = [{"device_code": "C1", "device_type": "ami_transport_controller", "location": "HOME-6-L4", "tags": ["fleet:m"],
             "ami_directive": {"name": "ferry", "config": {"collect": "HOME-BELT-1", "deliver": "HUB-BELT-1"}}},
            {"device_code": "F1", "device_type": "cargo_freighter", "location": "HUB-BELT-1", "status": "idle",
             "controller_device_code": "C1", "tags": ["fleet:m"]},
            {"device_code": "F2", "device_type": "cargo_freighter", "location": "ELSE-BELT-1", "status": "idle",
             "tags": ["fleet:m"]}]
    f = {"id": "m", "home": "HOME", "station": True}
    out = fl.strays([f], devs, set())
    assert [s["code"] for s in out] == ["F2"]


def test_a_survey_controller_in_another_system_is_fetched_not_stalled_on(client):
    """1.420.0 (owner 2026-11-14): Surveyor 8 stalled 8 times at SEMAYA in work, its controller at SOLARES. A fleet
    carrier now fetches it (gather) and the fleet comes back; one beyond the supply range, or twice over, still stalls."""
    e = eng(client)
    devs = [dev("V", "heaven_vessel", "LERNA-4", features=["surge"], stow_capacity=10),
            dev("SC", "ami_survey_controller", "SOL-4-L4"),
            dev("D1", "survey_drone", "LERNA-4")]
    m = {"status": "running", "phase": "work", "idx": 0, "targets": ["LERNA"], "log": [], "opts": {}, "departed": True}
    _fleet(e, client, devs, role="explore", wants={"ami_survey_controller": 1, "heaven_vessel": 1, "survey_drone": 1},
           mission=m)
    f = client.portal.call(e.fleets)[0]
    steps, problems = client.portal.call(e.fleet_phase_steps, f, m, "work", devs)
    assert not steps and not problems and not m.get("stall") and m["phase"] == "assemble"
    assert "V fetches it" in m["log"][-1]["text"] and fl.next_phase("explore", m) == "gather"
    steps, _ = client.portal.call(e.fleet_phase_steps, f, m, "gather", devs)
    assert any(s["path"] == "/devices/V" and (s.get("body") or {}).get("command") == "travel" for s in steps)
    m["fetch_ctrl"] = {"0": 2}
    steps, problems = client.portal.call(e.fleet_phase_steps, f, m, "work", devs)
    assert not steps and m.get("stall") and "is in SOL, not in LERNA" in problems[0]


def test_device_not_found_drops_a_kept_unlisted_device(client):  # noqa: F811
    """Joe 2026-11-30: Chaser_4's lost freighters stayed on the fleet card for 12 h after leaving the game's list."""
    from rsweb import automations as au
    db, e = client.app.state.db, eng(client)
    client.portal.call(db.kv_set, "devices", [
        {"device_code": "DEADBEEF", "device_type": "cargo_freighter", "status": "idle", "location": "SOL-OBJ-1",
         "unlisted": True, "unlisted_since": au._now().isoformat(), "location_stale": True},
        {"device_code": "FEEDBEEF", "device_type": "cargo_freighter", "status": "idle", "location": "SOL-3-L4"}])
    steps = [au.step("DEADBEEF → SOL-3-L4", "/devices/DEADBEEF", {"command": "travel", "destination": "SOL-3-L4"})]
    job = client.portal.call(e.create_job, "rock_chaser", "move", "DEADBEEF", steps, {}, True)
    client.portal.call(e._advance, job["id"])
    codes = [d["device_code"] for d in client.portal.call(db.kv_get, "devices", [])]
    assert codes == ["FEEDBEEF"], codes


def test_a_carry_whose_cargo_went_into_a_print_ends_quietly(client):  # noqa: F811
    """Health check 2026-12-31: devices waiting at FALQUORYX-BELT-1 for a carrier went into prints there, and their
    carries stopped on "Device not found" at the pick-up."""
    from rsweb import automations as au
    db, e, w = client.app.state.db, eng(client), client.app.state.worker
    client.portal.call(w.sync_devices)
    carrier = client.portal.call(db.kv_get, "devices", [])[0]["device_code"]
    steps = [au.step("stow DEADBEEF in carrier", "/devices/DEADBEEF", {"command": "stow", "target": carrier}, critical=True),
             au.step("carrier → SOL-3-L4", f"/devices/{carrier}", {"command": "travel", "destination": "SOL-3-L4"}, critical=True),
             au.step("deploy DEADBEEF", "/devices/DEADBEEF", {"command": "deploy"}, critical=True)]
    job = client.portal.call(e.create_job, "loadouts", "loadouts: carrier carries 1", carrier, steps, {"devices": ["DEADBEEF"]})
    client.portal.call(e._advance, job["id"])
    j = next(x for x in client.portal.call(e.jobs) if x["id"] == job["id"])
    assert j["status"] == "done", j
    assert [s_["status"] for s_ in j["steps"]] == ["skipped"] * 3
    assert not any(n["level"] == "warning" and "DEADBEEF" in n["title"]
                   for n in client.portal.call(db.fetchall, "SELECT level, title FROM notifications"))


def test_a_print_using_a_carried_device_drops_it_from_the_carry(client):  # noqa: F811
    from rsweb import automations as au
    from rsweb.engine_jobs import drop_cargo
    db, e = client.app.state.db, eng(client)
    steps = [au.step("C1 → A-1", "/devices/C1", {"command": "travel", "destination": "A-1"}, critical=True),
             au.step("C1: attach AAAA0001", "/devices/C1", {"command": "attach", "device": "AAAA0001"}, critical=True),
             au.step("stow BBBB0002 in C1", "/devices/BBBB0002", {"command": "stow", "target": "C1"}, critical=True),
             au.step("C1 → B-1", "/devices/C1", {"command": "travel", "destination": "B-1"}, critical=True)]
    job = {"id": "j1", "rule": "loadouts", "status": "waiting", "idx": 0, "steps": steps, "meta": {"devices": ["AAAA0001", "BBBB0002"]}}
    assert drop_cargo(job, {"AAAA0001"}, "used") == ["AAAA0001"]
    assert [s_["status"] for s_ in steps] == ["pending", "skipped", "pending", "pending"]
    assert drop_cargo(job, {"BBBB0002"}, "used") == ["BBBB0002"]
    assert [s_["status"] for s_ in steps] == ["skipped"] * 4 and job["meta"]["devices"] == []
    assert drop_cargo({**job, "rule": "logistics"}, {"C1"}, "used") == []
    # the print.started event does it for saved jobs
    steps2 = [au.step("stow CCCC0003 in C1", "/devices/CCCC0003", {"command": "stow", "target": "C1"}, critical=True)]
    jobs = client.portal.call(e.jobs) + [{"id": "j2", "rule": "loadouts", "title": "t", "status": "waiting", "idx": 0,
                                          "steps": steps2, "meta": {"devices": ["CCCC0003"]}, "created_at": au.now_iso()}]
    client.portal.call(e.save_jobs, jobs)
    client.portal.call(e.on_event, {"event": "print.started", "device_code": "AF", "payload": {
        "device_type": "planetary_surveyor", "component_device_codes": ["CCCC0003"]}})
    j2 = next(x for x in client.portal.call(e.jobs) if x["id"] == "j2")
    assert j2["steps"][0]["status"] == "skipped" and j2["meta"]["devices"] == []


def test_sync_drops_a_still_device_the_game_no_longer_knows(client):  # noqa: F811
    """Joe 2026-11-30: a device that leaves the list standing still is asked about once; a surging one is kept."""
    db, w = client.app.state.db, client.app.state.worker
    client.portal.call(w.sync_devices)
    devs = client.portal.call(db.kv_get, "devices", [])
    client.portal.call(db.kv_set, "devices", devs + [
        {"device_code": "DEADBEEF", "device_type": "cargo_freighter", "status": "idle", "location": "SOL-OBJ-1"},
        {"device_code": "5E5E5E5E", "device_type": "cargo_freighter", "status": "surging", "location": None}])
    client.portal.call(w.sync_devices)
    by = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices", [])}
    assert "DEADBEEF" not in by and by["5E5E5E5E"].get("unlisted")
