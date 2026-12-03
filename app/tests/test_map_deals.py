"""Galaxy map: contracts and approved trades by system (mapdeals, part=deals)."""
from datetime import datetime, timedelta, timezone

from corelib import *  # noqa: F401,F403


def _contract(client, des, loc, i):
    w = client.app.state.worker
    disc = {"category": "resource_trade", "criteria": [{"devices": [], "name": "default", "resources": {"carbon": 100}}],
            "designation": des, "event_type": "atmospheric_harvest", "location": loc, "tier": 1, "title": f"Job {des}"}
    client.portal.call(w.handle_event, {"id": f"55555555555{i:02d}-0", "event": "event.discovered", "category": "event",
                                        "location": loc, "star": loc.split("-")[0], "payload": disc,
                                        "created_at": "2026-12-01T10:00:00+00:00"})


def test_map_deals_states(client):
    from rsweb import mapdeals
    db = client.app.state.db
    _contract(client, "SOL-3-EVT-001", "SOL-3", 1)          # approved, logistics can't serve it
    _contract(client, "SOL-4-EVT-002", "SOL-4", 2)          # approved, a job is on it
    _contract(client, "ALPHA-2-EVT-003", "ALPHA-2", 3)      # not approved
    client.portal.call(db.kv_set, "contract_approvals", {"contract:SOL-3-EVT-001": "x", "contract:SOL-4-EVT-002": "x"})
    later = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
    client.portal.call(db.kv_set, "shops_known", {"C0FFEE01": {
        "controller_code": "C0FFEE01", "location": "ZED-OORT", "shop_name": "Rock Droppers", "seen_at": "2026-11-14T10:00:00+00:00",
        "trades": [{"name": "Lens deal", "trade_code": "t1", "current_stock": 3},
                   {"name": "Held deal", "trade_code": "t2", "current_stock": 3},
                   {"name": "Not mine", "trade_code": "t3", "current_stock": 3}]}})
    client.portal.call(db.kv_set, "trade_approvals", {"trades": {"C0FFEE01:t1": "x", "C0FFEE01:t2": "x"},
                                                      "held": {"C0FFEE01:t2": {"why": "Trade controller is not active", "until": later}}})
    client.portal.call(db.kv_set, "logistics_state", {
        "requests": [{"id": "contract:SOL-3-EVT-001"}, {"id": "contract:SOL-4-EVT-002"}, {"id": "trade:C0FFEE01:t1"}],
        "unmet": [{"req": "contract:SOL-3-EVT-001", "why": "no logistics cargo device free"},
                  {"req": "contract:SOL-4-EVT-002", "why": "a logistics job is on its way to fulfill it"}],
        "runs": [{"req": "return:X", "more": [{"req": "trade:C0FFEE01:t1"}], "label": "a run"}]})
    out = client.portal.call(mapdeals.deals, db, [])
    sol = {x["key"]: x for x in out["SOL"]}
    assert sol["SOL-3-EVT-001"]["state"] == "waiting" and "cargo" in sol["SOL-3-EVT-001"]["why"]
    assert sol["SOL-4-EVT-002"]["state"] == "moving"
    assert out["SOL"][0]["key"] == "SOL-3-EVT-001"            # worst first
    assert out["ALPHA"][0]["state"] == "open"
    zed = {x["key"]: x for x in out["ZED"]}
    assert set(zed) == {"C0FFEE01:t1", "C0FFEE01:t2"}           # only approved trades
    assert zed["C0FFEE01:t1"]["state"] == "moving" and zed["C0FFEE01:t2"]["state"] == "held"
    assert "Rock Droppers" in zed["C0FFEE01:t1"]["label"] and zed["C0FFEE01:t2"]["location"] == "ZED-OORT"
    r = client.get("/api/map.json?part=deals", headers=H)
    assert r.status_code == 200 and set(r.json()) == {"deals"} and "SOL" in r.json()["deals"]


def test_carrier_loads_and_idle_carriers():
    from rsweb import transit
    devs = [{"device_code": "F1", "cargo_capacity": 500, "cargo_used": 500, "cargo": [{"resource_type": "silicates", "quantity": 500}]},
            {"device_code": "H1", "cargo_capacity": 0},
            {"device_code": "R1", "stowed_in_device_code": "H1"}, {"device_code": "R2", "attached_to_device_code": "H1"},
            {"device_code": "P1"},
            {"device_code": "I1", "status": "idle", "location": "SOL-3-L4", "device_type": "cargo_freighter", "features": ["transport"], "tags": ["fleet:lg"]},
            {"device_code": "I2", "status": "idle", "location": "SOL-BELT-1", "device_type": "transport_drone", "features": ["transport"], "tags": ["fleet:lg"]},
            {"device_code": "I3", "status": "idle", "location": "SOL-3-L4", "device_type": "cargo_freighter", "features": ["transport"], "tags": ["fleet:mine"]},
            {"device_code": "I4", "status": "travelling", "location": "SOL-3-L4", "device_type": "cargo_freighter", "features": ["transport"], "tags": ["fleet:lg"]}]
    movers = [{"codes": ["F1"]}, {"codes": ["H1", "R2"]}, {"codes": ["P1"]}]
    transit.carrier_loads(movers, devs)
    assert movers[0]["load"] == {"used": 500, "cap": 500, "cargo": {"silicates": 500}, "riders": 0}
    assert movers[1]["load"]["riders"] == 1                  # R2 flies in the group itself; R1 rides in the hold
    assert "load" not in movers[2]
    assert transit.idle_carriers(devs, {"lg"}) == {"SOL": {"cargo_freighter": 1, "transport_drone": 1}}


def test_star_actions_survey_and_mining_overrides(client):
    eng = client.app.state.worker.automations
    items = [{"id": "s1", "name": "Surveyor", "role": "explore", "home": "SOL", "auto_scout": True, "wants": {}},
             {"id": "s2", "name": "Busy", "role": "explore", "home": "SOL", "wants": {},
              "mission": {"status": "running", "idx": 0, "targets": ["ALPHA", "BETA"], "log": []}},
             {"id": "m1", "name": "Miner", "role": "mining", "home": "SOL", "auto_relocate": True, "station": True, "wants": {}}]
    client.portal.call(eng.save_fleets, items)
    page = client.get("/map/actions?star=SOL", headers=H).text
    assert "survey next" in page and "connect with relays" in page
    star = next(s for s in client.portal.call(client.app.state.db.kv_get, "stars", {})["stars"] if s["designation"] != "SOL")["designation"]
    r = client.post("/map/actions", data={"action": "survey", "star": star, "fleet": "s1"}, headers=HX).text
    assert "next run" in r
    r = client.post("/map/actions", data={"action": "survey", "star": star, "fleet": "s2"}, headers=HX).text
    assert "after the system" in r
    r = client.post("/map/actions", data={"action": "mine_next", "star": star, "fleet": "m1"}, headers=HX).text
    assert "runs dry" in r
    f = {x["id"]: x for x in client.portal.call(eng.fleets)}
    assert f["s1"]["scout_pick"] == [star] and f["s2"]["mission"]["targets"] == ["ALPHA", star, "BETA"]
    assert f["m1"]["pick_home"] == star
    nxt, _ = client.portal.call(eng.scout_next, f["s1"], list(f.values()), [])
    assert nxt == star and "scout_pick" not in f["s1"]
    assert "not in the star catalog" in client.post("/map/actions", data={"action": "relays", "star": "NOPE", "fleet": ""}, headers=HX).text


def test_automated_job_finished_notice_is_born_read(client):
    eng = client.app.state.worker.automations
    db = client.app.state.db
    from rsweb.automations import step
    client.portal.call(eng.create_job, "loadouts", "auto thing", None, [step("look", "/devices", None, method="GET")], {}, True)
    client.portal.call(eng.create_job, "chain", "my chain", None, [step("look", "/devices", None, method="GET")], {"by": "joe"}, True)
    rows = {r["title"]: r["read"] for r in client.portal.call(db.fetchall, "SELECT title, read FROM notifications WHERE title LIKE '%finished:%'")}
    assert rows.get("Automation: finished: auto thing") == 1 and rows.get("Automation: finished: my chain") == 0


def test_event_echo_messages_raise_no_notice():
    from rsweb import notify
    assert notify.notification_for({"event": "message.new", "payload": {"title": "Event completed: Ice World Thaw"}}) is None
    assert notify.notification_for({"event": "message.new", "payload": {"title": "Hello from Bill"}}) is not None


def test_game_fault_stop_notice_is_born_read(client):
    eng = client.app.state.worker.automations
    db = client.app.state.db
    client.portal.call(eng.log, "loadouts", "stopped: x — y failed: Internal server error", "alert", True)
    client.portal.call(eng.log, "loadouts", "stopped: z — y failed: Device is not deployed", "alert", True)
    rows = {r["title"]: r["read"] for r in client.portal.call(db.fetchall, "SELECT title, read FROM notifications WHERE title LIKE '%stopped:%'")}
    assert rows["Automation: stopped: x — y failed: Internal server error"] == 1
    assert rows["Automation: stopped: z — y failed: Device is not deployed"] == 0
