from rsweb import hubstand as hs
from test_ops import H, client, eng  # noqa: F401  (fixture)


def _hub(status="active", **kw):
    return {"device_code": "HB000001", "device_type": "system_hub", "status": status, "location": "FALQUORYX-6-L4",
            "tags": ["fleet:printers"], "available_commands": ["deactivate", "compact", "activate"], **kw}


def _setup(client, devs, **fleet):
    e = eng(client)

    async def fake_devices():
        return devs
    e.devices = fake_devices
    sent = []

    async def fake_send(method, path, body, label):
        sent.append((path, (body or {}).get("command")))
        return True, {}, None
    e.send = fake_send
    f = {"id": "printers", "name": "Printers", "role": "mining", "home": "FALQUORYX", "station": True,
         "wants": {"system_hub": 1}, **fleet}
    client.portal.call(e.save_fleets, [f])
    return e, sent


def test_state_and_blocks():
    assert hs.state({"status": "active"}, False, False) == "on"
    assert hs.state({"status": "inactive"}, False, False) == "off"
    assert hs.state({"status": "compacted"}, True, False) == "folded"
    assert hs.state({"status": "travelling"}, False, False) == "busy"
    st = [{"path": "/devices/HB000001", "body": {"command": "activate"}}]
    assert hs.blocks({"HB000001"}, st) == "HB000001" and hs.blocks({"X"}, st) is None
    assert hs.blocks({"HB000001"}, [{"path": "/devices/HB000001", "body": {"command": "deactivate"}}]) is None


def test_stand_down_switches_the_hub_off_compacts_it_and_keeps_it_off(client):
    from rsweb import automations as au
    devs = [_hub()]
    e, sent = _setup(client, devs)
    assert "Stand down hub" in client.get("/fleets/details?all=1", headers=H).text
    r = client.post("/fleets/printers/stand-down", data={"action": "down"}, headers={**H, "HX-Request": "true"})
    assert r.status_code == 200
    f = client.portal.call(e.fleets)[0]
    assert f["stand_down"] and not f["station"]
    out = client.portal.call(e.hub_stand_down_pass)
    assert out and "stand down hub HB000001" in out[0]
    assert ("/devices/HB000001", "deactivate") in sent
    # no automated job may switch it on while it stands down; by hand still can
    on = [au.step("HB000001: on", "/devices/HB000001", {"command": "activate"})]
    assert client.portal.call(e.create_job, "dark_relay", "wake hub", "HB000001", on, {}) is None
    assert client.portal.call(e.create_job, "manual", "hand", "HB000001", on, {"by": "you"}) is not None
    # folded: nothing more to do
    devs[0] = _hub("compacted", folded=True)
    jobs = client.portal.call(e.jobs)
    for j in jobs:
        j["status"] = "done"
    client.portal.call(e.save_jobs, jobs)
    assert client.portal.call(e.hub_stand_down_pass) == []
    # back on station: unfurl and switch on, then the flag clears once it's on
    client.post("/fleets/printers/stand-down", data={"action": "up"}, headers={**H, "HX-Request": "true"})
    f = client.portal.call(e.fleets)[0]
    assert f["station"] and f["hub_restore"] and not f.get("stand_down")
    out = client.portal.call(e.hub_stand_down_pass)
    assert out and "back on station" in out[0]
    assert ("/devices/HB000001", "unfurl") in sent
    devs[0] = _hub("active")
    jobs = client.portal.call(e.jobs)
    for j in jobs:
        j["status"] = "done"
    client.portal.call(e.save_jobs, jobs)
    client.portal.call(e.hub_stand_down_pass)
    assert not client.portal.call(e.fleets)[0].get("hub_restore")


def test_only_hub_fleets_stand_down(client):
    e, _ = _setup(client, [], wants={"mining_drone": 3})
    r = client.post("/fleets/printers/stand-down", data={"action": "down"}, headers={**H, "HX-Request": "true"})
    assert "Only a fleet with a system hub" in r.text
