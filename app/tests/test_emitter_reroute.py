"""2.8.0 (Joe 2026-12-27): 76 harmonic emitters for EILAIWO-OBJ-1 waited at NIO-3-L4 for conductive while the
ISOLITHOR factories, which had the materials, sat idle. Contract prints now move like any other, a kept order of
several moves as many as the other hub can pay for, and a contract order still queued keeps counting past ORDER_DAYS."""
from datetime import datetime, timezone

from rsweb import contractsupply as cs, reroute as rr
from test_ops import client  # noqa: F401  (fixture)

POS = {"NIO": {"x": 0, "y": 0, "z": 0}, "EILAIWO": {"x": 89, "y": 0, "z": 0}, "ISOLITHOR": {"x": 600, "y": 0, "z": 0}}
BP = {"harmonic_emitter": {"device_type": "harmonic_emitter", "print_time": 3600,
                           "resources": {"conductive": 3500, "rares": 1500, "structural": 1800}}}
FLEETS = [{"id": "gamma-hub", "home": "NIO", "station": True, "materials": "self"},
          {"id": "delta-hub", "home": "ISOLITHOR", "station": True, "materials": "self"}]
TAGS = ["to:eilaiwo", "at:eilaiwo-obj-1", "contract:mega:eilaiwo-obj-1"]


def fac(code, loc, queue, fleet, status="idle"):
    return {"device_code": code, "device_type": "autofactory", "location": loc, "status": status,
            "tags": [f"fleet:{fleet}"], "print_queue": queue, "available_commands": ["enqueue_print", "dequeue_print"]}


def test_contract_prints_move_and_a_kept_order_moves_what_the_other_hub_can_pay():
    nio = fac("A0000001", "NIO-3-L4", [{"device_type": "harmonic_emitter", "tags": TAGS},
                                        {"device_type": "harmonic_emitter", "quantity": 54, "tags": TAGS,
                                         "virtual": True, "order": 6903}], "gamma-hub", "waiting_for_resources")
    iso = fac("B0000001", "ISOLITHOR-BELT-1", [], "delta-hub")
    inv = {"NIO-3-L4": {"conductive": 1228, "rares": 99999, "structural": 99999},
           "ISOLITHOR-BELT-1": {"conductive": 195949, "rares": 36512, "structural": 642000}}
    out = rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728)
    assert out[0]["factory"] == "A0000001" and out[0]["to"] == "B0000001"
    # 36,512 rares pay for 24; its conductive pays for all 54, and the rest of the rares come from NIO (2.10.2)
    assert out[0]["item"]["extra"]["virtual"] and out[0]["n"] == 54 and out[0]["donor_lack"] == {"rares": 44488}
    assert out[0]["dest"] == "EILAIWO" and "54× harmonic emitter" in rr.describe(out[0])
    assert "brings in 44488 rares" in rr.describe(out[0])
    # with nobody able to send the rares, only the 24 it can pay for move
    inv["NIO-3-L4"]["rares"] = 0
    out = rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728)
    assert out[0]["n"] == 24 and not out[0]["donor_lack"]
    inv["NIO-3-L4"]["rares"] = 99999
    # with rares for 60 the whole kept order and then the print in the game's queue move
    inv["ISOLITHOR-BELT-1"]["rares"] = 90000
    out = rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728)
    assert [m["n"] for m in out] == [54, 1]
    # a print in the game's queue moves whole or not at all
    nio["print_queue"] = [{"device_type": "harmonic_emitter", "quantity": 3, "tags": TAGS}]
    inv["ISOLITHOR-BELT-1"]["rares"] = 3000
    inv["ISOLITHOR-BELT-1"]["conductive"] = 9000   # conductive for 2 of 3, rares for 2 of 3
    assert rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728) == []
    inv["ISOLITHOR-BELT-1"]["conductive"] = 10500   # conductive for all 3: it moves whole, NIO sends 1,500 rares
    out = rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728)
    assert [m["n"] for m in out] == [3] and out[0]["donor_lack"] == {"rares": 1500}


def test_a_print_stays_when_hauling_the_other_hubs_lack_costs_more():
    """Short only a little at the waiting factory and a lot at the other hub: it stays."""
    nio = fac("A0000001", "NIO-3-L4", [{"device_type": "harmonic_emitter", "tags": TAGS}], "gamma-hub",
              "waiting_for_resources")
    iso = fac("B0000001", "ISOLITHOR-BELT-1", [], "delta-hub")
    inv = {"NIO-3-L4": {"conductive": 3000, "rares": 99999, "structural": 99999},
           "ISOLITHOR-BELT-1": {"conductive": 9999, "rares": 0, "structural": 0}}
    assert rr.plan([nio, iso], BP, inv, POS, FLEETS, 1728) == []


def test_a_contract_order_still_queued_keeps_counting_past_order_days():
    now = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc).timestamp()   # the order is 3 days old
    tag = cs.contract_tag("mega:EILAIWO-OBJ-1")
    e = {"designation": "mega:EILAIWO-OBJ-1", "location": "EILAIWO-OBJ-1", "star": "EILAIWO"}
    prog = {"best": {"devices": [{"device_type": "harmonic_emitter", "need": 76}]}}
    q = [{"device_type": "harmonic_emitter", "quantity": 76, "tags": [tag], "virtual": True}]
    f = fac("F1", "NIO-3-L4", q, "gamma-hub", "waiting_for_resources")
    entry = {"print_ok": {"harmonic_emitter": 180},
             "orders": [{"type": "harmonic_emitter", "factory": "F1", "n": 76, "at": "2026-12-25T22:53:10+00:00"}]}
    kw = dict(hosts=set(), busy=set(), blueprints=list(BP.values()), now=now, active=True)
    p = cs.plan(e, prog, entry, [f], **kw)
    assert p["prints"] == [] and p["rows"][0]["printing"] == 76 and p["orders"] == entry["orders"]
    # gone from every queue: lost, and ordered again once
    p = cs.plan(e, prog, entry, [{**f, "print_queue": [], "status": "idle"}], **kw)
    assert p["lost"] == {"harmonic_emitter": 76} and p["prints"][0]["n"] == 76


def test_the_pass_moves_part_of_a_kept_contract_order_and_its_contract_order(client):  # noqa: F811
    from rsweb.vqueue import VirtualQueue
    db, e = client.app.state.db, client.app.state.worker.automations
    vq = client.app.state.api.vq = VirtualQueue(db)
    w = client.app.state.api.http._transport.app.state.world
    nio = fac("A0000001", "NIO-3-L4", [], "gamma-hub", "waiting_for_resources")
    iso = fac("B0000001", "ISOLITHOR-BELT-1", [], "delta-hub")
    for d in (nio, iso):
        w.devices.append({k: v for k, v in d.items() if k != "print_queue"})
        w.queues[d["device_code"]] = []
    o = client.portal.call(vq.add, "A0000001", {"device_type": "harmonic_emitter", "quantity": 54, "tags": TAGS}, 3.5)
    nio["print_queue"] = [{"device_type": "harmonic_emitter", "quantity": 54, "tags": TAGS, "virtual": True,
                           "order": o["seq"]}]
    inv = {"NIO-3-L4": {"conductive": 1228}, "ISOLITHOR-BELT-1": {"conductive": 195949, "rares": 36512, "structural": 642000}}
    client.portal.call(db.kv_set, "blueprints", list(BP.values()))
    client.portal.call(db.kv_set, "inventory", [{"location": k, "items": v} for k, v in inv.items()])
    client.portal.call(db.kv_set, "devices", [nio, iso])
    client.portal.call(db.kv_set, cs.KV, {"mega:EILAIWO-OBJ-1": {"orders": [
        {"type": "harmonic_emitter", "factory": "A0000001", "n": 54, "at": "2026-12-25T22:53:10+00:00"}]}})

    async def stars(kind):
        return POS

    async def fleets():
        return FLEETS
    e.star_lookup, e.fleets = stars, fleets
    s = client.portal.call(e.settings)
    s["rules"]["print_reroute"] = {"enabled": True}
    s["dry_run"] = False
    client.portal.call(e.save_settings, s)
    out = client.portal.call(e.print_reroute_pass)
    assert len(out) == 1 and "24× harmonic emitter" in out[0], out
    left = {x["factory"]: x["body"]["quantity"] for x in client.portal.call(vq.orders)}
    assert left == {"A0000001": 30, "B0000001": 24}, left
    orders = client.portal.call(db.kv_get, cs.KV)["mega:EILAIWO-OBJ-1"]["orders"]
    assert sorted((x["factory"], x["n"]) for x in orders) == [("A0000001", 30), ("B0000001", 24)]
