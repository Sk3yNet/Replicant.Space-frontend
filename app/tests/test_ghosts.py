from datetime import datetime, timedelta, timezone

from rsweb import automations as au
from rsweb import ghosts
from tests.test_ops import H, client, eng  # noqa: F401  (client is a fixture)

NOW = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
LIVE = [  # live 2026-12-02: BB89F788 on plate 25876BE0, stowed in cargo vessel 939E7168 flying to NENQ
    {"device_code": "BB89F788", "device_type": "deep_space_relay_station", "location": "FALQUORYX-1-L4",
     "status": "compacted", "attached_to_device_code": "25876BE0"},
    {"device_code": "25876BE0", "device_type": "surge_plate", "location": None, "status": "stowed",
     "stowed_in_device_code": "939E7168", "attached_devices": [{"device_code": "BB89F788"}]},
    {"device_code": "939E7168", "device_type": "cargo_vessel", "location": "FALQUORYX-BELT-1", "status": "travelling",
     "stowed_devices": [{"device_code": "25876BE0"}, {"device_code": "M1"}]},
    {"device_code": "M1", "device_type": "replicant_matrix", "location": None, "stowed_in_device_code": "939E7168"},
    {"device_code": "D1", "device_type": "survey_drone", "location": "X-1", "attached_to_device_code": "P2"},
    {"device_code": "P2", "device_type": "surge_plate", "location": "X-1", "attached_devices": [{"device_code": "D9"}]},
]


def test_find_nested_and_unlisted_only():
    g = ghosts.find(LIVE)
    assert set(g) == {"BB89F788", "D1"}
    assert "inside 939E7168" in g["BB89F788"]["why"] and "doesn't list it" in g["D1"]["why"]
    s = ghosts.merge({}, g, NOW)
    assert ghosts.confirmed(s, NOW + timedelta(minutes=5)) == {}
    assert set(ghosts.confirmed(s, NOW + timedelta(minutes=11))) == {"BB89F788", "D1"}


def test_ghosts_get_no_automated_job_and_show_on_diagnostics(client):
    e = eng(client)

    async def fake_devices():
        return LIVE
    e.devices = fake_devices
    client.portal.call(e.db.kv_set, ghosts.KV, ghosts.merge({}, ghosts.find(LIVE), au._now() - timedelta(minutes=20)))
    client.portal.call(e.ghost_pass)
    steps = [au.step("BB89F788 → FALQUORYX-BELT-1", "/devices/BB89F788", {"command": "travel", "destination": "FALQUORYX-BELT-1"})]
    assert client.portal.call(e.create_job, "loadouts", "carry", "5CA4729C", steps, {}) is None
    att = [au.step("attach", "/devices/5CA4729C", {"command": "attach", "device": "BB89F788"})]
    assert client.portal.call(e.create_job, "loadouts", "carry 2", "5CA4729C", att, {}) is None
    assert client.portal.call(e.create_job, "manual", "hand", None, steps, {"by": "you"}) is not None
    page = client.get("/diagnostics", headers=H).text
    assert "Ghost attachments" in page and "BB89F788" in page and "Detach" in page
