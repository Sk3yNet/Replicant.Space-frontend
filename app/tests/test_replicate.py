from rsweb import replicate as rp
from tests.test_ops import H, HX, client  # noqa: F401  (client is a fixture)


def _world():
    return [{"device_code": "V1", "device_type": "cargo_vessel", "location": "SOL-3", "features": ["stow"]},
            {"device_code": "MC1", "device_type": "heaven_vessel", "status": "idle", "location": "SOL-3",
             "features": ["cradle", "surge"], "tags": ["spare"]},
            {"device_code": "SRC1", "device_type": "replicant_matrix", "status": "stowed", "location": None,
             "stowed_in_device_code": "HV", "replicant_code": "R1", "features": ["stow", "matrix"]},
            {"device_code": "HV", "device_type": "heaven_vessel", "location": "SOL-3", "features": ["cradle"]},
            {"device_code": "EM1", "device_type": "replicant_matrix", "status": "idle", "location": "SOL-3",
             "features": ["stow", "matrix"]},
            {"device_code": "EM2", "device_type": "replicant_matrix", "status": "idle", "location": "SOL-4",
             "features": ["stow", "matrix"]}]


def test_options_and_checks():
    reps = {"R1": {"name": "Sk3y-1"}}
    o = rp.options(_world(), reps)
    assert [x["code"] for x in o["sources"]] == ["SRC1"] and o["sources"][0]["at"] == "SOL-3"
    assert {x["code"] for x in o["empties"]} == {"EM1", "EM2"}
    assert [x["code"] for x in o["cradles"]] == ["MC1"]   # HV holds a matrix with a replicant
    plan, bad = rp.check({"source": "SRC1", "empty": "EM1", "cradle": "MC1", "name": "SK3Y-New_One"}, _world(), reps)
    assert not bad and plan["profile"] == {"name": "SK3Y-New_One"}
    _, bad = rp.check({"source": "SRC1", "empty": "EM2", "name": "bad name!"}, _world(), reps)
    assert any("same spot" in b for b in bad) and any("letters, digits" in b for b in bad)


def test_new_replicant_form_stows_replicates_tags_and_names(client):
    db = client.app.state.db
    world = client.app.state.api.http._transport.app.state.world
    devs = client.portal.call(db.kv_get, "devices")
    reps = client.portal.call(db.kv_get, "replicants") or {}
    reps["R1"] = {"replicant_code": "R1", "name": "Sk3y-1"}
    client.portal.call(db.kv_set, "replicants", reps)
    for d in _world():
        devs.append(dict(d))
        world.devices.append({**d, "available_commands": ["stow", "replicate", "deploy", "change_owner"]})
    client.portal.call(db.kv_set, "devices", devs)
    assert "New replicant" in client.get("/reputation", headers=H).text
    r = client.post("/replicants/new", data={"source": "SRC1", "empty": "EM1", "cradle": "MC1", "name": "SK3Y-New_One",
                                            "description": "Fresh off the cradle.", "fleet": "logistics"}, headers=HX).text
    assert "New replicant" in r and "replicate Sk3y-1 into EM1: done" in r, r
    new = next(x for x in world.devices if x["device_code"] == "EM1")["replicant_code"]
    assert client.portal.call(db.kv_get, "replicants")[new]["name"] == "SK3Y-New_One"
    host = next(x for x in client.portal.call(db.kv_get, "devices") if x["device_code"] == "MC1")
    assert "MC1 joins fleet logistics: done" in r
