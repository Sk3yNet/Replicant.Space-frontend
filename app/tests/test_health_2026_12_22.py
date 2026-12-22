"""Fixes from the 2026-12-22 health check: every trip on its way to a pile counts (a later trip there no longer replaces
the sum), and what carriers load at a hub's spot is no use of the hub's for its 2-day reserve."""
from corelib import *  # noqa: F401,F403
from test_core_prints import _mixed_setup


def _job(jid, code, to, carry, req=None):
    return {"id": jid, "rule": "logistics", "title": jid, "device": code, "idx": 1, "status": "waiting",
            "created_at": "2026-12-22T05:00:00+00:00",
            "steps": [{"desc": f"{code} → {to}", "method": "POST", "path": f"/devices/{code}",
                       "body": {"command": "travel", "destination": to}, "status": "done"}],
            "meta": {"devices": [code], "logistics": {"req": req, "to": to, "carry": carry, "legs": []}}}


def test_every_trip_on_its_way_counts_toward_a_reserve(client, monkeypatch):
    """Live 2026-12-22: ISOLITHOR's reserve asked for 6,697 volatiles with 17,000 on their way, because the last job to
    ISOLITHOR-BELT-1 (an idle carrier gathering there, nothing aboard) replaced what the others were bringing."""
    from rsweb import hubreserve as hr
    eng, db = _mixed_setup(client)
    devs = client.portal.call(db.kv_get, "devices")
    devs += [{"device_code": f"F{i}", "device_type": "cargo_freighter", "location": "FAL-1-L4", "status": "idle",
              "cargo_capacity": 100, "features": ["surge"], "tags": ["fleet:cab"],
              "available_commands": ["travel", "collect_resources", "deposit_resources"]} for i in range(4)]
    client.portal.call(db.kv_set, "devices", devs)
    client.portal.call(db.kv_set, "inventory", [{"location": "FAL-1-L4", "items": {"volatiles": 5000}},
                                                {"location": "ITH-2-L4", "items": {"volatiles": 10}}])
    items = client.portal.call(eng.fleets)
    client.portal.call(eng.save_fleets, items + [{"id": "cab", "name": "Cab", "role": "logistics", "home": "FAL", "wants": {}}])
    monkeypatch.setattr(hr, "rows", lambda spots, hist, inv, loaded=None: [
        {"code": "reserve:ITH", "location": "ITH-2-L4", "target": {"volatiles": 210}, "urgent": True,
         "label": "2-day reserve at ITH"}])
    client.portal.call(eng.save_jobs, [_job("logistics-1-1", "X1", "ITH-2-L4", {"volatiles": 100}, "upkeep:reserve:ITH"),
                                       _job("logistics-1-2", "X2", "ITH-2-L4", {"structural": 50}),
                                       _job("logistics-1-3", "X3", "ITH-2-L4", {})])   # gathers there, nothing aboard
    client.portal.call(eng.dispatch_pass, True)
    st = client.portal.call(db.kv_get, "logistics_state")
    req = next(r for r in st["requests"] if r["id"] == "upkeep:reserve:ITH")
    assert req["need"] == {"volatiles": 100.0}   # 210 less the 10 there and the 100 on their way


def test_carrier_loads_at_a_hub_are_no_use_of_its_own():
    from rsweb import hubreserve as hr
    hist = {"volatiles": [("t0", 30000.0), ("t1", 24000.0), ("t2", 23000.0)]}
    assert hr.daily_use(hist) == {"volatiles": 3500.0}
    assert hr.daily_use(hist, loaded={"volatiles": 5000.0}) == {"volatiles": 1000.0}
    assert hr.daily_use(hist, loaded={"volatiles": 9000.0}) == {}
    spots = {"SOLARES": ["SOLARES-BELT-1"]}
    inv = {"SOLARES-BELT-1": {"volatiles": 2000.0}}
    assert hr.rows(spots, {"SOLARES": hist}, inv)[0]["target"] == {"volatiles": 7000}
    assert hr.rows(spots, {"SOLARES": hist}, inv, loaded={"SOLARES": {"volatiles": 5000.0}}) == []   # 2,000 = 2 days of use


def test_loads_read_from_transport_collected_events(client):
    from rsweb import hubreserve as hr
    db = client.app.state.db
    for i, (loc, res) in enumerate([("SOLARES-BELT-1", {"volatiles": 500.0}), ("SOLARES-BELT-1", {"volatiles": 500.0,
                                    "carbon": 100.0}), ("FALQUORYX-BELT-1", {"volatiles": 500.0})]):
        client.portal.call(db.insert_event, {"id": f"tc{i}", "event": "transport.collected", "location": loc,
                                             "device_code": f"C{i}", "payload": {"resources": res}})
    client.portal.call(db.insert_event, {"id": "td", "event": "transport.delivered", "location": "SOLARES-BELT-1",
                                         "payload": {"resources": {"volatiles": 900.0}}})
    got = client.portal.call(hr.loaded, db, {"SOLARES": ["SOLARES-BELT-1"]}, hr.since_iso())
    assert got == {"SOLARES": {"volatiles": 1000.0, "carbon": 100.0}}
