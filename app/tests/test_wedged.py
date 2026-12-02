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
    # landed: cleared, a notice, jobs allowed again
    devs[0] = {"device_code": "P1", "device_type": "propulsor", "status": "idle", "location": "KELMONENT-OBJ-27"}
    e._wedge_at = None
    client.portal.call(e.wedge_pass)
    assert client.portal.call(e.db.kv_get, wedged.KV, {}) == {}
    assert "landed" in logs[-1][2]
    assert client.portal.call(e.create_job, "rock_chaser", "trip 2", "P1", steps, {}) is not None
