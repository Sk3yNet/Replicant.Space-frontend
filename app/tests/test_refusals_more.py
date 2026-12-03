from rsweb import infobeacons as ib
from rsweb.engine_base import BUSY_RE
from tests.test_ops import client, eng  # noqa: F401  (client is a fixture)


def test_busy_refusals_seen_live_are_retried():
    for err in ("Cannot scan while travelling", "Cannot search while scanning", "Cannot stow into a travelling host",
                "Cannot attach while carrier is travelling", "Device is already in motion"):
        assert BUSY_RE.search(err), err
    assert not BUSY_RE.search("Device is out of comms range")


def test_an_info_beacon_out_of_comms_waits_instead_of_deploying():
    t = {"dest": "TRYNLLYR-2-L4"}
    d = {"device_code": "60AA162F", "location": "TRYNLLYR-2-L4", "available_commands": ["deploy"],
         "tags": ["at:trynllyr-2-l4"]}
    assert ib.target_step(d, t) == "deploy"
    assert ib.target_step({**d, "in_control_range": False}, t) == "wait"


def test_a_retried_trip_that_has_landed_is_not_sent_again(client):
    e = eng(client)
    devs = [{"device_code": "CF4D9D98", "location": "XANDUNYR-3-L4", "status": "idle"}]

    async def devices():
        return devs
    e.devices = devices
    st = {"method": "POST", "path": "/devices/CF4D9D98", "body": {"command": "travel", "destination": "XANDUNYR-3-L4"},
          "busy": True}
    job = {"idx": 0, "steps": [st]}
    assert client.portal.call(e._landed_already, st, job) and st["status"] == "done" and job["idx"] == 1
    st2 = {**st, "busy": False}
    assert not client.portal.call(e._landed_already, st2, {"idx": 0, "steps": [st2]})   # first send: always sent
    devs[0]["status"] = "travelling"
    st3 = {**st, "status": "pending"}
    assert not client.portal.call(e._landed_already, st3, {"idx": 0, "steps": [st3]})


def test_detaches_of_devices_the_carrier_already_let_go_are_not_sent(client):
    from rsweb import automations as au
    e = eng(client)
    sent, gets = [], []
    real = e.api.request

    async def spy(method, path, *a, **kw):
        if method == "GET" and path == "/devices/CAR00001":
            gets.append(path)
            return {"device_code": "CAR00001", "attached_devices": [{"device_code": "RG000003"}]}
        sent.append((method, path, (kw.get("json_body") or {}).get("device")))
        return await real(method, path, *a, **kw)
    e.api.request = spy
    steps = [au.step(f"detach {c}", "/devices/CAR00001", {"command": "detach", "device": c})
             for c in ("RG000001", "RG000002", "RG000003")]
    job = client.portal.call(e.create_job, "loadouts", "drop", None, steps, {})
    job = next(j for j in client.portal.call(e.jobs) if j["id"] == job["id"])
    assert len(gets) == 1
    assert [x[2] for x in sent if x[1] == "/devices/CAR00001"] == ["RG000003"]
    assert all("already let go" in s.get("note", "") for s in job["steps"][:2])


def test_a_detach_is_on_the_cached_list_before_the_next_device_sync(client):
    db = client.app.state.db
    w = client.app.state.worker
    rows = [{"device_code": "CAR00009", "location": "FOMARNON-8-L4", "attached_devices": [{"device_code": "SV000009"}]},
            {"device_code": "SV000009", "location": None, "attached_to_device_code": "CAR00009"}]
    client.portal.call(db.kv_patch_rows, "devices", rows)
    client.portal.call(w.note_tow, "CAR00009", "SV000009", False, "FOMARNON-8-L4")
    by = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices", [])}
    assert by["SV000009"]["attached_to_device_code"] is None and by["SV000009"]["location"] == "FOMARNON-8-L4"
    assert by["CAR00009"]["attached_devices"] == []
    client.portal.call(w.note_tow, "CAR00009", "SV000009", True)
    by = {d["device_code"]: d for d in client.portal.call(db.kv_get, "devices", [])}
    assert by["SV000009"]["attached_to_device_code"] == "CAR00009" and by["SV000009"]["location"] is None
    assert [x["device_code"] for x in by["CAR00009"]["attached_devices"]] == ["SV000009"]
