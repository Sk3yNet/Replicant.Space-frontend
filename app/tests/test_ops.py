"""Traffic & civilization contact, asteroid defense, maintenance and the trade shop — against the mock game."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from rsweb import defence as dfn, traffic as tr, upkeep as up
from rsweb.config import Settings
from rsweb.main import create_app
from rsweb.mock import create_mock

H = {"X-Auth-Request-Email": "joe@example.com"}
HX = {**H, "HX-Request": "true"}
REP = "77F75255"


@pytest.fixture()
def client(tmp_path):
    mock = create_mock()
    s = Settings(api_token="dev", api_base="http://mock/v1", db_path=str(tmp_path / "app.sqlite"),
                 allowed_emails=["joe@example.com"], disable_background=True, virtual_queue=False)
    app = create_app(s, transport=httpx.ASGITransport(app=mock))
    with TestClient(app) as c:
        w = app.state.worker

        async def sync():
            await w.sync_account(); await w.sync_devices(); await w.sync_inventory(); await w.sync_blueprints()
        c.portal.call(sync)
        yield c


def world(c):
    return c.app.state.api.http._transport.app.state.world


def eng(c):
    return c.app.state.worker.automations


def iso(dt):
    return dt.isoformat(timespec="seconds")


def add(c, **d):
    d.setdefault("replicant_code", REP)
    d.setdefault("operational_capacity", 100.0)
    world(c).devices.append(d)
    c.portal.call(c.app.state.worker.sync_devices)


# --- traffic ------------------------------------------------------------------------------------------------
def test_beacon_audit_baseline_then_visitor_alert(client):
    add(client, device_code="BCN00002", device_type="ftl_beacon", location="SOL-KUIPER", status="monitoring",
        features=["stow", "audit", "comms"], available_commands=["deploy", "stow"])
    now = datetime.now(timezone.utc)
    w = world(client)
    w.audit["BCN00002"] = [{"id": 1, "device_code": "2AC61210", "device_type": "mining_drone", "replicant_code": REP,
                            "travel_type": "arrival", "location": "SOL-BELT-1", "logged_at": iso(now - timedelta(hours=2)), "vector": None}]
    out = client.portal.call(eng(client).sync_traffic)
    assert out["beacons"] == 1 and out["new"] == 0 and not out["alerts"]      # first read = baseline
    w.profiles["F00D0001"] = {"name": "Riker", "replicant_code": "F00D0001", "is_npc": False}
    w.audit["BCN00002"].append({"id": 2, "device_code": "AAAA0001", "device_type": "surge_plate", "replicant_code": "F00D0001",
                                "travel_type": "arrival", "location": "SOL-5-L4", "logged_at": iso(now), "vector": "-0.3,0.1,-0.9"})
    out = client.portal.call(eng(client).sync_traffic)
    assert out["alerts"] == ["Visitor in SOL: Riker — 1× surge plate arrived"]
    assert "Visitor in SOL: Riker" in client.get("/notifications", headers=H).text
    out = client.portal.call(eng(client).sync_traffic)                         # nothing new, no repeat
    assert out["new"] == 0 and not out["alerts"]
    page = client.get("/traffic?others=1", headers=H).text
    assert "Riker" in page and "AAAA0001" in page and "2AC61210" not in page


def test_visitor_alert_respects_repeat_window_and_npcs():
    state = {}
    b = {"device_code": "B1", "location": "SOL-KUIPER"}
    tr.merge(state, b, [])
    new = tr.merge(state, b, [{"id": 5, "replicant_code": "NPC1", "travel_type": "arrival", "device_type": "x", "location": "SOL-3"}])
    assert tr.visitors(new, {"ME"}, include_npcs=False, profiles={"NPC1": {"is_npc": True}}) == {}
    assert list(tr.visitors(new, {"ME"}, include_npcs=True, profiles={})) == [("NPC1", "SOL")]


# --- civilization contact ---------------------------------------------------------------------------------
def test_civ_coverage_needs_beacon_at_the_event_body(client):
    w = client.app.state.worker
    client.portal.call(w.handle_event, {"id": "e1", "event": "event.discovered", "created_at": iso(datetime.now(timezone.utc)),
                                        "payload": {"designation": "EV-1", "location": "SOL-3", "title": "Help the locals", "tier": 1}})
    client.portal.call(w.handle_event, {"id": "e2", "event": "event.completed", "created_at": iso(datetime.now(timezone.utc)),
                                        "payload": {"designation": "EV-1", "location": "SOL-3", "tier": 1}})
    add(client, device_code="BCN00002", device_type="ftl_beacon", location="SOL-KUIPER", status="monitoring",
        features=["stow", "audit"], available_commands=["deploy"])
    cov = client.portal.call(eng(client).civ_coverage)
    row = next(r for r in cov if r["location"] == "SOL-3")
    assert row["needs_beacon"] and row["system_beacons"][0]["code"] == "BCN00002"   # Kuiper beacon doesn't count
    page = client.get("/traffic", headers=H).text
    assert "needs a beacon" in page and "Place beacon" in page
    # the replicant's vessel (at SOL-BELT-1) carries beacon FB000001: placing it flies the vessel there and deploys it
    r = client.post("/traffic/beacon", data={"location": "SOL-3"}, headers=HX)
    assert "fly heaven vessel" in r.text and "deploy beacon FB000001" in r.text
    job = next(j for j in client.portal.call(eng(client).jobs) if j["rule"] == "civ_beacons")
    assert job["steps"][0]["body"] == {"command": "travel", "destination": "SOL-3"}
    assert job["steps"][1]["body"] == {"command": "deploy"} and job["steps"][1]["path"] == "/devices/FB000001"


def test_beacon_placement_kinds():
    reps = {"R1": {"hosted_device_code": "V1", "location": "X-3", "name": "Bob"}}
    vessel = {"device_code": "V1", "device_type": "heaven_vessel", "location": "X-3", "features": ["cruise", "print"]}
    beacon = {"device_code": "B1", "device_type": "ftl_beacon", "location": "X-3", "status": "stowed", "stowed_in_device_code": "V1"}
    assert tr.placement("X-3", [vessel, beacon], reps, {})["kind"] == "deploy"
    assert tr.placement("X-3", [vessel], reps, {})["kind"] == "print"
    steps = tr.placement_steps(tr.placement("X-3", [vessel], reps, {}), "X-3")
    assert steps[0]["path"] == "/replicants/R1/print" and steps[0]["body"] == {"device_type": "ftl_beacon"}
    assert tr.placement("Y-2", [vessel], reps, {})["kind"] == "none"


def test_printed_beacon_is_deployed_where_it_was_wanted(client):
    e = eng(client)
    client.portal.call(e.db.kv_set, "beacon_wanted", {"SOL-BELT-1": iso(datetime.now(timezone.utc))})
    client.portal.call(e.civ_on_event, {"event": "print.completed", "device_code": "HOSTX", "location": "SOL-BELT-1",
                                        "payload": {"device_type": "ftl_beacon", "new_device_code": "NEWB0001"}})
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "civ_beacons")
    assert job["steps"][0]["path"] == "/devices/NEWB0001" and job["steps"][0]["body"] == {"command": "deploy"}


# --- asteroid defense ---------------------------------------------------------------------------------------
def test_asteroid_estimate_send_and_print(client):
    now = datetime.now(timezone.utc)
    w = world(client)
    w.objects["SOL-OBJ-3"] = {"designation": "SOL-OBJ-3", "object_type": "incoming_asteroid", "status": "active",
                              "impact_target": "SOL-3", "impact_eta": iso(now + timedelta(hours=20)), "impact_likelihood": 100.0,
                              "required_strength": 168.0, "active_propulsors": 0, "current_thrust_per_hour": 0.0,
                              "progress_pct": 0.0, "mass_class": "large"}
    add(client, device_code="PP000001", device_type="propulsor_plate", location="SOL-BELT-1", status="idle",
        features=["cruise", "divert", "stow"], available_commands=["travel", "activate", "stow"])
    client.portal.call(client.app.state.db.insert_event, {"id": "o1", "event": "system.object_detected", "created_at": iso(now),
                       "payload": {"object_designation": "SOL-OBJ-3", "impact_target": "SOL-3", "impact_eta": iso(now + timedelta(hours=20)),
                                   "size_class": "large"}})
    e = eng(client)

    async def run(**kw):
        async with e.lock:
            return await e.sync_objects(**kw)
    out = client.portal.call(run)
    assert out["read"] == 1
    rep = client.portal.call(e.defence_report)[0]
    assert rep["needed"] == 3 and rep["thrust_source"].startswith("assumed")
    jobs = [j for j in client.portal.call(e.jobs) if j["rule"] == "asteroid_defence"]
    assert [j["title"] for j in jobs] == ["defense: PP000001 → SOL-OBJ-3"]          # sent; printing is off by default
    assert any("printing is off" in x for x in out["lines"])
    # "Defend now" prints the rest (2), straight to the asteroid, pinned there
    r = client.post("/defence/SOL-OBJ-3/act", headers=HX)
    assert "print 2× propulsor_plate" in r.text
    pj = next(j for j in client.portal.call(e.jobs) if "print" in j["title"])
    body = pj["steps"][0]["body"]
    assert body["oncomplete"] == {"command": "travel", "destination": "SOL-OBJ-3"} and "at:sol-obj-3" in body["tags"]
    assert "~3" in client.get("/defence", headers=H).text


def test_asteroid_assess_uses_game_thrust_and_verdicts():
    now = datetime.now(timezone.utc)
    obj = {"designation": "D-OBJ-1", "impact_eta": iso(now + timedelta(hours=10)), "required_strength": 100, "progress_pct": 50,
           "active_propulsors": 2, "current_thrust_per_hour": 6.0, "impact_likelihood": 60, "status": "active"}
    a = dfn.assess(obj, [], {})
    assert a["thrust_each"] == 3.0 and a["needed"] == 2 and a["verdict"] == "on track"
    assert dfn.assess({**obj, "active_propulsors": 1, "current_thrust_per_hour": 3.0}, [], {})["verdict"] == "short by 1"
    assert dfn.assess({**obj, "impact_likelihood": 0}, [], {})["verdict"] == "diverted"
    assert dfn.assess({**obj, "impact_eta": iso(now - timedelta(minutes=5))}, [], {})["verdict"] == "too late"


# --- maintenance --------------------------------------------------------------------------------------------
def test_maintenance_sets_patrol_and_reports(client):
    add(client, device_code="MD000001", device_type="maintenance_drone", location="SOL-BELT-1", status="idle",
        features=["cruise", "repair", "ami", "stow"], available_commands=["set_directive", "clear_directive", "repair", "travel"])
    rep = up.report(client.portal.call(eng(client).devices))
    sol = next(r for r in rep if r["star"] == "SOL")
    assert sol["verdict"] == "drone not patrolling" and sol["damaged"][0]["code"] == "2AC61213"
    r = client.post("/maintenance/run", data={"star": "SOL"}, headers=HX)
    assert "MD000001 at SOL-BELT-1 set to patrol" in r.text
    assert world(client).devices[-1]["ami_directive"]["name"] == "patrol"
    client.portal.call(client.app.state.worker.sync_devices)
    sol = next(r for r in up.report(client.portal.call(eng(client).devices)) if r["star"] == "SOL")
    assert sol["verdict"] == "covered"
    page = client.get("/maintenance", headers=H).text
    assert "its patrolling drone repairs it" in page and "patrolling" in page   # docs: repair is refused while patrolling
    r = client.post("/maintenance/repair", data={"target": "2AC61213", "drone": "MD000001"}, headers=HX)
    assert "result ok" in r.text


def test_maintenance_skips_fleet_and_bound_drones():
    d = {"device_code": "M1", "device_type": "maintenance_drone", "location": "A-1", "status": "idle", "features": ["ami", "repair"],
         "tags": ["fleet:abc"]}
    assert up.to_patrol([d], set()) == []
    assert [x["device_code"] for x in up.to_patrol([{**d, "tags": []}], set())] == ["M1"]


# --- trade shop ---------------------------------------------------------------------------------------------
def test_shop_configure_add_remove_and_buy(client):
    add(client, device_code="TRD00001", device_type="ami_trade_controller", location="SOL-3-L4", status="idle",
        features=["cruise", "ami", "stow"], available_directives=["trade"],
        available_commands=["set_directive", "clear_directive", "travel"])
    page = client.get("/shop", headers=H).text
    assert "not set up" in page
    r = client.post("/shop/TRD00001/configure", data={"name": "Bob's Bits", "announcement": "Rares at SOL-3-L4"}, headers=HX)
    assert "result ok" in r.text
    page = client.get("/shop", headers=H).text
    assert "Bob&#39;s Bits" in page and "listed via BCN00001" in page        # the mock has a relay in SOL
    # 12 rares at the shop: 2 × 10 can't go in escrow
    r = client.post("/shop/TRD00001/trades", data={"name": "Rares for structural", "stock": "2", "cr_structural": "100", "rw_rares": "10"},
                    headers=HX)
    assert "Not enough to put in escrow" in r.text and "20 rares" in r.text
    r = client.post("/shop/TRD00001/trades", data={"name": "Rares for structural", "stock": "1", "cr_structural": "100", "rw_rares": "10"},
                    headers=HX)
    assert r.headers.get("HX-Refresh") == "true"
    page = client.get("/shop", headers=H).text
    assert "Rares for structural" in page and "100 structural" in page
    code = world(client).trades["TRD00001"][0]["trade_code"]
    client.portal.call(client.app.state.db.kv_set, "traders_cache",
                       {"TRD00001": {"shop_name": "Bob's Bits", "location": "SOL-3-L4", "owner_replicant_code": REP,
                                     "trades": world(client).trades["TRD00001"]}})
    r = client.post("/shop/buy", data={"controller": "TRD00001", "trade_code": code}, headers=HX)
    assert "result ok" in r.text
    world(client).trades["TRD00001"][0]["current_stock"] = 2   # several units: one call each, stop at the first refusal
    r = client.post("/shop/buy", data={"controller": "TRD00001", "trade_code": code, "qty": "3"}, headers=HX)
    assert "Bought 2 of 3" in r.text and world(client).trades["TRD00001"][0]["current_stock"] == 0
    r = client.post(f"/shop/TRD00001/trades/{code}/delete", headers=HX)
    assert r.headers.get("HX-Refresh") == "true" and world(client).trades["TRD00001"] == []


def test_event_discovered_by_survey_gets_a_beacon_printed_then_fetched(client):
    e = eng(client)
    s = client.portal.call(e.settings)
    s["rules"]["civ_beacons"]["enabled"] = True
    client.portal.call(e.save_settings, s)
    w = client.app.state.worker
    client.portal.call(w.handle_event, {"id": "d1", "event": "event.discovered", "created_at": iso(datetime.now(timezone.utc)),
                                        "payload": {"designation": "EV-9", "location": "SOL-3", "title": "First contact", "tier": 1}})
    # the only vessel hosts the replicant (off by default) → print one on SOL's autofactory, tagged civ
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "civ_beacons")
    assert job["steps"][0]["body"] == {"command": "enqueue_print", "device_type": "ftl_beacon", "quantity": 1, "tags": ["civ"]}
    lines = client.portal.call(e.civ_beacon_pass, "SOL-3")
    assert "being printed" in lines[0]
    # the print is out and a cargo vessel is in the system: it picks the beacon up and takes it to SOL-3
    add(client, device_code="CV000001", device_type="cargo_vessel", location="SOL-BELT-1", status="idle",
        features=["surge", "cruise", "attach"], stow_capacity=50, available_commands=["travel"])
    add(client, device_code="NB000001", device_type="ftl_beacon", location="SOL-3-L4", status="monitoring", tags=["civ"],
        features=["stow", "audit"], available_commands=["stow", "deploy"])
    lines = client.portal.call(e.civ_beacon_pass, "SOL-3")
    assert "cargo vessel CV000001 picks up beacon NB000001 at SOL-3-L4" in lines[0]
    job = [j for j in client.portal.call(e.jobs) if j["rule"] == "civ_beacons"][-1]
    assert [st["body"].get("command") or "tags" for st in job["steps"]] == ["travel", "stow", "tags", "travel", "deploy"]
    assert job["steps"][1]["body"] == {"command": "stow", "target": "CV000001"}


def test_placement_prefers_a_carrying_vessel_and_spares_replicant_vessels():
    reps = {"R1": {"hosted_device_code": "HV", "location": "X-5", "name": "Bob"}}
    hv = {"device_code": "HV", "device_type": "heaven_vessel", "location": "X-5", "features": ["cruise", "print"]}
    cv = {"device_code": "CV", "device_type": "cargo_vessel", "location": "X-BELT-1", "features": ["cruise"], "stow_capacity": 50}
    b1 = {"device_code": "B1", "device_type": "ftl_beacon", "status": "stowed", "stowed_in_device_code": "HV", "location": "X-5"}
    b2 = {"device_code": "B2", "device_type": "ftl_beacon", "status": "stowed", "stowed_in_device_code": "CV", "location": "X-BELT-1"}
    p = tr.placement("X-3", [hv, cv, b1, b2], reps, {}, use_replicant_vessel=False)
    assert p["kind"] == "carry" and p["vessel"] == "CV"
    assert tr.placement("X-3", [hv, b1], reps, {}, use_replicant_vessel=False)["kind"] == "none"
    assert tr.placement("X-3", [hv, b1], reps, {}, use_replicant_vessel=True)["vessel"] == "HV"
    # a monitoring beacon at another event body is never taken
    loose = {"device_code": "B3", "device_type": "ftl_beacon", "location": "X-2", "status": "monitoring", "tags": ["spare"]}
    assert tr.placement("X-3", [cv, loose], {}, {}, keep={"X-2"})["kind"] == "none"
    assert tr.placement("X-3", [cv, loose], {}, {})["kind"] == "fetch"


# --- redundant beacons → spare → gathered at the depot -------------------------------------------------------
def test_redundant_beacons():
    rows = [{"location": "X-3", "open": [{"designation": "E"}], "completed": [], "life": None}]
    devs = [{"device_code": "K1", "device_type": "ftl_beacon", "location": "X-KUIPER", "status": "monitoring"},
            {"device_code": "C1", "device_type": "ftl_beacon", "location": "X-3", "status": "monitoring"},
            {"device_code": "Y1", "device_type": "ftl_beacon", "location": "Y-OORT", "status": "monitoring"},
            {"device_code": "Y2", "device_type": "ftl_beacon", "location": "Y-KUIPER", "status": "monitoring"},
            {"device_code": "Y3", "device_type": "ftl_beacon", "location": "Y-5", "status": "monitoring", "tags": ["spare"]},
            {"device_code": "Z1", "device_type": "ftl_beacon", "location": "Z-KUIPER", "status": "monitoring"},
            # printed for a civilization elsewhere, waiting at the factory's belt: they have a destination, never spare
            {"device_code": "W1", "device_type": "ftl_beacon", "location": "W-BELT-1", "status": "monitoring", "tags": ["to:v"]},
            {"device_code": "W2", "device_type": "ftl_beacon", "location": "W-BELT-1", "status": "monitoring", "tags": ["to:u"]},
            {"device_code": "W3", "device_type": "ftl_beacon", "location": "W-BELT-1", "status": "monitoring", "tags": ["at:w-2"]}]
    rs = {r["code"]: r for r in tr.redundant_beacons(devs, rows)}
    red = {c: r["why"] for c, r in rs.items()}
    assert set(red) == {"K1", "Y2"}                      # Kuiper beacon next to a civ beacon; Y's second beacon; Z keeps its only one
    assert "civilization" in red["K1"]


def test_duplicate_beacons_at_one_civ_body():
    """Live 2026-11-01: 15 beacons at ANOAAIEON-3, each pinned at: the body: one stays, the rest are tagged spare."""
    rows = [{"location": "A-3", "open": [{"designation": "E"}], "completed": [], "life": None},
            {"location": "A-5", "open": [], "completed": [{"designation": "F"}], "life": None}]
    b = lambda c, loc, tags, st="monitoring": {"device_code": c, "device_type": "ftl_beacon", "location": loc,
                                               "status": st, "tags": tags}
    devs = [b("A1", "A-3", ["at:a-3"]), b("A2", "A-3", ["at:a-3"]), b("A3", "A-3", ["at:a-3", "to:a"]),
            b("A4", "A-3", ["spare"], "inactive"), b("A5", "A-5", ["at:a-5"]), b("A6", "A-5", []),
            b("A7", "A-3", ["at:a-5"])]   # pinned elsewhere, not there yet: left alone
    rs = {r["code"]: r for r in tr.redundant_beacons(devs, rows)}
    assert set(rs) == {"A2", "A3", "A6"}
    assert "A-3 already has beacon A1" in rs["A2"]["why"]


def test_monitoring_beacon_printed_for_an_order_is_bound():
    """A printed beacon comes out monitoring at the factory's belt: it still counts as on its way, so the order isn't
    printed again every 20 minutes (live 2026-10-25: 15 beacons at ANOAAIEON-3)."""
    from rsweb import ward_orders as wo
    new = {"device_code": "P1", "device_type": "ftl_beacon", "location": "F-BELT-1", "status": "monitoring",
           "tags": ["to:a", "at:a-3"]}
    assert wo.bound_to([new], "A", "ftl_beacon")["device_code"] == "P1"
    pinned = dict(new, tags=["at:a-3"])
    assert wo.bound_to([pinned], "A", "ftl_beacon")["device_code"] == "P1"
    assert wo.bound_to([dict(pinned, location="A-3")], "A", "ftl_beacon") is None   # working at its body
    order = {"how": "print", "factory": "F", "at": "2026-10-25T00:00:00+00:00", "sourced": "2026-10-25T00:00:00+00:00"}
    assert not wo.lost_print([new], "A", order, [], "ftl_beacon")


def test_spares_are_gathered_at_the_depot_and_stay_spare():
    from rsweb import loadouts as lo
    stars = {"DEP": {"position": {"x": 0, "y": 0, "z": 0}}, "OTH": {"position": {"x": 1, "y": 0, "z": 0}}}
    devices = [
        {"device_code": "AF1", "device_type": "autofactory", "location": "DEP-3-L4", "status": "idle",
         "available_commands": ["enqueue_print"], "features": ["print"]},
        {"device_code": "CV1", "device_type": "cargo_vessel", "location": "OTH-5", "status": "idle", "stow_capacity": 50,
         "features": ["surge", "cruise", "attach"], "available_commands": ["travel"]},
        {"device_code": "BK1", "device_type": "ftl_beacon", "location": "OTH-KUIPER", "status": "idle", "tags": ["spare"],
         "features": ["stow", "audit"], "available_commands": ["deploy", "stow", "decommission"]},
        {"device_code": "MD1", "device_type": "mining_drone", "location": "OTH-BELT-1", "status": "idle", "tags": ["spare"],
         "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow", "start_mining"]},
    ]
    cfg = {"phases": [], "systems": {}, "roles": {"DEP": "destination"}}
    assert lo.spare_depot(lo.normalize(cfg), devices) == "DEP"
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {})
    assert p["gathering"] == ["BK1", "MD1"] and p["depot"] == "DEP"
    dl = next(d for d in p["deliveries"] if d["carrier"] == "CV1")
    assert sorted(dl["devices"]) == ["BK1", "MD1"] and dl["mode"] == "stow"
    steps = lo.delivery_steps(dl, p["by_code"], stars, True, p["managed"], gathering=set(p["gathering"]))
    descs = [s["desc"] for s in steps]
    # the beacon can't fly: the vessel goes to it and takes it aboard; the drone flies to the vessel
    i_go = next(i for i, d in enumerate(descs) if "CV1 → OTH-KUIPER" in d)
    assert "stow BK1 in CV1" in descs[i_go + 1]
    assert not any(d.startswith("BK1 → ") for d in descs)
    tags_out = next(s for s in steps if s["path"] == "/devices/BK1" and s["method"] == "PATCH")
    assert tags_out["body"] == {"configuration": {"add_tags": ["to:dep", "gather"]}}           # stays spare on the way
    arrive = [s for s in steps if s["path"] == "/devices/BK1" and s["method"] == "PATCH"][-1]
    assert arrive["body"] == {"configuration": {"remove_tags": ["gather", "to:dep"]}}            # still spare, no home
    # the regular arrival handling keeps it spare too
    st = lo.arrived_steps("BK1", {"device_code": "BK1", "location": "DEP-5", "tags": ["spare", "to:dep", "gather"]}, {})
    assert st[-1]["body"] == {"configuration": {"remove_tags": ["gather", "to:dep"]}}
    assert any("gather 2 idle spare(s) at the depot DEP" in x for x in lo.describe(p))



def test_a_hubs_stock_prints_arent_gathered_at_the_depot():
    """Seen live 2026-10-27: SOLARES printed its propulsor stock again and again as each one was gathered at FALQUORYX."""
    from rsweb import loadouts as lo
    stars = {"DEP": {"position": {"x": 0, "y": 0, "z": 0}}, "OTH": {"position": {"x": 1, "y": 0, "z": 0}}}
    devices = [
        {"device_code": "AF1", "device_type": "autofactory", "location": "DEP-3-L4", "status": "idle",
         "available_commands": ["enqueue_print"], "features": ["print"]},
        {"device_code": "CV1", "device_type": "cargo_vessel", "location": "OTH-5", "status": "idle", "stow_capacity": 50,
         "features": ["surge", "cruise", "attach"], "available_commands": ["travel"]},
        {"device_code": "P1", "device_type": "propulsor", "location": "OTH-BELT-1", "status": "idle", "tags": ["spare", "stock"],
         "features": ["cruise", "stow"], "available_commands": ["travel", "stow"]},
        {"device_code": "P2", "device_type": "propulsor", "location": "OTH-BELT-1", "status": "idle", "tags": ["spare"],
         "features": ["cruise", "stow"], "available_commands": ["travel", "stow"]},
        {"device_code": "MD1", "device_type": "mining_drone", "location": "OTH-BELT-1", "status": "idle", "tags": ["spare", "stock"],
         "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow", "start_mining"]},
    ]
    hub = {"id": "hub", "name": "Hub", "role": "mining", "home": "OTH", "station": True, "stock": {"propulsor": 2}}
    cfg = {"phases": [], "systems": {}, "roles": {"DEP": "destination"}, "fleets": [hub]}
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {})
    assert p["gathering"] == ["MD1", "P2"]   # the hub's own stock print stays; other spares still go to the depot


def test_spares_are_gathered_at_the_nearest_receiving_point():
    """Owner 2026-10-28: each idle spare goes to the nearest receiving fleet's home, not one depot for all."""
    from rsweb import loadouts as lo
    stars = {"A": {"position": {"x": 0, "y": 0, "z": 0}}, "B": {"position": {"x": 500, "y": 0, "z": 0}},
             "NA": {"position": {"x": 5, "y": 0, "z": 0}}, "NB": {"position": {"x": 495, "y": 0, "z": 0}}}

    def drone(code, loc):
        return {"device_code": code, "device_type": "mining_drone", "location": loc, "status": "idle", "tags": ["spare"],
                "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow", "start_mining"]}
    devices = [drone("D1", "NA-BELT-1"), drone("D2", "NB-BELT-1"), drone("D3", "B-BELT-1")]
    fleets = [{"id": "a", "name": "A hub", "role": "mining", "home": "A", "station": True, "materials": "self"},
              {"id": "b", "name": "B hub", "role": "mining", "home": "B", "station": True, "materials": "self"}]
    cfg = {"phases": [], "systems": {}, "fleets": fleets}
    assert lo.gather_points(cfg, devices) == ["A", "B"]
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {})
    assert p["gathering"] == ["D1", "D2"] and p["moves"]["D1"] == "A" and p["moves"]["D2"] == "B"   # D3 is at one already
    assert any("nearest receiving point: D1 → A, D2 → B" in x for x in lo.describe(p))
    cfg["settings"] = {"spare_depot": "a"}   # a chosen depot still takes them all
    assert lo.gather_points(cfg, devices) == ["A"]

def test_redundant_beacon_marked_spare_via_traffic_page(client):
    add(client, device_code="BCN00002", device_type="ftl_beacon", location="SOL-KUIPER", status="monitoring",
        features=["stow", "audit"], available_commands=["deploy", "stow"])
    add(client, device_code="BCN00003", device_type="ftl_beacon", location="SOL-OORT", status="monitoring",
        features=["stow", "audit"], available_commands=["deploy", "stow"])
    assert "Redundant beacons" in client.get("/traffic", headers=H).text
    r = client.post("/traffic/spare-redundant", headers=HX)
    assert "BCN00003 at SOL-OORT marked spare" in r.text
    assert "spare" in next(d for d in world(client).devices if d["device_code"] == "BCN00003")["tags"]


def test_civ_beacon_pass_pins_a_system_beacon_when_no_vessel_is_there(client):
    """Live 2026-10-23: Contracts showed civilizations "in system": their beacons sat at the relay's L4 point and no
    vessel was left in the system, so the pass only said "needs a vessel". Now it pins the beacon to the body."""
    e = eng(client)
    s = client.portal.call(e.settings)
    s["rules"]["civ_beacons"]["enabled"] = True
    client.portal.call(e.save_settings, s)
    add(client, device_code="NB000002", device_type="ftl_beacon", location="SOL-4-L4", status="monitoring",
        features=["stow", "audit"], available_commands=["stow", "deploy"])
    w = client.app.state.worker
    client.portal.call(w.handle_event, {"id": "d2", "event": "event.discovered", "created_at": iso(datetime.now(timezone.utc)),
                                        "payload": {"designation": "EV-8", "location": "SOL-4", "title": "Contact", "tier": 1}})
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "civ_beacons")
    assert job["steps"][0]["body"] == {"configuration": {"add_tags": ["at:sol-4"]}}, job["steps"]
    devs = client.portal.call(e.devices)
    b = next(d for d in devs if d["device_code"] == "NB000002")
    assert "at:sol-4" in b["tags"]
    # the next pass leaves it to the loadout pass: no second beacon printed
    lines = client.portal.call(e.civ_beacon_pass, "SOL-4")
    assert "pinned there" in lines[0], lines


def test_existing_system_beacon_is_moved_to_the_civ_body_before_printing_one():
    cv = {"device_code": "CV", "device_type": "cargo_vessel", "location": "X-BELT-1", "status": "idle", "features": ["cruise"],
          "stow_capacity": 50, "available_commands": ["travel"]}
    kb = {"device_code": "KB", "device_type": "ftl_beacon", "location": "X-KUIPER", "status": "monitoring", "tags": ["home:x"],
          "available_commands": ["deploy", "stow"]}
    af = {"device_code": "AF", "device_type": "autofactory", "location": "X-3-L4", "available_commands": ["enqueue_print"]}
    p = tr.placement("X-3", [cv, kb, af], {}, {}, keep={"X-3"})
    assert p["kind"] == "fetch" and p["beacon"] == "KB" and p["beacon_at"] == "X-KUIPER"
    steps = tr.placement_steps(p, "X-3")
    assert [s["body"].get("command") or "tags" for s in steps] == ["travel", "stow", "tags", "travel", "deploy"]
    # the vessel is busy: wait for it rather than print a second beacon
    p = tr.placement("X-3", [cv, kb, af], {}, {}, busy={"CV"}, keep={"X-3"})
    assert p["kind"] == "wait" and "CV busy" in p["text"]
    # no vessel with a hold at all: say so (a printed beacon couldn't get there either)
    assert "needs a vessel with a hold" in tr.placement("X-3", [kb, af], {}, {}, keep={"X-3"})["text"]
    # a beacon already at another civilization's body is never taken
    assert tr.placement("X-3", [cv, {**kb, "location": "X-2"}, af], {}, {}, keep={"X-3", "X-2"})["kind"] == "factory"


# --- moving a system's devices to a new one (snapshot 2026-10-03 19:14) ---------------------------------------
def test_spares_are_not_readopted_by_controllers():
    from rsweb import ami_schedule as am
    ctrl = {"device_code": "MC", "device_type": "ami_mining_controller", "location": "A-BELT-1"}
    drone = {"device_code": "MD", "device_type": "mining_drone", "location": "A-BELT-1", "status": "idle"}
    assert am.adoptable([ctrl, drone], ctrl, {}) == ["MD"]
    assert am.adoptable([ctrl, {**drone, "tags": ["spare"]}], ctrl, {}) == []
    assert am.reserved({**drone, "tags": ["spare"]})


def test_carrier_flies_in_from_another_system_to_move_devices():
    from rsweb import loadouts as lo
    stars = {"AEM": {"position": {"x": 0, "y": 0, "z": 0}, "entry_point": "AEM-5-L4"},
             "LOR": {"position": {"x": 2, "y": 0, "z": 0}}, "FAL": {"position": {"x": 1, "y": 0, "z": 0}}}
    devices = [
        {"device_code": "MD1", "device_type": "mining_drone", "location": "AEM-BELT-1", "status": "idle", "tags": ["spare"],
         "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow"]},
        {"device_code": "PL1", "device_type": "surge_plate", "location": "FAL-1-L4", "status": "idle", "tags": ["home:fal", "taxi"],
         "attach_capacity": 1, "features": ["surge", "cruise", "attach"], "available_commands": ["attach", "detach", "travel"]},
        # the ferry's controller and freighter in AEM: never spare, never moved
        {"device_code": "FC1", "device_type": "ami_transport_controller", "location": "AEM-BELT-1", "status": "coordinating",
         "tags": ["ferry", "home:aem"]},
        {"device_code": "FR1", "device_type": "cargo_freighter", "location": "AEM-BELT-1", "status": "collecting",
         "tags": ["home:aem"], "controller_device_code": "FC1", "features": ["surge"]},
    ]
    cfg = {"phases": [{"id": "u", "name": "Unassigned", "wants": {"mining_drone": 0, "ami_transport_controller": 0, "cargo_freighter": 0}},
                      {"id": "m", "name": "Mining", "wants": {"mining_drone": 1}}],
           "systems": {"AEM": "u", "LOR": "m"}, "roles": {}}
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {})
    assert "FC1" not in p["moves"] and "FR1" not in p["moves"] and "FC1" not in p["tag_add"]
    dl = next(d for d in p["deliveries"] if d["devices"] == ["MD1"])
    assert dl["carrier"] == "PL1" and dl["fetch_from"] == "FAL-1-L4" and dl["carrier_loc"] == "AEM-BELT-1"
    steps = lo.delivery_steps(dl, p["by_code"], stars, True, p["managed"])
    moves = [s["body"]["destination"] for s in steps if s["path"] == "/devices/PL1" and (s["body"] or {}).get("command") == "travel"]
    assert moves == ["AEM-5-L4", "AEM-BELT-1", "LOR", "FAL-1-L4"]       # fly in, pick up, deliver, go back
    assert any("flies in from FAL" in x for x in lo.describe(p))


def test_borrowed_plate_waits_at_the_drop_while_more_of_the_batch_waits():
    """Live 2026-10-23: one-seat plates moved Miner 5 one drone per trip and flew home between trips."""
    from rsweb import loadouts as lo
    stars = {"AEM": {"position": {"x": 0, "y": 0, "z": 0}, "entry_point": "AEM-5-L4"},
             "LOR": {"position": {"x": 2, "y": 0, "z": 0}}, "FAL": {"position": {"x": 1, "y": 0, "z": 0}}}
    drone = {"device_type": "mining_drone", "location": "AEM-BELT-1", "status": "idle", "tags": ["spare"],
             "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow"]}
    devices = [{**drone, "device_code": "MD1"}, {**drone, "device_code": "MD2"},
               {"device_code": "PL1", "device_type": "surge_plate", "location": "FAL-1-L4", "status": "idle", "tags": ["taxi"],
                "attach_capacity": 1, "features": ["surge", "cruise", "attach"], "available_commands": ["attach", "detach", "travel"]}]
    cfg = {"phases": [{"id": "u", "name": "Unassigned", "wants": {"mining_drone": 0}},
                      {"id": "m", "name": "Mining", "wants": {"mining_drone": 2}}],
           "systems": {"AEM": "u", "LOR": "m"}, "roles": {}}
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {}, commandable={"AEM", "LOR", "FAL"})
    dl = next(d for d in p["deliveries"] if d["carrier"] == "PL1")
    assert len(dl["devices"]) == 1 and dl["stay"]
    steps = lo.delivery_steps(dl, p["by_code"], stars, True, p["managed"])
    moves = [s["body"]["destination"] for s in steps if s["path"] == "/devices/PL1" and (s["body"] or {}).get("command") == "travel"]
    assert moves == ["AEM-5-L4", "AEM-BELT-1", "LOR"]       # no trip home: the other drone still waits
    # the last one: home it goes
    p = lo.plan(cfg, devices[1:], [], {}, stars, {}, set(), [], {}, commandable={"AEM", "LOR", "FAL"})
    assert not next(d for d in p["deliveries"] if d["carrier"] == "PL1").get("stay")


def test_spare_carriers_are_not_borrowed_with_the_setting_off():
    """Joe 2026-11-19: spare heaven vessels flew relays and were stranded; spares gather at the hubs for him to assign."""
    from rsweb import loadouts as lo
    stars = {"AEM": {"position": {"x": 0, "y": 0, "z": 0}}, "LOR": {"position": {"x": 2, "y": 0, "z": 0}}}
    devices = [{"device_code": "MD1", "device_type": "mining_drone", "location": "AEM-BELT-1", "status": "idle", "tags": ["spare"],
                "features": ["cruise", "mine", "stow"], "available_commands": ["travel", "stow"]},
               {"device_code": "PL1", "device_type": "surge_plate", "location": "AEM-1-L4", "status": "idle", "tags": ["spare"],
                "attach_capacity": 1, "features": ["surge", "cruise", "attach"], "available_commands": ["attach", "detach", "travel"]}]
    cfg = {"phases": [{"id": "u", "name": "Unassigned", "wants": {"mining_drone": 0}},
                      {"id": "m", "name": "Mining", "wants": {"mining_drone": 1}}],
           "systems": {"AEM": "u", "LOR": "m"}, "roles": {}, "settings": {"borrow_carriers": False}}
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {}, commandable={"AEM", "LOR"})
    assert not any(d["carrier"] == "PL1" for d in p["deliveries"])
    cfg["settings"]["borrow_carriers"] = True
    p = lo.plan(cfg, devices, [], {}, stars, {}, set(), [], {}, commandable={"AEM", "LOR"})
    assert any(d["carrier"] == "PL1" for d in p["deliveries"])


def test_release_after_run_leaves_logistics_as_a_spare(client):
    e, db = client.app.state.worker.automations, client.app.state.db
    client.portal.call(db.kv_set, "devices", [
        {"device_code": "CF000001", "device_type": "cargo_freighter", "location": "SOL-BELT-1", "status": "travelling",
         "tags": ["fleet:logi"]}])
    client.portal.call(e.save_fleets, [{"id": "logi", "name": "Logi", "role": "logistics", "home": "SOL",
                                        "wants": {"cargo_freighter": 3}}])
    client.post("/fleets/logi/members", data={"release": "CF000001"}, headers=HX)
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "fleets")
    assert job["steps"][0]["body"] == {"configuration": {"remove_tags": ["fleet:logi"], "add_tags": ["spare"]}}
    assert client.portal.call(e.fleets)[0]["wants"] == {"cargo_freighter": 2}


def test_stray_reason_says_when_the_loadout_pass_waits_for_a_carrier():
    from rsweb import fleets as fl
    s = {"riding": None, "moving": False, "busy": False}
    assert fl.stray_reason(s) == "nothing is bringing it home"
    assert fl.stray_reason({**s, "queued": True}) == "waiting for a free carrier to bring it home"


def test_mock_demo_galaxy(monkeypatch):
    """RS_MOCK_DEMO=1 serves the bundled demo galaxy: its stars, devices and replicants, with trips moved to now."""
    from rsweb import mock as m
    monkeypatch.setattr(m, "STARS", list(m.STARS))   # load_demo swaps the stars in place
    monkeypatch.setenv("RS_MOCK_DEMO", "1")
    world = create_mock().state.world
    assert len(world.devices) > 100 and len(world.replicants) > 1 and len(m.STARS) > 100
    assert any(s["designation"] == "SOL" for s in m.STARS)
    assert next(d for d in world.devices if d["device_code"] == m.HOST)["location"] == world.location
    trips = [d["travel"]["arrives_at"] for d in world.devices if (d.get("travel") or {}).get("arrives_at")]
    assert trips and max(datetime.fromisoformat(t) for t in trips) > datetime.now(timezone.utc) - timedelta(hours=1)


def test_spare_monitoring_beacon_is_sent_instead_of_a_print():
    """Beacons can't be switched off: a spare one still monitoring is the spare a new beacon order takes."""
    from rsweb import ward_orders as wo
    pos = {"A": {"x": 0, "y": 0, "z": 0}, "B": {"x": 1, "y": 0, "z": 0}}
    b = {"device_code": "S1", "device_type": "ftl_beacon", "location": "B-3", "status": "monitoring", "tags": ["spare"]}
    assert wo.spare_ward([b], "A", set(), pos, 100, "ftl_beacon")["device_code"] == "S1"
    assert wo.spare_ward([dict(b, tags=[])], "A", set(), pos, 100, "ftl_beacon") is None   # a working one stays
    relay = dict(b, device_type="ftl_relay", status="relaying")
    assert wo.spare_ward([relay], "A", set(), pos, 100, "ftl_relay") is None


def test_civ_beacon_pass_covers_quiet_civilizations_in_relay_range(client, monkeypatch):
    """Joe 2026-11-12: a civilization with no event yet gets a beacon too when its system is in relay range."""
    e = eng(client)
    s = client.portal.call(e.settings)
    s["rules"]["civ_beacons"]["enabled"] = True
    client.portal.call(e.save_settings, s)
    add(client, device_code="NB000003", device_type="ftl_beacon", location="SOL-4-L4", status="monitoring",
        features=["stow", "audit"], available_commands=["stow", "deploy"])
    row = {"location": "SOL-4", "star": "SOL", "completed": [], "open": [], "beacon": [], "system_beacons": [],
           "life": {"life_stage": "intelligent", "species": "Zynthara"}, "needs_beacon": False, "state": "no event yet"}

    async def cov():
        return [dict(row)]
    reach = {"stars": set()}

    async def commandable(devices, stars=None, without=None, networked=False, **kw):
        return reach["stars"]
    monkeypatch.setattr(e, "civ_coverage", cov)
    monkeypatch.setattr(e, "commandable", commandable)
    assert client.portal.call(e.civ_beacon_pass, "SOL-4") == []          # SOL out of relay range: left alone
    reach["stars"] = {"SOL"}
    s["rules"]["civ_beacons"]["quiet_in_range"] = False
    client.portal.call(e.save_settings, s)
    assert client.portal.call(e.civ_beacon_pass, "SOL-4") == []          # option off
    s["rules"]["civ_beacons"]["quiet_in_range"] = True
    client.portal.call(e.save_settings, s)
    lines = client.portal.call(e.civ_beacon_pass, "SOL-4")
    assert lines and lines[0].startswith("SOL-4:"), lines


def test_stale_beacon_pins_in_other_systems():
    """Live 2026-11-12: BADU-3-L4 pinned at:rastuban-3 since October while RASTUBAN-3 has beacons of its own."""
    b = lambda c, loc, tags: {"device_code": c, "device_type": "ftl_beacon", "location": loc, "status": "monitoring", "tags": tags}
    devs = [b("B1", "BADU-3-L4", ["at:rastuban-3"]), b("R1", "RASTUBAN-3", ["spare"]),
            b("B2", "BADU-3-L4", ["at:komond-4"]),           # nothing at KOMOND-4 yet: kept
            b("B3", "RASTUBAN-2", ["at:rastuban-3"]),        # same system: the loadout pass fetches it
            b("B4", "BADU-BELT-1", ["at:rastuban-3", "contract:x"])]
    assert [s["code"] for s in tr.stale_pins(devs)] == ["B1"]
    assert tr.stale_pins(devs, {"B1"}) == []


def test_civ_beacon_print_waiting_in_the_app_is_not_ordered_again(client):
    """Live 2026-11-24: NIO's autofactories kept 9 beacon prints for NIO-2, one ordered every 3 hours (the order's
    memory) while none came out. A print waiting in the system now counts; the extra kept ones are dropped."""
    from rsweb.vqueue import VirtualQueue
    e = eng(client)
    s = client.portal.call(e.settings)
    s["rules"]["civ_beacons"]["enabled"] = True
    client.portal.call(e.save_settings, s)
    w = client.app.state.worker
    client.portal.call(w.handle_event, {"id": "d1", "event": "event.discovered", "created_at": iso(datetime.now(timezone.utc)),
                                        "payload": {"designation": "EV-9", "location": "SOL-3", "title": "First contact", "tier": 1}})
    job = next(j for j in client.portal.call(e.jobs) if j["rule"] == "civ_beacons")
    fac = job["steps"][0]["path"].split("/")[-1]
    db = client.app.state.db
    vq = client.app.state.api.vq = VirtualQueue(db)
    for _ in range(3):
        client.portal.call(vq.add, fac, {"device_type": "ftl_beacon", "quantity": 1, "tags": ["civ"]}, 2)
    client.portal.call(db.kv_set, "beacon_orders", {})       # the 3-hour memory ran out
    client.portal.call(db.kv_set, "civ_beacons_at", None)
    n = len(client.portal.call(e.jobs))
    lines = client.portal.call(e.civ_beacon_pass)
    assert any(x.startswith("SOL-3: a beacon is being printed") for x in lines), lines
    assert len(client.portal.call(e.jobs)) == n                                   # no new print
    assert "SOL: dropped 2 beacon print(s) kept in the app's queue that no body there needs" in lines
    assert len(client.portal.call(vq.orders, fac)) == 1


def test_send_order_whose_relay_went_elsewhere_is_sourced_again():
    """Live 2026-11-24: SOL's order sent a relay that ended up relaying at ACHERNARON, ALGOLUM's a relay that sat spare
    at FALQUORYX without its to: tag, and both waited for days; relays inside a vessel held in escrow don't count."""
    from rsweb import ward_orders as wo
    order = {"how": "send", "device": "R1", "at": "2026-11-22T05:35:37+00:00"}
    gone = {"device_code": "R1", "device_type": "ftl_relay", "location": "ACH-5-L4", "status": "relaying", "tags": ["rollout"]}
    assert wo.lost_send([gone], "SOL", order, [], "ftl_relay")
    spare = dict(gone, location="FAL-BELT-1", status="inactive", tags=["spare"])
    assert wo.lost_send([spare], "SOL", order, [], "ftl_relay")
    going = dict(spare, tags=["to:sol"])
    assert not wo.lost_send([going], "SOL", order, [], "ftl_relay")
    job = {"status": "running", "meta": {"devices": ["R1"]}}
    assert not wo.lost_send([spare], "SOL", order, [job], "ftl_relay")   # its tag job hasn't run yet
    escrowed = dict(going, location=None, status="stowed", stowed_in_device_code="V1")
    assert wo.lost_send([escrowed], "SOL", order, [], "ftl_relay")
    assert wo.bound_to([escrowed], "SOL", "ftl_relay") is None
    assert wo.bound_to([escrowed, {"device_code": "V1", "location": "X-1"}], "SOL", "ftl_relay")["device_code"] == "R1"
    assert not wo.lost_send([], "SOL", dict(order, at="2999-01-01T00:00:00+00:00"), [], "ftl_relay")   # just sent



def test_civ_beacon_pass_orders_a_beacon_for_relay_covered_systems_with_nothing_local(client, monkeypatch):
    """Joe 2026-12-29: an inhabited world in a system your relays command gets a beacon even when nothing of yours is
    in that system (Waiolani worlds logged "no beacon, vessel or autofactory" forever): a beacon order brings one."""
    from rsweb import ward_orders as wo
    e = eng(client)
    s = client.portal.call(e.settings)
    s["rules"]["civ_beacons"]["enabled"] = True
    client.portal.call(e.save_settings, s)
    row = {"location": "ZZTOP-3", "star": "ZZTOP", "completed": [], "open": [{"designation": "ZZTOP-3-EVT-001"}],
           "beacon": [], "system_beacons": [], "life": {"life_stage": "intelligent", "species": "Waiolani"},
           "needs_beacon": True, "state": "open"}

    async def cov():
        return [dict(row)]
    reach = {"stars": set()}

    async def commandable(devices, stars=None, without=None, networked=False, **kw):
        return reach["stars"]
    asked = []

    async def order_outpost(kind, star, user="", **kw):
        asked.append((kind, star))
        return f"sending spare FTL beacon SP1 to {star}"
    monkeypatch.setattr(e, "civ_coverage", cov)
    monkeypatch.setattr(e, "commandable", commandable)
    monkeypatch.setattr(e, "order_outpost", order_outpost)
    lines = client.portal.call(e.civ_beacon_pass, "ZZTOP-3")
    assert "no beacon, vessel or autofactory" in lines[0] and not asked, lines   # out of relay reach: left alone
    reach["stars"] = {"ZZTOP"}
    lines = client.portal.call(e.civ_beacon_pass, "ZZTOP-3")
    assert asked == [("beacon", "ZZTOP")] and "sending spare" in lines[0], lines
    client.portal.call(client.app.state.db.kv_set, wo.kv_key("beacon"), {"ZZTOP": {"how": "send", "device": "SP1"}})
    lines = client.portal.call(e.civ_beacon_pass, "ZZTOP-3")
    assert len(asked) == 1 and "on order" in lines[0], lines                     # one order per system
