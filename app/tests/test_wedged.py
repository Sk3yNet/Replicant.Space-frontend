from datetime import datetime, timedelta, timezone

from rsweb import wedged
from test_ops import client, eng  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 2, 4, 0, tzinfo=timezone.utc)


def _trip(code, due, status="travelling", stage="entering_orbit", **kw):
    return {"device_code": code, "device_type": "propulsor", "status": status, "location": "KELMONENT-OBJ-27",
            "travel": {"stage": stage, "destination": "KELMONENT-OBJ-27", "arrives_at": due.isoformat()}, **kw}


def test_find_only_trips_an_hour_past_their_eta():
    devs = [_trip("A1", NOW - timedelta(hours=3)), _trip("A2", NOW - timedelta(minutes=20)),
            _trip("A3", NOW + timedelta(hours=1)), _trip("A4", NOW - timedelta(hours=3), status="idle", stage=""),
            _trip("A5", NOW - timedelta(hours=3), foreign=True),
            {"device_code": "A6", "status": "travelling"}]
    assert set(wedged.find(devs, NOW)) == {"A1"}
    w = wedged.find(devs, NOW)
    assert w["A1"]["status"] == "travelling / entering_orbit" and w["A1"]["to"] == "KELMONENT-OBJ-27"
    assert "KELMONENT (1: A1)" in wedged.notice(w)


def test_wedged_devices_get_no_automated_job_and_one_notice(client):
    from rsweb import automations as au
    e = eng(client)
    devs = [_trip("P1", au._now() - timedelta(hours=2))]

    async def fake_devices():
        return devs
    e.devices = fake_devices
    logs = []
    real_log = e.log

    async def spy(rule, text, level="info", notify=False, job=None):
        logs.append((level, notify, text))
        await real_log(rule, text, level, notify, job)
    e.log = spy
    client.portal.call(e.wedge_pass)
    assert set(client.portal.call(e.db.kv_get, wedged.KV, {})) == {"P1"}
    assert [x for x in logs if x[0] == "error" and x[1]], logs
    steps = [au.step("P1: switch off", "/devices/P1", {"command": "deactivate"}, critical=True)]
    assert client.portal.call(e.create_job, "rock_chaser", "trip", "P1", steps, {}) is None
    # by hand still goes
    assert client.portal.call(e.create_job, "manual", "hand", "P1", steps, {"by": "you"}) is not None
    # a second pass with the same set raises no second notice
    e._wedge_at = None
    n = len(logs)
    client.portal.call(e.wedge_pass)
    assert len(logs) == n
    # another trip joins the same incident: logged, but no second Needs-you notice
    devs.append(_trip("P2", au._now() - timedelta(hours=2)))
    e._wedge_at = None
    client.portal.call(e.wedge_pass)
    assert "P2" in logs[-1][2] and not logs[-1][1]
    devs.pop()
    e._wedge_at = None
    client.portal.call(e.wedge_pass)
    # landed: cleared, a notice, jobs allowed again
    devs[0] = {"device_code": "P1", "device_type": "propulsor", "status": "idle", "location": "KELMONENT-OBJ-27"}
    e._wedge_at = None
    client.portal.call(e.wedge_pass)
    assert client.portal.call(e.db.kv_get, wedged.KV, {}) == {}
    assert "landed" in logs[-1][2]
    assert client.portal.call(e.create_job, "rock_chaser", "trip 2", "P1", steps, {}) is not None


def test_broken_devices_get_no_automated_job_until_repaired(client):
    from rsweb import automations as au
    from rsweb import broken
    e = eng(client)
    devs = [{"device_code": "C1", "device_type": "ami_mining_controller", "status": "coordinating",
             "location": "AXOLOTOL-7-L4", "operational_capacity": 19.98}]

    async def fake_devices():
        return devs
    e.devices = fake_devices
    logs = []
    real_log = e.log

    async def spy(rule, text, level="info", notify=False, job=None):
        logs.append((level, notify, text))
        await real_log(rule, text, level, notify, job)
    e.log = spy
    st = {"path": "/devices/C1"}
    err = "Device non-operational (capacity 20%). Requires repair."
    client.portal.call(e._note_broken, st, {"device": "C1"}, err)
    kv = client.portal.call(e.db.kv_get, broken.KV, {})
    assert kv["C1"]["cap"] == 20 and kv["C1"]["at"] == "AXOLOTOL-7-L4"
    assert [x for x in logs if x[0] == "warning" and x[1] and "non-operational" in x[2]]
    n = len(logs)
    client.portal.call(e._note_broken, st, {"device": "C1"}, err)   # known: no second notice
    assert len(logs) == n
    steps = [au.step("C1 → AXOLOTOL-BELT-1", "/devices/C1", {"command": "travel"}, critical=True)]
    assert client.portal.call(e.create_job, "salvage_when_depleted", "back", "C1", steps, {}) is None
    assert client.portal.call(e.create_job, "manual", "hand", "C1", steps, {"by": "you"}) is not None
    client.portal.call(e.broken_pass)   # still 20 %: kept
    assert "C1" in client.portal.call(e.db.kv_get, broken.KV, {})
    devs[0]["operational_capacity"] = 85.0   # repaired
    client.portal.call(e.broken_pass)
    assert client.portal.call(e.db.kv_get, broken.KV, {}) == {}
    assert client.portal.call(e.create_job, "salvage_when_depleted", "back 2", "C1", steps, {}) is not None


def test_a_failed_step_saying_non_operational_marks_the_device():
    from rsweb import broken
    assert broken.is_broken_error("Device non-operational (capacity 20%). Requires repair.")
    assert not broken.is_broken_error("Device is out of comms range")


def test_an_attach_refused_not_here_goes_to_the_device_or_holds_it(client):
    from rsweb import automations as au
    e = eng(client)
    e.worker = None
    devs = [{"device_code": "CA", "device_type": "cargo_vessel", "status": "idle", "location": "FALQUORYX-BELT-1"},
            {"device_code": "T1", "device_type": "propulsor", "status": "idle", "location": "FALQUORYX-1-L4"},
            {"device_code": "T2", "device_type": "deep_space_relay_station", "status": "compacted",
             "location": "FALQUORYX-1-L4", "attached_to_device_code": "PL"},
            {"device_code": "PL", "device_type": "surge_plate", "status": "stowed", "location": None,
             "stowed_in_device_code": "CV"}]

    async def fake_devices():
        return devs
    e.devices = fake_devices
    err = "Target device is not at the same location"
    st = au.step("CA: attach T1", "/devices/CA", {"command": "attach", "device": "T1"}, critical=True)
    job = {"rule": "loadouts", "title": "t", "steps": [st], "idx": 0}
    assert client.portal.call(e._not_here, st, job, err) == "again"
    assert job["steps"][0]["body"] == {"command": "travel", "destination": "FALQUORYX-1-L4"}
    assert job["steps"][1] is st and st["status"] == "pending" and st["regathered"]
    st2 = au.step("CA: attach T2", "/devices/CA", {"command": "attach", "device": "T2"}, critical=True)
    out = client.portal.call(e._not_here, st2, {"rule": "loadouts", "title": "t2", "steps": [st2], "idx": 0}, err)
    assert "T2 rides PL" in out
    assert client.portal.call(e.create_job, "loadouts", "again", "CA", [st2], {}) is None
    assert client.portal.call(e.create_job, "manual", "hand", "CA", [st2], {"by": "you"}) is not None


def test_tag_changes_for_devices_the_game_lost_are_skipped_quietly(client):
    # live 2026-12-02: contract leftovers "back to spare" stopped on "Device not found" (the contract used them up)
    from rsweb import automations as au
    e = eng(client)
    steps = [au.step(f"Z{i} back to spare", f"/devices/ZZZZ000{i}", {"configuration": {"add_tags": ["spare"]}},
                     method="PATCH") for i in range(4)]
    job = client.portal.call(e.create_job, "contracts", "leftovers", None, steps, {})
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == job["id"])
    assert job["status"] == "done", [s.get("error") for s in job["steps"]]
    assert all(s["status"] == "skipped" and s.get("quiet") for s in job["steps"])
