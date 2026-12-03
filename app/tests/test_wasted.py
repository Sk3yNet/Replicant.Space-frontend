from datetime import datetime, timedelta, timezone

from rsweb import fleets as fl
from rsweb import wasted
from tests.test_ops import H, HX, client, eng  # noqa: F401  (client is a fixture)

NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
OCC = "Cannot change ownership: cannot transfer an occupied replicant matrix"


def _st(code="24FDD5CC", cmd="change_owner", tgt="8EC42FBA"):
    return {"method": "POST", "path": f"/devices/{code}", "body": {"command": cmd, "target": tgt}}


def test_a_refusal_repeated_three_times_is_held_and_transient_ones_never():
    s = {}
    for i in range(2):
        s, fresh = wasted.note(s, _st(), OCC, NOW + timedelta(minutes=15 * i))
        assert fresh is None
    s, fresh = wasted.note(s, _st(), OCC, NOW + timedelta(minutes=30))
    assert fresh and wasted.held(s, _st(), NOW + timedelta(hours=1))
    assert not wasted.held(s, _st(), NOW + timedelta(hours=7))
    assert not wasted.held(s, _st(tgt="OTHER"), NOW + timedelta(hours=1))
    t = {}
    for i in range(5):
        t, fresh = wasted.note(t, _st(cmd="travel"), "Device is out of comms range", NOW)
        t, _ = wasted.note(t, _st(cmd="stow"), "Device is already stowed", NOW)
    assert t == {}


def test_occupied_matrices_are_never_handed_to_the_fleet_owner():
    f = {"id": "dl", "owner": "8EC42FBA", "name": "Delta Logistics"}
    devs = [{"device_code": "24FDD5CC", "device_type": "replicant_matrix", "replicant_code": "R9", "tags": ["fleet:dl"]},
            {"device_code": "AB000001", "device_type": "transport_hauler", "replicant_code": "R9", "tags": ["fleet:dl"]}]
    codes = [s["path"].split("/")[-1] for s in fl.owner_steps(f, devs)]
    assert codes == ["AB000001"]


def test_stows_into_a_carrier_already_holding_the_device_are_not_sent(client):
    from rsweb import automations as au
    e = eng(client)
    sent = []
    real = e.api.request

    async def spy(method, path, *a, **kw):
        if method == "GET" and path == "/devices/CAR00001":
            return {"device_code": "CAR00001", "stowed_devices": [{"device_code": "DR000001"}, "DR000002"]}
        sent.append((method, path, (kw.get("json_body") or {}).get("command")))
        return await real(method, path, *a, **kw)
    e.api.request = spy
    steps = [au.step(f"stow {c}", f"/devices/{c}", {"command": "stow", "target": "CAR00001"}) for c in ("DR000001", "DR000002")]
    job = client.portal.call(e.create_job, "fleets", "board", None, steps, {})
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == job["id"])
    assert job["status"] == "done" and not [x for x in sent if x[2] == "stow"]
    assert all("already aboard" in s["note"] for s in job["steps"])


def test_a_held_refusal_is_skipped_without_sending_and_released_from_diagnostics(client):
    from rsweb import automations as au
    e = eng(client)
    store = {}
    for i in range(3):
        store, _ = wasted.note(store, _st(), OCC, datetime.now(timezone.utc))
    client.portal.call(e.db.kv_set, wasted.KV, store)
    e.__dict__.pop("_refusals", None)
    sent = []
    real = e.api.request

    async def spy(method, path, *a, **kw):
        sent.append(path)
        return await real(method, path, *a, **kw)
    e.api.request = spy
    st = au.step("owner", "/devices/24FDD5CC", {"command": "change_owner", "target": "8EC42FBA"})
    job = client.portal.call(e.create_job, "fleets", "owner", None, [st], {})
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == job["id"])
    assert "/devices/24FDD5CC" not in sent and job["steps"][0]["status"] == "skipped"
    page = client.get("/diagnostics", headers=H).text
    assert "Refusals" in page and "occupied replicant matrix" in page
    client.post("/diagnostics/refusals/release", data={"key": "24FDD5CC|change_owner|8EC42FBA"}, headers=HX)
    assert client.portal.call(e.db.kv_get, wasted.KV, {}) == {}
